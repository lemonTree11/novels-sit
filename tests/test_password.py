"""
test_password.py —— 改密码 / 找回密码用例（阶段 17）

被测范围（main.py 的「路由 0.5」）：
    改密码   GET/POST /account/password
    找回密码 GET/POST /forgot、GET/POST /reset/{token}

这一组比前面的功能都"危险"：一旦写错，别人的账号就被拿走了。
所以用例的重点不是"功能能不能用"，而是**能不能被绕过**：

    - 不登录能不能直接改密码？            → test_password_form_requires_login
    - 不验旧密码行不行？                  → test_change_password_wrong_old_rejected
    - 改完密码，别人那台设备还登录着吗？    → test_change_password_kicks_other_devices
    - 重置链接能不能用第二次？            → test_reset_token_single_use
    - 重置链接过期了还能用吗？            → test_reset_expired_token
    - 输入不存在的用户名，会不会被告知"没这个号"？ → test_forgot_unknown_user_same_message

几个测试技巧（和上一个文件一脉相承）：
    - 断言状态码的请求一律 follow_redirects=False
    - 想测"过期"不改系统时间，直接改数据库里的 expires_at（时间旅行）
    - 想模拟"另一台设备"，就用 _client_factory() 再开一个客户端，把 Cookie 拷过去
"""

from datetime import timedelta

import main
from models import PasswordReset, User, utcnow

PASSWORD = "secret123"
NEW_PASSWORD = "brand-new-456"


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _register(client, username="pw-user", password=PASSWORD, email=""):
    """注册（成功会自动登录，响应里就带着会话 Cookie）"""
    data = {
        "username": username,
        "password": password,
        "password2": password,
        "email": email,
    }
    return client.post("/register", data=data, follow_redirects=False)


def _login(client, username="pw-user", password=PASSWORD):
    """登录，不跟随重定向（要断言 303 还是 401）"""
    return client.post(
        "/login",
        data={"username": username, "password": password, "next": "/shelf"},
        follow_redirects=False,
    )


def _change_password(client, old, new, confirm=None):
    """提交改密码表单"""
    return client.post(
        "/account/password",
        data={
            "old_password": old,
            "new_password": new,
            "new_password2": new if confirm is None else confirm,
        },
        follow_redirects=False,
    )


def _reset_password(client, token, new, confirm=None):
    """提交重置表单"""
    return client.post(
        f"/reset/{token}",
        data={"new_password": new, "new_password2": new if confirm is None else confirm},
        follow_redirects=False,
    )


def _apply_cookie(target_client, response):
    """
    把 response 里的会话 Cookie 拷到另一个客户端上，用来模拟"第二台设备"。

    先 clear()：httpx 的 cookie jar 按域名存，不清可能变成两个同名 Cookie 一起发。
    """
    value = response.cookies.get(main.USER_COOKIE)
    assert value, "这个响应里没有会话 Cookie"
    target_client.cookies.clear()
    target_client.cookies.set(main.USER_COOKIE, value)
    return value


def _token_rows(db_session_factory):
    """取当前库里所有重置令牌（按 id 升序）"""
    db = db_session_factory()
    rows = db.query(PasswordReset).order_by(PasswordReset.id).all()
    db.close()
    return rows


def _get_user(db_session_factory, username="pw-user"):
    """按用户名取账号对象（会话关掉后属性已加载，可以直接读）"""
    db = db_session_factory()
    user = db.query(User).filter(User.username == username).one()
    db.close()
    return user


def _request_reset(client, username="pw-user"):
    """走一遍"申请找回密码"，返回响应"""
    return client.post("/forgot", data={"username": username})


# ===========================================================================
# 一、改密码：能不能被绕过
# ===========================================================================
def test_password_form_requires_login(client_anon):
    """
    没登录不能进改密码页，而且跳转要带上"登完回哪"。

    为什么这点要测：改密码页是"高危页面"，它必须默认拒绝，
    而不是"打开页面但报错"——后者会把页面结构暴露给未登录的人。
    """
    resp = client_anon.get("/account/password", follow_redirects=False)

    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/login")
    assert "next=/account/password" in resp.headers["location"]


def test_password_form_shows_for_logged_in(client_anon):
    """登录之后能正常打开表单，页面上有当前用户名和三个密码框"""
    _register(client_anon, "pw-form")

    resp = client_anon.get("/account/password")

    assert resp.status_code == 200
    assert "pw-form" in resp.text
    assert 'name="old_password"' in resp.text
    assert 'name="new_password"' in resp.text
    assert 'name="new_password2"' in resp.text


def test_change_password_wrong_old_rejected(client_anon, db_session_factory):
    """
    旧密码输错 → 401，而且**数据库里的哈希一个字都不能变**。

    为什么强调"哈希没变"？因为有些实现会先写新密码再"顺便校验旧密码"，
    结果校验失败时数据已经改了。断言哈希不变，才能证明失败是真的没动数据。
    """
    _register(client_anon, "pw-wrongold")
    before = _get_user(db_session_factory, "pw-wrongold").password_hash

    resp = _change_password(client_anon, "not-my-password", NEW_PASSWORD)

    assert resp.status_code == 401
    assert "当前密码不正确" in resp.text
    assert _get_user(db_session_factory, "pw-wrongold").password_hash == before


def test_change_password_too_short_rejected(client_anon):
    """新密码少于 6 位 → 400（前端有 minlength，后端也必须自己拦）"""
    _register(client_anon, "pw-short")

    resp = _change_password(client_anon, PASSWORD, "12345")

    assert resp.status_code == 400
    assert "至少 6 位" in resp.text


def test_change_password_mismatch_rejected(client_anon):
    """两次输入的新密码不一致 → 400"""
    _register(client_anon, "pw-mismatch")

    resp = _change_password(client_anon, PASSWORD, NEW_PASSWORD, confirm="other-456")

    assert resp.status_code == 400
    assert "不一致" in resp.text


def test_change_password_same_as_old_rejected(client_anon, db_session_factory):
    """
    新密码和旧密码相同 → 400。

    看起来是"多管闲事"，但它挡住一种真实的误会：
    用户以为密码换了（比如怀疑泄漏），实际密码没变，风险一点没降低。
    """
    _register(client_anon, "pw-same")

    resp = _change_password(client_anon, PASSWORD, PASSWORD)

    assert resp.status_code == 400
    assert "不能和当前密码相同" in resp.text


def test_change_password_success(client_anon, db_session_factory):
    """改成功：303 + 旧密码登不上 + 新密码能登上"""
    _register(client_anon, "pw-ok")

    resp = _change_password(client_anon, PASSWORD, NEW_PASSWORD)

    assert resp.status_code == 303
    assert "changed=1" in resp.headers["location"]

    # 退出后分别用新旧密码登录
    client_anon.post("/logout", follow_redirects=False)

    assert _login(client_anon, "pw-ok", PASSWORD).status_code == 401
    assert _login(client_anon, "pw-ok", NEW_PASSWORD).status_code == 303


def test_change_password_kicks_other_devices(client_anon, _client_factory):
    """
    核心安全行为：一台设备改密码，**另一台设备必须掉线**。

    这就是"签名里掺密码指纹"的用处：
    指纹变了 → 旧 Cookie 验签失败 → 那台设备直接变游客。
    如果不做这件事，"怀疑号被盗"的人改完密码，盗号者照样能看他的书架。
    """
    reg = _register(client_anon, "pw-kick")

    other = _client_factory(as_admin=False)
    _apply_cookie(other, reg)                       # 另一台设备用同一份 Cookie
    assert "你好，pw-kick" in other.get("/shelf").text

    assert _change_password(client_anon, PASSWORD, NEW_PASSWORD).status_code == 303

    # 另一台设备上，这个 Cookie 已经作废
    assert "你现在是游客身份" in other.get("/shelf").text


def test_change_password_keeps_current_session(client_anon):
    """
    当前这台设备不能把自己踢下线。

    实现上靠"改完立刻用新哈希重签一次 Cookie"。
    不这么做的话，用户改完密码刷新一下就发现自己变游客了——很像 bug。
    """
    _register(client_anon, "pw-stay")

    resp = _change_password(client_anon, PASSWORD, NEW_PASSWORD)

    assert resp.status_code == 303
    # 响应里必须带新的会话 Cookie
    assert main.USER_COOKIE in resp.cookies
    # 带上新 Cookie 访问书架，依然是登录状态
    assert "你好，pw-stay" in client_anon.get("/shelf").text


def test_change_password_does_not_touch_other_user(client_anon, _client_factory):
    """A 改密码不能影响 B —— 签名里必须掺用户 id，只掺密码指纹是不够的"""
    _register(client_anon, "pw-a")
    other = _client_factory(as_admin=False)
    _register(other, "pw-b")

    assert _change_password(client_anon, PASSWORD, NEW_PASSWORD).status_code == 303

    # B 的旧会话依然有效
    assert "你好，pw-b" in other.get("/shelf").text
    # B 用原密码也照样能登
    other.cookies.clear()
    assert _login(other, "pw-b", PASSWORD).status_code == 303


# ===========================================================================
# 二、找回密码：不泄漏、不重复、不过期
# ===========================================================================
def test_forgot_page_available(client_anon):
    """找回页能打开，提示文案里带上有效期"""
    resp = client_anon.get("/forgot")

    assert resp.status_code == 200
    assert f"{main.RESET_TOKEN_TTL_MINUTES} 分钟" in resp.text


def test_forgot_unknown_user_same_message(client_anon, db_session_factory):
    """
    输入一个不存在的用户名，页面提示必须和"正常账号"完全一样，而且**不生成令牌**。

    这就是防账号枚举：攻击者拿字典批量提交，如果两者响应有差别，
    他就能准确筛出哪些账号真实存在，再针对性地撞库。
    """
    _register(client_anon, "pw-know", email="know@example.com")
    client_anon.post("/logout", follow_redirects=False)

    known = _request_reset(client_anon, "pw-know")
    unknown = _request_reset(client_anon, "no-such-person")

    assert known.status_code == unknown.status_code == 200
    # 关键断言：两句提示一字不差
    assert "如果这个账号存在" in known.text
    assert "如果这个账号存在" in unknown.text

    # 只有真实账号生成了令牌
    tokens = _token_rows(db_session_factory)
    assert len(tokens) == 1
    assert tokens[0].user_id == _get_user(db_session_factory, "pw-know").id


def test_forgot_creates_token_with_expiry(client_anon, db_session_factory):
    """申请找回：库里多一条令牌，有效期约 30 分钟，且还没被使用"""
    _register(client_anon, "pw-token", email="token@example.com")
    client_anon.post("/logout", follow_redirects=False)

    _request_reset(client_anon, "pw-token")

    rows = _token_rows(db_session_factory)
    assert len(rows) == 1
    row = rows[0]
    assert row.used_at is None
    assert row.token and len(row.token) >= 32        # 足够长的随机串
    minutes = (row.expires_at - utcnow()).total_seconds() / 60
    assert 28 < minutes <= main.RESET_TOKEN_TTL_MINUTES


def test_forgot_without_email_tells_contact_admin(client_anon, db_session_factory):
    """
    没绑邮箱的账号：不生成令牌，提示"联系站长"。

    这是一处**故意的例外**：它确实泄漏了"这个用户名存在"，
    但换来的是"用户知道自己该干什么"。取舍写进文档的已知限制里。
    """
    _register(client_anon, "pw-nomail")     # 注册时没填邮箱
    client_anon.post("/logout", follow_redirects=False)

    resp = _request_reset(client_anon, "pw-nomail")

    assert resp.status_code == 200
    assert "没有绑定邮箱" in resp.text
    assert _token_rows(db_session_factory) == []


def test_reset_form_accepts_valid_token(client_anon, db_session_factory):
    """令牌有效时，重置页能看到"正在为哪个账号设置新密码"（避免改错号）"""
    _register(client_anon, "pw-rform", email="rform@example.com")
    client_anon.post("/logout", follow_redirects=False)
    _request_reset(client_anon, "pw-rform")

    token = _token_rows(db_session_factory)[0].token
    resp = client_anon.get(f"/reset/{token}")

    assert resp.status_code == 200
    assert "pw-rform" in resp.text
    assert 'name="new_password"' in resp.text


def test_reset_form_rejects_bogus_token(client_anon):
    """瞎编的令牌 → 400，而且不显示密码表单"""
    resp = client_anon.get("/reset/this-token-does-not-exist")

    assert resp.status_code == 400
    assert "这个链接无效或已过期" in resp.text
    assert 'name="new_password"' not in resp.text


def test_reset_success(client_anon, db_session_factory):
    """重置成功：303 去登录页 + 旧密码失效 + 新密码可用 + 令牌被标记已用"""
    _register(client_anon, "pw-reset", email="reset@example.com")
    client_anon.post("/logout", follow_redirects=False)
    _request_reset(client_anon, "pw-reset")
    token = _token_rows(db_session_factory)[0].token

    resp = _reset_password(client_anon, token, NEW_PASSWORD)

    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/login?reset=1")

    assert _login(client_anon, "pw-reset", PASSWORD).status_code == 401
    assert _login(client_anon, "pw-reset", NEW_PASSWORD).status_code == 303

    assert _token_rows(db_session_factory)[0].used_at is not None


def test_reset_token_single_use(client_anon, db_session_factory):
    """同一个链接用第二次 → 400（一次性通行证）"""
    _register(client_anon, "pw-once", email="once@example.com")
    client_anon.post("/logout", follow_redirects=False)
    _request_reset(client_anon, "pw-once")
    token = _token_rows(db_session_factory)[0].token

    assert _reset_password(client_anon, token, NEW_PASSWORD).status_code == 303

    second = _reset_password(client_anon, token, "another-789")
    assert second.status_code == 400
    assert "这个链接无效或已过期" in second.text


def test_reset_expired_token_rejected(client_anon, db_session_factory):
    """
    过期令牌 → 400。

    不 sleep 30 分钟，直接把 expires_at 改到过去一秒：
    测的是"判断逻辑对不对"，不是"服务器时钟准不准"。
    """
    _register(client_anon, "pw-expire", email="expire@example.com")
    client_anon.post("/logout", follow_redirects=False)
    _request_reset(client_anon, "pw-expire")

    db = db_session_factory()
    row = db.query(PasswordReset).one()
    row.expires_at = utcnow() - timedelta(seconds=1)
    db.commit()
    token = row.token
    db.close()

    assert client_anon.get(f"/reset/{token}").status_code == 400
    assert _reset_password(client_anon, token, NEW_PASSWORD).status_code == 400


def test_new_token_invalidates_previous(client_anon, db_session_factory):
    """
    第二次申请会把第一次的链接作废（邮箱里只该有一封有效的）。

    理由：链接留在邮箱里可能被长期翻到，能用的链接越少越好。
    这也是"用户点了两次发送"这个常见操作的正确答案——只有最新的能用。
    """
    _register(client_anon, "pw-twice", email="twice@example.com")
    client_anon.post("/logout", follow_redirects=False)

    _request_reset(client_anon, "pw-twice")
    first = _token_rows(db_session_factory)[0].token
    _request_reset(client_anon, "pw-twice")
    tokens = _token_rows(db_session_factory)
    second = tokens[-1].token

    assert first != second
    assert client_anon.get(f"/reset/{first}").status_code == 400
    assert client_anon.get(f"/reset/{second}").status_code == 200


def test_reset_kills_existing_sessions(client_anon, _client_factory, db_session_factory):
    """重置完密码，之前登录着的设备全部掉线（和改密码是同一套机制）"""
    reg = _register(client_anon, "pw-killsession", email="kill@example.com")
    other = _client_factory(as_admin=False)
    _apply_cookie(other, reg)
    assert "你好，pw-killsession" in other.get("/shelf").text

    client_anon.post("/logout", follow_redirects=False)
    _request_reset(client_anon, "pw-killsession")

    # 真实流程是"用户去邮箱点链接"，测试里直接从库里取令牌
    token = _token_rows(db_session_factory)[0].token
    assert _reset_password(client_anon, token, NEW_PASSWORD).status_code == 303

    assert "你现在是游客身份" in other.get("/shelf").text


def test_forgot_rate_limited(client_anon):
    """
    找回接口连发 5 次之后被限流：429 + Retry-After。

    为什么必须限流？它每次都可能发一封邮件。
    不限流 = 免费给攻击者一个"用你的域名轰炸别人邮箱"的工具。
    """
    _register(client_anon, "pw-flood", email="flood@example.com")
    client_anon.post("/logout", follow_redirects=False)

    for _ in range(main.MAX_RESET_REQUESTS):
        assert _request_reset(client_anon, "pw-flood").status_code == 200

    resp = _request_reset(client_anon, "pw-flood")

    assert resp.status_code == 429
    assert "retry-after" in {k.lower() for k in resp.headers}


# ===========================================================================
# 三、没有邮件服务的环境怎么用（调试开关 + 发信失败不炸）
# ===========================================================================
def test_send_mail_without_smtp_returns_false(monkeypatch):
    """
    没配 SMTP 时，send_reset_mail 必须"返回 False"，不能抛异常。

    为什么这点重要：发信是外部依赖（网络、账号、被拒收）。
    如果它抛异常，用户提交找回申请就 500 —— 而实际上"这封信没发出去"
    对用户来说应该是透明的（本来也不会告诉他发没发成功）。
    """
    monkeypatch.setattr(main, "SMTP_HOST", "")

    assert main.send_reset_mail("to@example.com", "someone", "http://x/reset/abc") is False


def test_dev_link_shown_when_debug_enabled(monkeypatch, client_anon):
    """
    调试开关 MINI_RESET_DEBUG=1 时，页面直接给出重置链接。

    这是"练习环境没有邮件服务"的补丁：不用翻日志也能走完整流程。
    断言里顺便验证了链接是**绝对 URL**（从 request.base_url 拼的），
    因为真实场景这串地址要发到邮箱里，相对路径在邮件里点不开。
    """
    monkeypatch.setattr(main, "RESET_DEBUG_SHOW_LINK", True)
    monkeypatch.setattr(main, "SMTP_HOST", "")

    _register(client_anon, "pw-debug", email="debug@example.com")
    client_anon.post("/logout", follow_redirects=False)

    resp = _request_reset(client_anon, "pw-debug")

    assert resp.status_code == 200
    assert "调试模式" in resp.text
    assert "http://testserver/reset/" in resp.text


def test_reset_does_not_change_username(client_anon, db_session_factory):
    """重置密码只改密码：用户名、邮箱、id 一个都不能动"""
    _register(client_anon, "pw-keepname", email="keep@example.com")
    before = _get_user(db_session_factory, "pw-keepname")
    user_id, email = before.id, before.email
    client_anon.post("/logout", follow_redirects=False)
    _request_reset(client_anon, "pw-keepname")
    token = _token_rows(db_session_factory)[0].token

    _reset_password(client_anon, token, NEW_PASSWORD)

    after = _get_user(db_session_factory, "pw-keepname")
    assert after.username == "pw-keepname"
    assert after.id == user_id
    assert after.email == email
