"""
test_shelf.py —— 书架 + 阅读记录用例（基于 Cookie）

被测接口（都在 main.py 里）：
    POST /shelf/{book_id}         加入书架，303 回详情页
    POST /shelf/{book_id}/remove  移出书架，303 回书架页
    GET  /shelf                   我的书架：收藏的书 + 上次读到哪一章
    GET  /read/{chapter_id}       阅读页，同时把进度写进 Cookie

测试要点（这是本文件最有学习价值的地方）：
    TestClient 自带 Cookie 容器（cookie jar），
    同一个 client 发多次请求会自动携带上一次 Set-Cookie 的内容，
    所以"先访问阅读页 → 再打开书架"这种连续行为可以直接测。
    每条用例都拿了新的 client，因此 Cookie 天然隔离，不会互相干扰。
"""

from main import PROGRESS_COOKIE, SHELF_COOKIE


# ===========================================================================
# 一、空书架
# ===========================================================================
def test_shelf_empty_initially(client):
    """从没加过书时，书架页返回 200，并给出引导文案（不是 404 也不是报错）"""
    resp = client.get("/shelf")

    assert resp.status_code == 200
    assert "书架还是空的" in resp.text


def test_shelf_link_in_header(client):
    """全站导航里有"我的书架"入口"""
    resp = client.get("/")

    assert 'href="/shelf"' in resp.text
    assert "我的书架" in resp.text


# ===========================================================================
# 二、加入书架
# ===========================================================================
def test_add_to_shelf_redirects_back_to_book(client):
    """加入书架后重定向回这本书的详情页（PRG：刷新不会重复提交）"""
    resp = client.post("/shelf/1", follow_redirects=False)

    assert resp.status_code == 303
    assert resp.headers["location"] == "/book/1"


def test_add_to_shelf_sets_cookie(client):
    """加入书架会写入 mini_shelf Cookie，值是这本书的 id"""
    resp = client.post("/shelf/1", follow_redirects=False)

    assert SHELF_COOKIE in resp.cookies
    assert resp.cookies[SHELF_COOKIE] == "1"


def test_shelf_shows_added_book(client):
    """加入后书架页能列出这本书"""
    client.post("/shelf/1")

    resp = client.get("/shelf")

    assert resp.status_code == 200
    assert "测试书籍" in resp.text
    assert "（1 本）" in resp.text


def test_add_same_book_twice_is_idempotent(client):
    """同一本书点两次加入，书架里仍然只有一条（去重）"""
    client.post("/shelf/1")
    client.post("/shelf/1")

    resp = client.get("/shelf")

    assert "（1 本）" in resp.text
    # 书架上这本书只应该有一个条目。
    # 这里数"条目数"而不是数"测试书籍"出现几次：
    # 书名除了标题还会出现在封面的 title 属性里，数文本次数会误判。
    # 断言要盯着"业务意图"（一个条目），不要盯着"某个字符串出现几次"。
    assert resp.text.count('class="shelf-item"') == 1


def test_add_missing_book_404(client):
    """给不存在的书加书架，返回 404，不写入 Cookie"""
    resp = client.post("/shelf/999", follow_redirects=False)

    assert resp.status_code == 404


def test_detail_page_shows_shelf_state(client):
    """详情页的按钮状态跟着 Cookie 变：未收藏显示"加入书架"，收藏后显示"已在书架" """
    before = client.get("/book/1").text
    assert "+ 加入书架" in before
    assert "已在书架" not in before

    client.post("/shelf/1")

    after = client.get("/book/1").text
    assert "已在书架" in after
    assert "+ 加入书架" not in after


# ===========================================================================
# 三、移出书架
# ===========================================================================
def test_remove_from_shelf(client):
    """移出后书架恢复为空，并重定向回书架页"""
    client.post("/shelf/1")

    resp = client.post("/shelf/1/remove", follow_redirects=False)

    assert resp.status_code == 303
    assert resp.headers["location"] == "/shelf"
    assert "书架还是空的" in client.get("/shelf").text


def test_remove_book_not_in_shelf_is_harmless(client):
    """移除一本本来就不在书架里的书：不报错，书架依然是空"""
    resp = client.post("/shelf/999/remove", follow_redirects=False)

    assert resp.status_code == 303
    assert "书架还是空的" in client.get("/shelf").text


# ===========================================================================
# 四、阅读记录（自动记录 + 继续阅读）
# ===========================================================================
def test_reading_records_progress_cookie(client):
    """打开阅读页会自动写入进度 Cookie，格式是 "书id-章节id" """
    resp = client.get("/read/2")

    assert resp.status_code == 200
    assert PROGRESS_COOKIE in resp.cookies
    assert resp.cookies[PROGRESS_COOKIE] == "1-2"


def test_shelf_shows_last_chapter(client):
    """读过第二章后，书架页显示"上次读到：第二章"并给出继续阅读的链接"""
    client.post("/shelf/1")
    client.get("/read/2")

    resp = client.get("/shelf")
    html = resp.text

    assert "上次读到" in html
    assert "第二章" in html
    assert 'href="/read/2"' in html


def test_progress_updates_to_latest_chapter(client):
    """
    连续读多章后，书架显示的是"最新"的那一章，而不是第一次读的。
    验证的是 Cookie 覆盖写入逻辑。
    """
    client.post("/shelf/1")
    client.get("/read/1")     # 先读第一章
    client.get("/read/2")     # 再读第二章

    html = client.get("/shelf").text

    assert 'href="/read/2"' in html
    assert 'href="/read/1"' not in html


def test_shelf_without_progress_shows_not_started(client):
    """只收藏没读过时，显示"还没开始读" """
    client.post("/shelf/1")

    html = client.get("/shelf").text

    assert "还没开始读" in html


# ===========================================================================
# 五、脏 Cookie 容错（真实用户会遇到：手动改 Cookie、清了数据但 Cookie 还在）
# ===========================================================================
def test_shelf_ignores_garbage_cookie(client):
    """
    书架 Cookie 被改成乱码时，页面要正常打开（200 + 空书架），不能 500。
    这是"永远不要相信客户端数据"的具体体现。
    """
    client.cookies.set(SHELF_COOKIE, "abc..x-1.@@")

    resp = client.get("/shelf")

    assert resp.status_code == 200
    assert "书架还是空的" in resp.text


def test_shelf_skips_deleted_book(client):
    """
    Cookie 里存着一本已经被删除的书（id=999）时，直接跳过，不报错。
    场景：用户收藏了一本书，作者后来把书删了。
    """
    client.cookies.set(SHELF_COOKIE, "999")

    resp = client.get("/shelf")

    assert resp.status_code == 200
    assert "书架还是空的" in resp.text


def test_shelf_ignores_progress_of_other_book(client):
    """
    进度 Cookie 里记的章节不属于这本书时，不显示"上次读到"，只显示"还没开始读"。
    场景：书被删除后重建，章节 id 对不上了。
    """
    client.post("/shelf/1")
    # 章节 999 不存在，属于脏数据
    client.cookies.set(PROGRESS_COOKIE, "1-999")

    html = client.get("/shelf").text

    assert "还没开始读" in html
    assert "上次读到" not in html
