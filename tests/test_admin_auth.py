"""
test_admin_auth.py —— 后台口令保护用例

被测内容（都在 main.py 里）：
    中间件 admin_guard         拦截所有 /admin 开头的路径（默认拒绝）
    GET  /admin/login          登录表单
    POST /admin/login          校验口令，对了发凭证 Cookie
    POST /admin/logout         清掉凭证

为什么这一组用例值得单独写一个文件？
    鉴权是所有功能里"错一次就全盘失守"的那一类。
    页面渲染错了用户将就着用，鉴权错了等于把后台交给陌生人。
    所以这一组要覆盖三种视角：
        陌生人（client_anon）—— 什么都进不去
        冒充者              —— 伪造 Cookie 也要被识破
        管理员（client）     —— 畅通无阻，且能主动退出

关于"拦截了没有"的判定标准：
    不能只看"返回了 303"就算过。真正的安全要求是
    **被拦下的请求，业务逻辑一行都不能执行**。
    所以删除类用例额外断言"数据库里的书还在" —— 这才叫真的拦住了。
"""

import pytest

import main
from models import Book


# ===========================================================================
# 一、陌生人视角：进不去
# ===========================================================================
def test_admin_home_requires_login(client_anon):
    """未登录访问 /admin → 303 跳登录页，而不是把后台页面吐出来"""
    resp = client_anon.get("/admin", follow_redirects=False)

    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/admin/login")


def test_admin_pages_all_require_login(client_anon):
    """
    **参数化**：后台每一个入口都拦，不能只拦首页。

    这条用例的价值在于"防止将来漏拦"：
    新加一个后台页面忘了保护，只要往这个列表里加一行就会被测出来。
    """
    paths = [
        "/admin",
        "/admin/book/1/edit",
        "/admin/book/1/chapters",
        "/admin/book/1/chapter",
        "/admin/chapter/1/edit",
    ]

    for path in paths:
        resp = client_anon.get(path, follow_redirects=False)
        assert resp.status_code == 303, f"{path} 没有被拦住"
        assert "/admin/login" in resp.headers["location"], f"{path} 跳转地址不对"


def test_login_remembers_original_target(client_anon):
    """被拦住时会记住"你本来想去哪"，登录后能送回去"""
    resp = client_anon.get("/admin/book/1/edit", follow_redirects=False)

    assert resp.status_code == 303
    # next 参数里带着原始路径，斜杠被编码成 %2F
    assert "next=%2Fadmin%2Fbook%2F1%2Fedit" in resp.headers["location"]


def test_front_pages_not_blocked(client_anon):
    """
    **边界**：前台页面必须完全不受影响。

    中间件的条件是 path.startswith("/admin")，
    如果写成 startswith("/a") 或者干脆忘了判断，前台就全挂了。
    这条用例守的就是这条线。
    """
    for path in ["/", "/book/1", "/read/1", "/shelf", "/docs"]:
        assert client_anon.get(path).status_code == 200, f"{path} 被误拦了"


# ===========================================================================
# 二、登录流程
# ===========================================================================
def test_login_page_returns_200(client_anon):
    """登录页能打开，并且有密码输入框"""
    resp = client_anon.get("/admin/login")

    assert resp.status_code == 200
    assert 'name="password"' in resp.text
    assert 'type="password"' in resp.text


def test_login_wrong_password_rejected(client_anon):
    """
    **异常**：口令错误 → 401，并且**不发放**任何凭证 Cookie。

    最容易犯的错是只返回错误提示、却顺手把 Cookie 也设了。
    所以除了看状态码，还要断言 Cookie 没被设置。
    """
    resp = client_anon.post(
        "/admin/login",
        data={"password": "wrong-password", "next": "/admin"},
        follow_redirects=False,
    )

    assert resp.status_code == 401
    assert "口令不正确" in resp.text
    assert main.ADMIN_COOKIE not in resp.cookies

    # 而且这时候访问后台，依然进不去（证明刚才那一步没留后门）
    assert client_anon.get("/admin", follow_redirects=False).status_code == 303


def test_login_empty_password_rejected(client_anon):
    """**边界**：空口令 → 422（被 Form(min_length=1) 拦在业务逻辑之前）"""
    resp = client_anon.post("/admin/login", data={"password": ""})

    assert resp.status_code == 422


def test_login_success_grants_access(client_anon):
    """口令正确 → 303 去后台 + 发凭证 Cookie → 再访问 /admin 就是 200"""
    resp = client_anon.post(
        "/admin/login",
        data={"password": main.ADMIN_PASSWORD, "next": "/admin"},
        follow_redirects=False,
    )

    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin"

    # 凭证不是明文密码，而是它的 HMAC 摘要
    token = client_anon.cookies.get(main.ADMIN_COOKIE)
    assert token == main.admin_token()
    assert main.ADMIN_PASSWORD not in token

    assert client_anon.get("/admin").status_code == 200


def test_login_redirects_to_next(client_anon):
    """带 next 登录后，直接回到原本要去的页面，而不是后台首页"""
    resp = client_anon.post(
        "/admin/login",
        data={"password": main.ADMIN_PASSWORD, "next": "/admin/book/1/edit"},
        follow_redirects=False,
    )

    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin/book/1/edit"


def test_login_ignores_external_next(client_anon):
    """
    **安全**：next 指向外部站点时一律忽略，防"开放重定向"钓鱼。

    攻击方式：把 /admin/login?next=https://假站.com 发给管理员，
    管理员输完密码后被送去假站，可能再次被骗输入口令。
    """
    for evil in ["https://evil.example.com", "//evil.example.com", "/etc/passwd"]:
        resp = client_anon.post(
            "/admin/login",
            data={"password": main.ADMIN_PASSWORD, "next": evil},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert resp.headers["location"] == "/admin", f"{evil} 没有被过滤"


def test_login_page_redirects_when_already_logged_in(client):
    """已登录还去访问登录页 → 直接送回后台，省一次输入"""
    resp = client.get("/admin/login", follow_redirects=False)

    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin"


# ===========================================================================
# 三、冒充者视角：伪造 Cookie 无效
# ===========================================================================
def test_forged_cookie_rejected(client_anon):
    """
    **安全**：随便塞一个 Cookie 值必须无效。

    Cookie 完全由用户控制，谁都能打开开发者工具改。
    所以凭证必须是"服务端算出来的、客户端伪造不出的值"——
    这里是密码的 HMAC 摘要，攻击者不知道密码就算不出来。
    """
    client_anon.cookies.set(main.ADMIN_COOKIE, "i-am-admin-trust-me")

    resp = client_anon.get("/admin", follow_redirects=False)

    assert resp.status_code == 303
    assert "/admin/login" in resp.headers["location"]


def test_cookie_with_plain_password_rejected(client_anon):
    """
    **安全**：直接把明文密码当 Cookie 塞进去也不行。

    凭证是 HMAC 摘要而不是密码本身，所以猜"值就是密码"这条路也堵死了。
    """
    client_anon.cookies.set(main.ADMIN_COOKIE, main.ADMIN_PASSWORD)

    assert client_anon.get("/admin", follow_redirects=False).status_code == 303


# ===========================================================================
# 四、写操作必须被真正拦住
# ===========================================================================
def test_anonymous_delete_does_not_touch_data(client_anon, db_session_factory):
    """
    **核心安全用例**：未登录发删除请求 —— 不仅要 303，
    数据库里的书必须一页没少。

    只断言"状态码 303"是不够的：万一哪天有人把中间件挪到业务逻辑后面，
    状态码可能还是 303，但数据已经删了。所以要回头查库。
    """
    resp = client_anon.post("/admin/book/1/delete", follow_redirects=False)

    assert resp.status_code == 303
    assert "/admin/login" in resp.headers["location"]

    db = db_session_factory()
    try:
        assert db.get(Book, 1) is not None, "书被匿名请求删掉了！"
    finally:
        db.close()


def test_anonymous_create_book_blocked(client_anon, db_session_factory):
    """未登录不能新增书籍 —— 否则等于给陌生人开了投稿口"""
    resp = client_anon.post(
        "/admin/book",
        data={"title": "匿名投毒"},
        follow_redirects=False,
    )

    assert resp.status_code == 303
    assert "/admin/login" in resp.headers["location"]

    db = db_session_factory()
    try:
        assert db.query(Book).filter(Book.title == "匿名投毒").first() is None
    finally:
        db.close()


# ===========================================================================
# 五、退出
# ===========================================================================
def test_logout_clears_cookie(client):
    """
    退出时服务端必须发出"清除 Cookie"的指令。

    这里断言的是响应头里的 Set-Cookie，而不是"客户端 jar 里还有没有值"。
    原因：TestClient（httpx）的 cookie jar 对"手动塞进去的 cookie"
    和"响应里带删除指令的 cookie"匹配不上，会残留一个副本；
    真实浏览器是按 Set-Cookie 里的 Max-Age=0 立即删除的。
    "浏览器里真的被删掉了吗"这件事，交给 E2E 用真 Chromium 验证。
    """
    resp = client.post("/admin/logout", follow_redirects=False)

    assert resp.status_code == 303
    assert resp.headers["location"] == "/"

    set_cookie = resp.headers["set-cookie"]
    assert set_cookie.startswith(f'{main.ADMIN_COOKIE}=""'), set_cookie
    assert "Max-Age=0" in set_cookie, set_cookie
    assert "Path=/" in set_cookie, "Path 必须和设置时一致，否则浏览器删不掉"


def test_anonymous_after_cookie_removed_blocked(client_anon):
    """
    没有凭证 Cookie 的客户端，任何时候都进不去后台。

    这条和 test_logout_clears_cookie 配合，覆盖"退出后到底还能不能进"：
    前者证明服务端下发了删除指令，后者证明"没有 Cookie 就进不去"。
    """
    assert client_anon.get("/admin", follow_redirects=False).status_code == 303
