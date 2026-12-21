"""
test_admin.py —— 后台管理功能用例

被测接口（都在 main.py 里）：
    GET  /admin                          后台首页：书籍列表 + 新增书籍表单
    POST /admin/book                     新增一本书
    GET  /admin/book/{book_id}/chapter   新增章节的表单页
    POST /admin/book/{book_id}/chapter   新增一个章节

后台功能是"写操作"，和前台只读页面不同的三个测试重点：
    1. 提交成功后要重定向（303），而不是直接返回 200
    2. 数据要真的落库了（再查一次列表能查到）
    3. 必填项缺失 / 数据不存在时，要返回 422 或 404，不能 500

关于重定向的测试技巧：
    TestClient 默认 follow_redirects=True，会自动跟着 303 跳到新地址，
    这时 resp.status_code 是 200（跳转后的页面），看不到 303。
    想断言"确实发生了重定向"，要在请求里加 follow_redirects=False。
"""


# ===========================================================================
# 一、后台首页
# ===========================================================================
def test_admin_home_returns_200(client):
    """后台首页能打开，并显示新增表单"""
    resp = client.get("/admin")

    assert resp.status_code == 200
    assert "后台管理" in resp.text
    assert "新增书籍" in resp.text


def test_admin_home_lists_existing_books(client):
    """后台首页要列出已有的书，并给出"章节管理"和"编辑"的入口"""
    resp = client.get("/admin")

    assert "测试书籍" in resp.text
    # 加了编辑/删除功能后，列表里的入口从"添加章节"改成了"章节管理"，
    # 这条断言也跟着改 —— 界面改了，对应的测试必须同步更新，
    # 否则测试就变成"守着旧行为不放"的绊脚石。
    assert 'href="/admin/book/1/chapters"' in resp.text
    assert 'href="/admin/book/1/edit"' in resp.text
    assert 'action="/admin/book/1/delete"' in resp.text


# ===========================================================================
# 二、新增书籍
# ===========================================================================
def test_create_book_redirects(client):
    """
    提交新增书籍表单后，应该返回 303 重定向到 /admin。

    这里必须 follow_redirects=False，
    否则 TestClient 会自己跟着跳过去，你只能看到跳转后的 200。
    """
    resp = client.post(
        "/admin/book",
        data={"title": "新书", "author": "作者甲", "intro": "新书简介"},
        follow_redirects=False,
    )

    assert resp.status_code == 303
    # Location 响应头告诉浏览器接下来去哪个地址
    assert resp.headers["location"] == "/admin"


def test_create_book_appears_on_home(client):
    """
    新增后要真的落库：回到前台首页，能看到这本新书。

    这条是"联动用例"：把后台写操作和前台读页面串起来验证，
    比单独断言 status_code 更有价值。
    """
    client.post(
        "/admin/book",
        data={"title": "数据库实战", "author": "作者乙", "intro": "内容简介"},
    )

    home = client.get("/")

    assert home.status_code == 200
    assert "数据库实战" in home.text
    assert "作者乙" in home.text


def test_create_book_only_title_required(client):
    """作者和简介是选填，只填书名也能创建成功"""
    resp = client.post(
        "/admin/book",
        data={"title": "只有书名"},
        follow_redirects=False,
    )

    assert resp.status_code == 303
    assert "只有书名" in client.get("/").text


def test_create_book_without_title_rejected(client):
    """
    书名必填：不传 title 时 FastAPI 的参数校验会拦下来，返回 422。
    这是"接口防御"的体现——脏数据根本进不了数据库。
    """
    resp = client.post("/admin/book", data={"author": "没有书名"})

    assert resp.status_code == 422
    # 确认没有产生脏数据
    assert "没有书名" not in client.get("/admin").text


def test_create_book_with_blank_title_rejected(client):
    """
    只填空格也不行：Form(min_length=1) 会先把空字符串拦掉。
    顺带说明：仅靠前端的 required 校验不够，后端必须自己校验。
    """
    resp = client.post("/admin/book", data={"title": ""})

    assert resp.status_code == 422


# ===========================================================================
# 三、新增章节
# ===========================================================================
def test_chapter_form_page_returns_200(client):
    """给存在的书打开"新增章节"表单页"""
    resp = client.get("/admin/book/1/chapter")

    assert resp.status_code == 200
    assert "测试书籍" in resp.text          # 页面上要显示是哪本书
    assert 'action="/admin/book/1/chapter"' in resp.text


def test_chapter_form_for_missing_book_404(client):
    """给不存在的书打开表单，返回 404"""
    resp = client.get("/admin/book/999/chapter")

    assert resp.status_code == 404


def test_create_chapter_redirects_to_book(client):
    """提交章节后，重定向到这本书的详情页"""
    resp = client.post(
        "/admin/book/1/chapter",
        data={"title": "第三章", "content": "第三章的正文"},
        follow_redirects=False,
    )

    assert resp.status_code == 303
    assert resp.headers["location"] == "/book/1"


def test_create_chapter_appears_in_catalog(client):
    """新增的章节要出现在目录里，并且能点开阅读"""
    client.post(
        "/admin/book/1/chapter",
        data={"title": "第三章", "content": "第三章的正文"},
    )

    detail = client.get("/book/1")
    assert "第三章" in detail.text

    # 目录里第一章、第二章、第三章的顺序要正确
    assert detail.text.find("第一章") < detail.text.find("第二章") < detail.text.find("第三章")


def test_create_chapter_auto_sort(client):
    """
    章节序号自动递增：新章节排在最后。
    验证方式：新增后打开"最后一章"，它应该是没有"下一章"的，
    说明它确实成了末章。
    """
    client.post(
        "/admin/book/1/chapter",
        data={"title": "第三章", "content": "新的末章正文"},
    )

    # 先拿到详情页，看第三章的阅读链接里 id 是多少
    import re

    detail = client.get("/book/1").text
    match = re.search(r'href="/read/(\d+)">第三章', detail)
    assert match, "目录里没有找到第三章的链接"

    read_page = client.get(f"/read/{match.group(1)}").text
    assert "新的末章正文" in read_page
    assert "下一章" not in read_page        # 是末章，没有下一章
    assert "上一章" in read_page            # 有上一章可回


def test_create_chapter_for_missing_book_404(client):
    """给不存在的书提交章节，返回 404，且不会插入孤儿数据"""
    resp = client.post(
        "/admin/book/999/chapter",
        data={"title": "孤儿章节", "content": "正文"},
    )

    assert resp.status_code == 404
    assert "孤儿章节" not in client.get("/").text


def test_create_chapter_content_required(client):
    """章节正文必填，不传返回 422"""
    resp = client.post("/admin/book/1/chapter", data={"title": "只有标题"})

    assert resp.status_code == 422
