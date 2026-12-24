"""
test_rate_limit.py —— 登录限流用例（阶段 16）

被测逻辑（main.py）：
    MAX_IP_FAILS = 5      同一 IP 连错 5 次 → 锁 15 分钟
    MAX_USER_FAILS = 20   同一账号累计错 20 次（跨 IP） → 锁 15 分钟
    LOCK_SECONDS / WINDOW_SECONDS = 15 分钟

为什么这个文件值得认真写：
    限流是最容易"看起来做了、其实没防住"的功能。常见三种假限流：
      1. 只在失败后才检查 → 锁住期间密码对了照样能进
      2. 只按 IP → 换代理就绕过
      3. 成功后不清零 → 正常用户被历史失败拖累
    下面每一条用例，正好对应一种踩坑方式。

两个测试技巧：
    - TestClient(app, client=("1.2.3.4", 50000)) 可以模拟"从另一个 IP 过来"
      （对应 conftest 里 make(client_ip=...) 参数）
    - 想测"锁过期"不用真等 15 分钟：直接改数据库里的 locked_until 就行，
      这叫"时间旅行"，比 sleep 靠谱一万倍
"""

from datetime import timedelta

import main
from models import LoginThrottle, utcnow

PASSWORD = "secret123"


def _register(client, username="rl-user", **extra):
    """注册一个账号（注册成功会自动登录，这里只看注册是否成功）"""
    data = {"username": username, "password": PASSWORD, "password2": PASSWORD}
    data.update(extra)
    return client.post("/register", data=data, follow_redirects=False)


def _bad_login(client, username="rl-user", password="wrong-password"):
    """
    发一次登录请求，**不跟随重定向**。

    为什么必须 follow_redirects=False？
      登录成功会返回 303 跳去 /shelf，TestClient 默认会跟过去，
      最终看到的 200 是"书架页渲染成功"，而不是"登录成功"。
      断言 303 才能精确区分这两件事。
    """
    return client.post(
        "/login",
        data={"username": username, "password": password},
        follow_redirects=False,
    )


# ===========================================================================
# 一、核心行为：错够次数就锁
# ===========================================================================
def test_ip_locked_after_five_failures(client_anon):
    """
    同一 IP 连错 5 次后，第 6 次即使密码正确也进不来（429）。

    这是限流最重要的一条：锁必须挡在密码校验**之前**。
    很多"假限流"是先校验密码，密码对了就直接放行，
    攻击者只是被"限速"了，但每一次尝试依然能判断对错。
    """
    _register(client_anon, "rl-five")
    client_anon.cookies.clear()

    for _ in range(main.MAX_IP_FAILS):
        assert _bad_login(client_anon, "rl-five").status_code == 401

    resp = _bad_login(client_anon, "rl-five", password=PASSWORD)

    assert resp.status_code == 429
    assert "尝试次数过多" in resp.text


def test_locked_response_has_retry_after(client_anon):
    """
    429 必须带 Retry-After 头。

    为什么重要？这是给"程序"看的：
      浏览器/脚本知道该等多久，而不是立刻重试把服务打得更狠。
      REST 规范里 429 + Retry-After 是标准搭配。
    """
    _register(client_anon, "rl-retry")
    client_anon.cookies.clear()

    for _ in range(main.MAX_IP_FAILS):
        _bad_login(client_anon, "rl-retry")

    resp = _bad_login(client_anon, "rl-retry")

    assert resp.status_code == 429
    assert "retry-after" in {k.lower() for k in resp.headers}
    # 剩余时间应该在 0 < x <= 15 分钟之间
    assert 0 < int(resp.headers["retry-after"]) <= main.LOCK_SECONDS


def test_four_failures_then_success_is_fine(client_anon):
    """错 4 次不算越线，第 5 次输对可以正常登录（阈值是 5，不是 4）"""
    _register(client_anon, "rl-four")
    client_anon.cookies.clear()

    for _ in range(4):
        _bad_login(client_anon, "rl-four")

    resp = _bad_login(client_anon, "rl-four", password=PASSWORD)

    assert resp.status_code == 303
    assert main.USER_COOKIE in resp.cookies


# ===========================================================================
# 二、成功后清零（防"历史失败"拖累正常用户）
# ===========================================================================
def test_success_clears_counter(client_anon, db_session_factory):
    """
    登录成功后计数被清空：再错 4 次也不会立刻被锁。

    真实场景：用户早上打错 4 次才想起来密码，晚上在另一台设备上又手滑 1 次。
    如果不清零，他当晚就被锁死了，还会以为是网站坏了。
    """
    _register(client_anon, "rl-clear")
    client_anon.cookies.clear()

    for _ in range(4):
        _bad_login(client_anon, "rl-clear")
    assert _bad_login(client_anon, "rl-clear", password=PASSWORD).status_code == 303

    # 计数行应该已经被删掉
    db = db_session_factory()
    rows = db.query(LoginThrottle).all()
    db.close()
    assert rows == []

    client_anon.cookies.clear()
    for _ in range(4):
        _bad_login(client_anon, "rl-clear")

    # 又是"4 次"而不是"8 次"，所以仍然能登录
    assert _bad_login(client_anon, "rl-clear", password=PASSWORD).status_code == 303


# ===========================================================================
# 三、双维度：换 IP 也绕不过用户名维度
# ===========================================================================
def test_other_ip_not_affected(client_anon, _client_factory):
    """
    A 机器被锁不影响 B 机器。

    这条是"别误伤"的另一面：一个公司/网吧共用出口 IP，
    如果有人在自己电脑上试密码试到锁，不能把全公司的人都挡在门外
    （严格的 IP 锁确实会这样，所以真实系统往往配合"按账号"或验证码）。
    """
    other = _client_factory(as_admin=False, client_ip="198.51.100.9")

    _register(client_anon, "rl-ip")
    client_anon.cookies.clear()
    for _ in range(main.MAX_IP_FAILS):
        _bad_login(client_anon, "rl-ip")

    # A 已经 429
    assert _bad_login(client_anon, "rl-ip").status_code == 429

    # B 用正确密码依然能进
    resp = other.post(
        "/login", data={"username": "rl-ip", "password": PASSWORD}, follow_redirects=False
    )
    assert resp.status_code == 303


def test_username_locked_across_ips(_client_factory):
    """
    攻击者不断换 IP 试同一个账号：IP 限制绕过了，但用户名维度会兜住。

    这里模拟 20 个不同 IP 各错 1 次（每次都没触发 5 次的 IP 上限），
    第 21 次换一个全新 IP、用**正确密码**——依然 429。
    如果只做 IP 限流，这条用例就会失败。
    """
    first = _client_factory(as_admin=False, client_ip="203.0.113.1")
    _register(first, "rl-target")
    first.cookies.clear()

    for i in range(main.MAX_USER_FAILS):
        attacker = _client_factory(as_admin=False, client_ip=f"203.0.113.{i + 10}")
        assert _bad_login(attacker, "rl-target").status_code == 401

    fresh = _client_factory(as_admin=False, client_ip="203.0.113.250")
    resp = fresh.post(
        "/login", data={"username": "rl-target", "password": PASSWORD}, follow_redirects=False
    )

    assert resp.status_code == 429
    assert "尝试次数过多" in resp.text


# ===========================================================================
# 四、时间相关的边界（用"改数据库"代替真等待）
# ===========================================================================
def test_lock_expires(client_anon, db_session_factory):
    """
    锁到期后可以正常登录。

    不 sleep 15 分钟，而是把 locked_until 改到过去一秒——
    测的是"判断逻辑对不对"，不是"服务器时钟走得准不准"。
    """
    _register(client_anon, "rl-expire")
    client_anon.cookies.clear()
    for _ in range(main.MAX_IP_FAILS):
        _bad_login(client_anon, "rl-expire")
    assert _bad_login(client_anon, "rl-expire").status_code == 429

    db = db_session_factory()
    row = db.query(LoginThrottle).filter(LoginThrottle.key.like("login-ip:%")).first()
    row.locked_until = utcnow() - timedelta(seconds=1)
    db.commit()
    db.close()

    resp = _bad_login(client_anon, "rl-expire", password=PASSWORD)

    assert resp.status_code == 303


def test_window_expiry_resets_counter(client_anon, db_session_factory):
    """
    计数窗口过期后，旧的失败次数不算数。

    场景：用户三天前打错 4 次，今天打错 1 次。
    如果不看时间窗口、只累加数字，他今天就到 5 次被锁了——毫无道理。
    """
    _register(client_anon, "rl-window")
    client_anon.cookies.clear()

    for _ in range(4):
        _bad_login(client_anon, "rl-window")

    # 把窗口起点挪到 1 小时前（已经超出 15 分钟窗口）
    db = db_session_factory()
    row = db.query(LoginThrottle).filter(LoginThrottle.key.like("login-ip:%")).first()
    row.window_start = utcnow() - timedelta(hours=1)
    db.commit()
    db.close()

    # 再错一次：应该从 1 开始重新计数，而不是变成第 5 次
    assert _bad_login(client_anon, "rl-window").status_code == 401

    db = db_session_factory()
    row = db.query(LoginThrottle).filter(LoginThrottle.key.like("login-ip:%")).first()
    fail_count = row.fail_count
    locked = row.locked_until
    db.close()

    assert fail_count == 1
    assert locked is None


# ===========================================================================
# 五、后台口令同样要限流
# ===========================================================================
def test_admin_login_locked_after_five(client_anon):
    """
    后台口令错 5 次 → 429，且**正确口令也进不去**。

    后台是整个站权限最高的地方（能删书、能改内容），
    它被撞开的损失比普通账号大得多，所以这条必须单独测。
    """
    for _ in range(main.MAX_IP_FAILS):
        resp = client_anon.post("/admin/login", data={"password": "wrong"})
        assert resp.status_code == 401

    resp = client_anon.post("/admin/login", data={"password": main.ADMIN_PASSWORD})

    assert resp.status_code == 429
    assert "尝试次数过多" in resp.text
    assert "retry-after" in {k.lower() for k in resp.headers}


def test_admin_lock_does_not_affect_reader_login(client_anon):
    """
    后台被锁不能连坐读者登录。

    两者用不同的 key 前缀（admin-ip / login-ip），
    共用一张表但互不干扰——这是"同一套机制、不同维度"的设计。
    """
    _register(client_anon, "rl-split")
    client_anon.cookies.clear()

    for _ in range(main.MAX_IP_FAILS):
        client_anon.post("/admin/login", data={"password": "wrong"})
    assert (
        client_anon.post("/admin/login", data={"password": "wrong"}).status_code == 429
    )

    # 读者登录还是好的
    resp = client_anon.post(
        "/login", data={"username": "rl-split", "password": PASSWORD}, follow_redirects=False
    )
    assert resp.status_code == 303


def test_admin_success_clears_counter(client_anon):
    """后台错 4 次后输对：正常进入，并且计数被清空（可以再错 4 次）"""
    for _ in range(4):
        client_anon.post("/admin/login", data={"password": "wrong"})

    resp = client_anon.post(
        "/admin/login", data={"password": main.ADMIN_PASSWORD}, follow_redirects=False
    )
    assert resp.status_code == 303

    client_anon.cookies.clear()
    for _ in range(4):
        assert (
            client_anon.post("/admin/login", data={"password": "wrong"}).status_code
            == 401
        )


# ===========================================================================
# 六、细节：注册不受影响、锁不泄漏账号是否存在
# ===========================================================================
def test_register_not_throttled(client_anon):
    """注册接口没有加限流：正常用户连续注册（比如帮家人建号）不该被拦"""
    assert _register(client_anon, "rl-reg-1").status_code == 303
    assert _register(client_anon, "rl-reg-2").status_code == 303


def test_locked_message_does_not_leak_username(client_anon):
    """
    被锁时的提示，不能顺带暴露"这个用户名存不存在"。

    注意：本项目是按"输入的字符串"计数，不管这个用户名有没有注册过。
    所以拿一个不存在的用户名也能被锁——这反而更好，
    因为攻击者无法用"锁没锁"来反推账号是否存在。
    """
    for _ in range(main.MAX_IP_FAILS):
        _bad_login(client_anon, "no-such-user")

    resp = _bad_login(client_anon, "no-such-user")

    assert resp.status_code == 429
    assert "不存在" not in resp.text
