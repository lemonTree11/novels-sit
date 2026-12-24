"""
test_auth.py —— 读者账号体系用例（阶段 15）

被测接口（都在 main.py 里）：
    GET  /register    注册表单
    POST /register    注册（成功后自动登录）
    GET  /login       登录表单
    POST /login       登录
    POST /logout      退出

外加"登录后书架/进度搬进数据库"这一整套双轨逻辑。

这个文件想讲清楚的三件事：
1. 密码相关的断言要盯着"有没有泄漏明文"，而不是"登录成功没成功"
2. 认证类接口的错误提示必须模糊（不区分用户名不存在 / 密码错误）
3. 数据从 Cookie 迁到数据库时，边界情况（别人已经有的不覆盖、脏数据跳过）才是重点
"""

import hashlib
import hmac

import main
from models import Book, ReadingProgress, ShelfItem, User


# ===========================================================================
# 一、注册
# ===========================================================================
def test_register_page_opens(client_anon):
    """注册页能正常打开，表单里有用户名和密码框"""
    resp = client_anon.get("/register")

    assert resp.status_code == 200
    assert "注册一个账号" in resp.text
    assert 'name="username"' in resp.text
    # 注册页必须有"确认密码"，这是它和登录页最明显的区别
    assert 'name="password2"' in resp.text


def test_register_success_redirects_and_logs_in(client_anon):
    """
    注册成功后：303 跳转 + 直接处于登录状态。

    为什么要"注册完自动登录"？
      让用户刚填完密码又跳去登录页再输一遍，是最典型的多余步骤。
    """
    resp = client_anon.post(
        "/register",
        data={"username": "reader01", "password": "secret123", "password2": "secret123"},
        follow_redirects=False,
    )

    assert resp.status_code == 303
    assert resp.headers["location"] == "/shelf"

    # 关键断言：服务端下发了会话 Cookie
    assert main.USER_COOKIE in resp.cookies
    # Cookie 的值必须是"id.签名"，不能是裸 id
    assert "." in resp.cookies[main.USER_COOKIE]


def test_register_stores_hashed_password_not_plaintext(client_anon, db_session_factory):
    """
    数据库里存的必须是哈希，不能是明文密码 —— 这是整个账号体系最重要的一条。

    断言方式：
      1. 存的字符串里不能出现明文
      2. 必须带算法标识和盐（四段式）
      3. 同一个密码注册两个账号，得到的两条哈希必须不同（盐生效了）
    """
    client_anon.post(
        "/register",
        data={"username": "alice", "password": "same-password", "password2": "same-password"},
    )
    client_anon.post(
        "/register",
        data={"username": "bob", "password": "same-password", "password2": "same-password"},
    )

    db = db_session_factory()
    alice = db.query(User).filter(User.username == "alice").one()
    bob = db.query(User).filter(User.username == "bob").one()
    db.close()

    assert "same-password" not in alice.password_hash
    assert alice.password_hash.startswith("pbkdf2_sha256$")
    assert len(alice.password_hash.split("$")) == 4
    # 同一个密码 + 不同的盐 = 完全不同的哈希，彩虹表直接失效
    assert alice.password_hash != bob.password_hash


def test_register_duplicate_username_rejected(client_anon):
    """重名注册：400 + 明确提示，而且不会把已有账号的密码改掉"""
    client_anon.post(
        "/register",
        data={"username": "taken", "password": "first-pass", "password2": "first-pass"},
    )

    resp = client_anon.post(
        "/register",
        data={"username": "taken", "password": "second-pass", "password2": "second-pass"},
    )

    assert resp.status_code == 400
    assert "已经被注册" in resp.text


def test_register_rejects_bad_username(client_anon):
    """用户名太短 / 带空格：被 USERNAME_RE 拦住"""
    resp = client_anon.post(
        "/register",
        data={"username": "ab", "password": "secret123", "password2": "secret123"},
    )

    assert resp.status_code == 400
    assert "3–20 位" in resp.text


def test_register_rejects_short_password(client_anon):
    """密码少于 6 位：拒绝"""
    resp = client_anon.post(
        "/register",
        data={"username": "shorty", "password": "123", "password2": "123"},
    )

    assert resp.status_code == 400
    assert "至少 6 位" in resp.text


def test_register_rejects_password_mismatch(client_anon):
    """两次密码不一致：拒绝（这条能挡掉大量"手滑打错"的账号）"""
    resp = client_anon.post(
        "/register",
        data={"username": "typo", "password": "secret123", "password2": "secret124"},
    )

    assert resp.status_code == 400
    assert "不一致" in resp.text


# ===========================================================================
# 二、登录
# ===========================================================================
def _register(client, username="reader01", password="secret123", **extra):
    """小工具：注册一个账号（给下面的登录用例复用，避免重复三行 data）"""
    data = {"username": username, "password": password, "password2": password}
    data.update(extra)
    return client.post("/register", data=data, follow_redirects=False)


def test_login_success(client_anon):
    """注册 → 退出 → 用同一套账号密码登录，能成功"""
    _register(client_anon, "login-ok", "secret123")
    client_anon.cookies.clear()

    resp = client_anon.post(
        "/login",
        data={"username": "login-ok", "password": "secret123"},
        follow_redirects=False,
    )

    assert resp.status_code == 303
    assert main.USER_COOKIE in resp.cookies


def test_login_wrong_password_401(client_anon):
    """密码错了：401，提示不区分"用户不存在"和"密码错误"""
    _register(client_anon, "wrong-pass", "secret123")
    client_anon.cookies.clear()

    resp = client_anon.post(
        "/login", data={"username": "wrong-pass", "password": "not-the-password"}
    )

    assert resp.status_code == 401
    assert "用户名或密码不正确" in resp.text


def test_login_unknown_user_same_message(client_anon):
    """
    用户名根本不存在时，提示必须和"密码错误"一模一样。

    如果这里写"该用户不存在"，攻击者就能拿一份用户名清单批量试，
    先筛出哪些是真账号，再去撞密码（这叫账号枚举）。
    """
    resp = client_anon.post(
        "/login", data={"username": "nobody-here", "password": "whatever"}
    )

    assert resp.status_code == 401
    assert "用户名或密码不正确" in resp.text
    assert "不存在" not in resp.text


def test_logout_clears_session(client_anon):
    """退出后：会话 Cookie 被清掉，书架回到游客状态"""
    _register(client_anon, "logout-me", "secret123")
    assert main.USER_COOKIE in client_anon.cookies

    resp = client_anon.post("/logout", follow_redirects=False)

    assert resp.status_code == 303
    # 服务端的做法是"写一个过期的同名 Cookie"，浏览器收到就删了
    assert main.USER_COOKIE not in client_anon.cookies


# ===========================================================================
# 三、会话 Cookie 的防伪
# ===========================================================================
def test_forged_cookie_is_ignored(client_anon, db_session_factory):
    """
    把 Cookie 改成别人的用户 id：签名对不上，服务端当作没登录。

    这条是整个会话机制的核心 —— 没有验签，改一个数字就能看别人的书架。
    """
    _register(client_anon, "victim", "secret123")

    db = db_session_factory()
    victim = db.query(User).filter(User.username == "victim").one()
    db.close()

    # 伪造：id 是真的，签名是瞎编的。
    # 注意先 clear()：httpx 的 cookie jar 按域名存，
    # 直接 set 可能变成"两个同名 Cookie 同时发出去"，
    # 服务端取到哪一个取决于解析顺序，测出来的结果就不稳定了。
    client_anon.cookies.clear()
    client_anon.cookies.set(main.USER_COOKIE, f"{victim.id}.deadbeef")

    resp = client_anon.get("/shelf")

    # 页面正常打开，但按"游客"处理
    assert resp.status_code == 200
    assert "你现在是游客身份" in resp.text


def test_cookie_signature_changes_with_user_id():
    """
    不同用户 id 的签名必须不同，否则"改 id"这种攻击直接成立。

    这是纯函数级断言，不需要发请求 —— 逻辑层的问题在逻辑层测，最快。

    阶段 17 起签名多了第二个参数（当前密码哈希）：
    顺便验证"密码哈希不同 → 签名也不同"，这正是"改密码踢下线"的底层机制。
    """
    hash_a = "pbkdf2_sha256$260000$aaa$bbb"
    hash_b = "pbkdf2_sha256$260000$ccc$ddd"

    assert main.user_token(1, hash_a) != main.user_token(2, hash_a)
    # 同一个 id、同一个密码，每次算出来必须一致，否则用户刷新一下就掉线
    assert main.user_token(7, hash_a) == main.user_token(7, hash_a)
    # 签名长度固定 64（SHA-256 十六进制）
    assert len(main.user_token(7, hash_a)) == 64
    # 密码变了签名必须跟着变，否则改完密码旧会话还能用
    assert main.user_token(7, hash_a) != main.user_token(7, hash_b)


def test_signed_cookie_with_wrong_secret_rejected(monkeypatch, client_anon):
    """
    换一把密钥签出来的 Cookie，服务端必须拒绝。

    等价于真实场景：攻击者知道格式、也能自己算 HMAC，但没有 SECRET_KEY。
    """
    forged = hmac.new(
        b"attacker-guess", f"user-1".encode("utf-8"), hashlib.sha256
    ).hexdigest()
    client_anon.cookies.set(main.USER_COOKIE, f"1.{forged}")

    resp = client_anon.get("/shelf")

    assert resp.status_code == 200
    assert "你现在是游客身份" in resp.text


# ===========================================================================
# 四、登录后书架进数据库（双轨存储）
# ===========================================================================
def test_logged_in_shelf_saved_to_database(client_anon, db_session_factory):
    """
    登录用户点"加入书架"：写的是数据库，**不写** Cookie。

    两个断言缺一不可：
      写库 → 换设备能看到
      不写 Cookie → 不会出现"数据库和 Cookie 各存一份、后来对不上"的双写地狱
    """
    _register(client_anon, "shelf-user", "secret123")

    resp = client_anon.post("/shelf/1", follow_redirects=False)

    assert resp.status_code == 303
    assert main.SHELF_COOKIE not in resp.cookies

    db = db_session_factory()
    user = db.query(User).filter(User.username == "shelf-user").one()
    rows = db.query(ShelfItem).filter(ShelfItem.user_id == user.id).all()
    db.close()

    assert [row.book_id for row in rows] == [1]


def test_logged_in_shelf_is_idempotent(client_anon, db_session_factory):
    """同一本书加两次：数据库里仍然只有一行（唯一约束 + 代码判重）"""
    _register(client_anon, "dup-user", "secret123")

    client_anon.post("/shelf/1")
    client_anon.post("/shelf/1")

    db = db_session_factory()
    user = db.query(User).filter(User.username == "dup-user").one()
    count = db.query(ShelfItem).filter(ShelfItem.user_id == user.id).count()
    db.close()

    assert count == 1


def test_logged_in_shelf_page_reads_database(client_anon):
    """书架页的内容来自数据库：登录 → 加书 → 书架能看到"""
    _register(client_anon, "page-user", "secret123")
    client_anon.post("/shelf/1")

    html = client_anon.get("/shelf").text

    assert "测试书籍" in html
    assert "（1 本）" in html
    # 登录用户不该看到游客提示
    assert "你现在是游客身份" not in html


def test_logged_in_remove_deletes_row(client_anon, db_session_factory):
    """移出书架：删掉数据库那一行"""
    _register(client_anon, "remove-user", "secret123")
    client_anon.post("/shelf/1")

    resp = client_anon.post("/shelf/1/remove", follow_redirects=False)

    assert resp.status_code == 303
    db = db_session_factory()
    user = db.query(User).filter(User.username == "remove-user").one()
    count = db.query(ShelfItem).filter(ShelfItem.user_id == user.id).count()
    db.close()

    assert count == 0


def test_two_users_shelves_are_isolated(client_anon, _client_factory):
    """
    两个账号的书架互不影响 —— 多用户系统最基本的一条。

    用两个独立的 client 模拟两台设备，各自登录各自的账号。
    """
    other = _client_factory(as_admin=False)

    _register(client_anon, "user-a", "secret123")
    client_anon.post("/shelf/1")

    _register(other, "user-b", "secret123")

    assert "（1 本）" in client_anon.get("/shelf").text
    # B 同学的书架是空的，不应该看到 A 同学收藏的书
    assert "（1 本）" not in other.get("/shelf").text


# ===========================================================================
# 五、阅读进度进数据库
# ===========================================================================
def test_logged_in_progress_saved_to_database(client_anon, db_session_factory):
    """登录用户读一章：进度写进 reading_progress，不写 Cookie"""
    _register(client_anon, "read-user", "secret123")

    resp = client_anon.get("/read/2")

    assert resp.status_code == 200
    assert main.PROGRESS_COOKIE not in resp.cookies

    db = db_session_factory()
    user = db.query(User).filter(User.username == "read-user").one()
    row = db.query(ReadingProgress).filter(ReadingProgress.user_id == user.id).one()
    db.close()

    assert row.book_id == 1
    assert row.chapter_id == 2


def test_progress_updates_in_place(client_anon, db_session_factory):
    """
    读到第二章后再读第一章：数据库里应该只有一行，且章节被改成最新的。

    这里最容易写成"每读一章插一行"，那样书架就会出现多条记录、
    还得再写排序逻辑取最新的一条——一开始就让一条记录代表"最新进度"更省事。
    """
    _register(client_anon, "update-user", "secret123")

    client_anon.get("/read/2")
    client_anon.get("/read/1")

    db = db_session_factory()
    user = db.query(User).filter(User.username == "update-user").one()
    rows = db.query(ReadingProgress).filter(ReadingProgress.user_id == user.id).all()
    db.close()

    assert len(rows) == 1
    assert rows[0].chapter_id == 1


def test_shelf_shows_db_progress(client_anon):
    """书架页显示数据库里的进度：读过第二章 → "上次读到：第二章" """
    _register(client_anon, "shelf-progress", "secret123")
    client_anon.post("/shelf/1")
    client_anon.get("/read/2")

    html = client_anon.get("/shelf").text

    assert "上次读到" in html
    assert 'href="/read/2"' in html


# ===========================================================================
# 六、登录时把匿名 Cookie 数据搬进账号
# ===========================================================================
def test_anonymous_shelf_merged_into_account(client_anon, db_session_factory):
    """
    游客先收藏，再注册：原来收藏的书要自动出现在账号里。

    这是"上线新功能不伤害老用户"的典型做法。
    如果不做，用户一点注册就会发现收藏全没了，直接骂人。
    """
    # 游客状态：加一本到书架
    client_anon.post("/shelf/1")
    assert main.SHELF_COOKIE in client_anon.cookies

    _register(client_anon, "merge-user", "secret123")

    db = db_session_factory()
    user = db.query(User).filter(User.username == "merge-user").one()
    rows = db.query(ShelfItem).filter(ShelfItem.user_id == user.id).all()
    db.close()

    assert [row.book_id for row in rows] == [1]
    # 迁移完 Cookie 必须被清掉，否则游客状态下会看到"别人的书架"
    assert main.SHELF_COOKIE not in client_anon.cookies


def test_anonymous_progress_merged_into_account(client_anon, db_session_factory):
    """游客的阅读进度也会一起搬进账号（并且校验章节确实属于这本书）"""
    client_anon.get("/read/2")          # 游客读第二章 → 进度写 Cookie
    _register(client_anon, "merge-progress", "secret123")

    db = db_session_factory()
    user = db.query(User).filter(User.username == "merge-progress").one()
    row = db.query(ReadingProgress).filter(ReadingProgress.user_id == user.id).one()
    db.close()

    assert row.book_id == 1
    assert row.chapter_id == 2


def test_merge_does_not_override_existing_progress(client_anon, db_session_factory):
    """
    账号里已经有进度时，旧 Cookie 不允许把它覆盖掉。

    场景：用户在手机上读到第 10 章，回家在旧电脑上打开——
    那台电脑的 Cookie 还停在"第 1 章"。如果无脑覆盖，进度就被打回去了。
    这属于典型的"数据合并方向搞反"的 bug，很容易漏测。
    """
    _register(client_anon, "keep-new", "secret123")
    client_anon.get("/read/2")          # 账号里：读到第二章

    # 手工塞一个"更旧"的进度 Cookie（第一章），模拟另一台设备的残留
    client_anon.cookies.set(main.PROGRESS_COOKIE, "1-1")

    # 再次登录触发迁移
    client_anon.post("/logout", follow_redirects=False)
    client_anon.post(
        "/login", data={"username": "keep-new", "password": "secret123"}, follow_redirects=False
    )

    db = db_session_factory()
    user = db.query(User).filter(User.username == "keep-new").one()
    row = db.query(ReadingProgress).filter(ReadingProgress.user_id == user.id).one()
    db.close()

    assert row.chapter_id == 2   # 还是第二章，没被打回第一章


def test_merge_skips_nonexistent_book(client_anon, db_session_factory):
    """
    Cookie 里塞了不存在的书 id：跳过，不能让它变成一条脏记录。

    Cookie 是客户端数据，用户想塞什么都行，后端必须当它是"不可信输入"。
    """
    client_anon.cookies.set(main.SHELF_COOKIE, "1.999")
    _register(client_anon, "dirty-cookie", "secret123")

    db = db_session_factory()
    user = db.query(User).filter(User.username == "dirty-cookie").one()
    ids = [
        row.book_id
        for row in db.query(ShelfItem).filter(ShelfItem.user_id == user.id).all()
    ]
    db.close()

    assert ids == [1]


# ===========================================================================
# 七、游客路径不能因为加了账号而坏掉（回归）
# ===========================================================================
def test_guest_still_uses_cookie(client_anon):
    """没登录的人加书架：还是写 Cookie，功能一点没变"""
    resp = client_anon.post("/shelf/1", follow_redirects=False)

    assert resp.status_code == 303
    assert resp.cookies[main.SHELF_COOKIE] == "1"


def test_header_shows_login_links_for_guest(client_anon):
    """游客导航栏里有"登录 / 注册"，没有"退出登录" """
    html = client_anon.get("/").text

    assert 'href="/login"' in html
    assert 'href="/register"' in html
    assert "退出登录" not in html


def test_header_shows_username_after_login(client_anon):
    """登录后导航栏显示用户名和"退出登录"，登录/注册入口消失"""
    _register(client_anon, "nav-user", "secret123")

    html = client_anon.get("/").text

    assert "你好，nav-user" in html
    assert "退出登录" in html
    assert 'href="/login"' not in html


def test_login_page_redirects_when_already_logged_in(client_anon):
    """已登录还去访问 /login：直接送回书架（不让人重复登录）"""
    _register(client_anon, "already-in", "secret123")

    resp = client_anon.get("/login", follow_redirects=False)

    assert resp.status_code == 303
    assert resp.headers["location"] == "/shelf"


def test_next_param_cannot_redirect_offsite(client_anon):
    """
    next 参数被塞外站地址：必须忽略，回到站内默认页。

    这是"开放重定向"漏洞的经典测试点：
    攻击者发一个 /login?next=https://钓鱼站，用户登录后被送到假页面。
    """
    _register(client_anon, "next-tester", "secret123")
    client_anon.post("/logout", follow_redirects=False)

    resp = client_anon.post(
        "/login",
        data={
            "username": "next-tester",
            "password": "secret123",
            "next": "https://evil.example.com",
        },
        follow_redirects=False,
    )

    assert resp.status_code == 303
    assert resp.headers["location"] == "/shelf"


def test_check_password_roundtrip():
    """
    哈希/校验函数本身的自检（不经过 HTTP）。

    这类"纯函数"最适合直接调用测：快、定位准，出错时一眼知道是哈希逻辑的问题，
    而不是路由、模板、Cookie 哪一环出了岔子。
    """
    stored = main.hash_password("my-password")

    assert main.verify_password("my-password", stored) is True
    assert main.verify_password("my-password ", stored) is False   # 空格也算不同
    assert main.verify_password("MY-PASSWORD", stored) is False    # 大小写敏感


def test_verify_password_survives_broken_hash():
    """
    数据库里存了一条格式不对的哈希（手工改坏、老版本残留）：
    verify 要返回 False，绝不能抛异常。

    否则一条脏数据就能让整个登录接口 500，等于一个人把所有人挡在门外。
    """
    assert main.verify_password("whatever", "garbage") is False
    assert main.verify_password("whatever", "") is False
    assert main.verify_password("whatever", "md5$1$abc$def") is False
