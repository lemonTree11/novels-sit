"""
test_https_cookie.py —— HTTPS 与 Cookie Secure 标记（阶段 14）

要验证的事情只有一件：**Cookie 只在 HTTPS 下才带 Secure，HTTP 下不能带。**

为什么这件事重要：
  Secure 的意思是"浏览器只在加密链路上发送这个 Cookie"。
  上线 HTTPS 后如果漏了它，攻击者在咖啡厅 WiFi 里发一个明文 http 请求，
  浏览器就可能把后台凭证一起带出去，HTTPS 白上了。
  反过来，本地 http 调试时如果把 Secure 写死成 True，浏览器会直接拒收 Cookie，
  书架、阅读进度全部失效 —— 所以必须是"按当前协议动态决定"。

怎么模拟 HTTPS：
  TestClient(app, base_url="https://testserver") 会把请求的 scheme 标成 https，
  对 _is_https() 来说与真实 HTTPS 等价，不需要真证书、真端口。
"""

import main


def _set_cookie_header(response) -> str:
    """取出响应里的 Set-Cookie 头（可能有多条，拼起来判断）"""
    return "; ".join(
        v for k, v in response.headers.items() if k.lower() == "set-cookie"
    )


# ---------------------------------------------------------------------------
# 1. 书架 Cookie
# ---------------------------------------------------------------------------
def test_shelf_cookie_has_no_secure_over_http(client_anon):
    """HTTP 下加入书架：Cookie 不能带 Secure，否则本地 http 调试会失效"""
    resp = client_anon.post("/shelf/1", follow_redirects=False)

    assert resp.status_code == 303
    cookie = _set_cookie_header(resp)
    assert main.SHELF_COOKIE in cookie
    assert "secure" not in cookie.lower(), "HTTP 下不该带 Secure，否则浏览器不收"


def test_shelf_cookie_has_secure_over_https(client_https):
    """HTTPS 下加入书架：Cookie 必须带 Secure"""
    resp = client_https.post("/shelf/1", follow_redirects=False)

    assert resp.status_code == 303
    cookie = _set_cookie_header(resp)
    assert main.SHELF_COOKIE in cookie
    assert "secure" in cookie.lower(), "HTTPS 下必须带 Secure，否则凭证可能明文泄露"


# ---------------------------------------------------------------------------
# 2. 阅读进度 Cookie
# ---------------------------------------------------------------------------
def test_progress_cookie_has_secure_over_https(client_https):
    """HTTPS 下读章节：阅读进度 Cookie 同样要带 Secure"""
    resp = client_https.get("/read/1")

    assert resp.status_code == 200
    cookie = _set_cookie_header(resp)
    assert main.PROGRESS_COOKIE in cookie
    assert "secure" in cookie.lower()


# ---------------------------------------------------------------------------
# 3. 后台凭证 Cookie（最要紧的一个）
# ---------------------------------------------------------------------------
def test_admin_cookie_has_no_secure_over_http(client_anon):
    """HTTP 下登录后台：凭证不带 Secure（本地开发场景）"""
    resp = client_anon.post(
        "/admin/login",
        data={"password": main.ADMIN_PASSWORD, "next": "/admin"},
        follow_redirects=False,
    )

    assert resp.status_code == 303
    cookie = _set_cookie_header(resp)
    assert main.ADMIN_COOKIE in cookie
    assert "secure" not in cookie.lower()


def test_admin_cookie_has_secure_over_https(client_https):
    """HTTPS 下登录后台：凭证必须带 Secure"""
    resp = client_https.post(
        "/admin/login",
        data={"password": main.ADMIN_PASSWORD, "next": "/admin"},
        follow_redirects=False,
    )

    assert resp.status_code == 303
    cookie = _set_cookie_header(resp)
    assert main.ADMIN_COOKIE in cookie
    assert "secure" in cookie.lower()
    # 另外两个属性不能因为加了 Secure 就丢了
    assert "httponly" in cookie.lower()
    assert "samesite" in cookie.lower()


# ---------------------------------------------------------------------------
# 4. 反向代理场景：请求本身是 http，但带 X-Forwarded-Proto: https
# ---------------------------------------------------------------------------
def test_secure_cookie_behind_reverse_proxy(client_anon):
    """
    Nginx 终止 TLS、再以 http 转发给 uvicorn 时的真实情形。

    这时 request.url.scheme 是 http，只有 X-Forwarded-Proto 头能说明"用户其实是 https"。
    如果这里判断错了，线上就会出现"上了 HTTPS 但 Cookie 没 Secure"的假安全。
    """
    resp = client_anon.post(
        "/admin/login",
        data={"password": main.ADMIN_PASSWORD, "next": "/admin"},
        headers={"X-Forwarded-Proto": "https"},
        follow_redirects=False,
    )

    assert resp.status_code == 303
    assert "secure" in _set_cookie_header(resp).lower()
