"""
test_pages.py —— 页面接口自动化用例

被测对象：main.py 里的 4 个路由
    GET /                  首页：书籍列表
    GET /book/{book_id}    书籍详情 + 目录
    GET /read/{chapter_id} 章节阅读 + 上下章导航
    GET /static/...        静态资源

设计思路（测试用例的两条基本线）：
    正常场景：数据存在时，返回 200，页面内容是预期的
    异常场景：数据不存在时，返回 404，而不是 500

运行方式：
    python -m pytest            # 跑全部
    python -m pytest -v         # 显示每条用例名
    python -m pytest -k read    # 只跑名字里带 read 的用例
"""

import pytest


# ===========================================================================
# 一、正常场景：首页
# ===========================================================================
def test_home_returns_200(client):
    """首页能正常打开，状态码 200，返回的是 HTML"""
    resp = client.get("/")

    assert resp.status_code == 200
    # 响应头里的 content-type 用来确认返回的是网页而不是 JSON
    assert "text/html" in resp.headers["content-type"]


def test_home_shows_book_list(client):
    """首页要把数据库里的书显示出来（书名、作者、简介都要在）"""
    resp = client.get("/")
    html = resp.text

    assert "书籍列表" in html          # 页面小标题
    assert "测试书籍" in html          # 数据里的书名
    assert "测试作者" in html          # 数据里的作者


def test_home_has_link_to_detail(client):
    """首页的书名要能点进详情页，链接地址是 /book/{id}"""
    resp = client.get("/")

    assert 'href="/book/1"' in resp.text


# ===========================================================================
# 二、正常场景：书籍详情页
# ===========================================================================
def test_book_detail_returns_200(client):
    """书籍详情页正常打开"""
    resp = client.get("/book/1")

    assert resp.status_code == 200
    assert "测试书籍" in resp.text


def test_book_detail_shows_all_chapters(client):
    """详情页的目录要列出这本书的全部章节，并且顺序是 sort 决定的"""
    resp = client.get("/book/1")
    html = resp.text

    assert "第一章" in html
    assert "第二章" in html
    # 同时校验顺序：第一章要出现在第二章前面
    # find 返回子串首次出现的下标，下标更小说明位置更靠前
    assert html.find("第一章") < html.find("第二章")


def test_book_detail_chapter_link(client):
    """目录里的章节链接要指向阅读页 /read/{chapter_id}"""
    resp = client.get("/book/1")

    assert 'href="/read/1"' in resp.text
    assert 'href="/read/2"' in resp.text


# ===========================================================================
# 三、正常场景：阅读页与"上一章 / 下一章"边界逻辑
#    这是本项目最容易写错的地方，重点测边界
# ===========================================================================
def test_read_first_chapter_no_prev(client):
    """第一章：应该是"没有上一章、有下一章" """
    resp = client.get("/read/1")
    html = resp.text

    assert resp.status_code == 200
    assert "第一章的正文内容" in html      # 正文显示出来了

    # 边界断言：第一章不该出现"上一章"链接
    assert "上一章" not in html
    # 但要能跳到第二章
    assert 'href="/read/2"' in html
    assert "下一章" in html


def test_read_last_chapter_no_next(client):
    """最后一章：应该是"有上一章、没有下一章" """
    resp = client.get("/read/2")
    html = resp.text

    assert resp.status_code == 200
    assert "第二章的正文内容" in html

    # 边界断言：最后一章不该出现"下一章"链接
    assert "下一章" not in html
    # 但要能回到第一章
    assert 'href="/read/1"' in html
    assert "上一章" in html


def test_read_has_catalog_link(client):
    """阅读页要能一键回到本书目录"""
    resp = client.get("/read/1")

    assert 'href="/book/1"' in resp.text
    assert "目录" in resp.text


# ===========================================================================
# 四、异常场景：数据不存在，必须 404 而不能 500
#    这是回归测试的重点：以后改代码如果把防御性判断删了，这两个用例会立刻失败
# ===========================================================================
@pytest.mark.parametrize(
    "url, expect_word",
    [
        ("/book/999", "这本书不存在"),
        ("/read/999", "这个章节不存在"),
    ],
    # ids 给每组数据起个人类可读的名字，报告里就不会显示成一串乱码
    ids=["书籍不存在", "章节不存在"],
)
def test_not_found_pages(client, url, expect_word):
    """
    书或章节不存在时，返回 404 状态码 + 友好提示页。

    @pytest.mark.parametrize 是"参数化"：
    一份代码跑多组数据，两组数据分别测两种 404，
    失败时报告里会显示是哪一组数据挂了。
    """
    resp = client.get(url)

    assert resp.status_code == 404, f"{url} 应该返回 404，实际返回 {resp.status_code}"
    assert expect_word in resp.text
    # 顺带确认没有把 500 错误页暴露给用户
    assert "Internal Server Error" not in resp.text


# ===========================================================================
# 五、参数校验：路径参数类型不对时的表现
# ===========================================================================
def test_book_id_must_be_int(client):
    """
    /book/abc 里 book_id 声明成了 int，FastAPI 会自动做类型校验，
    返回 422（Unprocessable Entity）而不是 500 崩溃。
    这是"框架兜底"的一种体现，测试里值得记录下来。
    """
    resp = client.get("/book/abc")

    assert resp.status_code == 422


# ===========================================================================
# 六、静态资源与接口文档
# ===========================================================================
def test_static_css_available(client):
    """样式表能被正常加载，否则页面打开是裸 HTML"""
    resp = client.get("/static/style.css")

    assert resp.status_code == 200
    assert "text/css" in resp.headers["content-type"]
    assert "body" in resp.text


def test_docs_page_available(client):
    """FastAPI 自动生成的接口文档页要能打开（部署后可直接当接口手册用）"""
    resp = client.get("/docs")

    assert resp.status_code == 200


# ===========================================================================
# 七、阅读页的阅读设置（字号 / 背景色）
#    这部分逻辑跑在浏览器里，pytest 测不到 localStorage 的实际效果，
#    但可以测"页面契约"：工具栏元素、脚本引用、脚本文件本身是否可访问。
#    真正的交互验证留给阶段 12 的 Playwright 端到端用例。
# ===========================================================================
def test_reader_toolbar_present(client):
    """阅读页要渲染出字号和背景色按钮"""
    resp = client.get("/read/1")
    html = resp.text

    assert "reader-toolbar" in html
    # 字号 +/- 按钮
    assert 'data-font="-1"' in html
    assert 'data-font="1"' in html
    # 四种背景色按钮
    for theme in ("light", "sepia", "green", "dark"):
        assert f'data-theme="{theme}"' in html
    # 复位按钮
    assert 'id="reader-reset"' in html


def test_reader_script_included(client):
    """阅读页要引入 reader.js，其他页面不需要（避免无意义加载）"""
    read_page = client.get("/read/1").text
    assert '/static/reader.js' in read_page

    home_page = client.get("/").text
    assert "reader.js" not in home_page


def test_reader_js_available(client):
    """脚本文件能被正常加载，且内容里包含关键的 localStorage 读写"""
    resp = client.get("/static/reader.js")

    assert resp.status_code == 200
    assert "javascript" in resp.headers["content-type"]
    # 存储键名和主题应用逻辑是这套功能的骨架，确认脚本没被截断
    assert "mini-reader-settings" in resp.text
    assert "data-reader-theme" in resp.text
