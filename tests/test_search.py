"""
test_search.py —— 首页搜索 + 分页用例

被测接口：GET /（main.py 的 index 函数）
可接受的查询参数：
    q     搜索关键字，匹配书名或作者，忽略大小写
    page  页码，从 1 开始

本文件覆盖四类场景：
    1. 搜索命中（按书名、按作者、大小写不敏感）
    2. 搜索未命中 / 关键字为空
    3. 分页（首页、中间页、末页、越界页码、非法页码）
    4. 搜索与分页的组合（翻页时关键字不能丢）

分页用例需要比默认数据更多的书，所以在用例里用 db_session_factory
直接往测试库里插数据 —— client 和 db_session_factory 是同一个函数级夹具实例，
所以在测试里插入的数据，client 发请求时能看到。
"""

import pytest

from main import PAGE_SIZE
from models import Book


def _fill_books(db_session_factory, count: int, prefix: str = "批量书"):
    """
    往测试库里批量插书，返回插入后的书名列表。

    抽成小工具函数，避免每个分页用例都写一遍循环。
    已经有一本 id=1 的"测试书籍"，所以新书的 id 从 2 开始。
    """
    db = db_session_factory()
    titles = []
    for i in range(1, count + 1):
        title = f"{prefix}{i}"
        db.add(Book(title=title, author="批量作者", intro=f"第 {i} 本"))
        titles.append(title)
    db.commit()
    db.close()
    return titles


def _book_count(html: str) -> int:
    """
    数一数页面里渲染了几本书：每个书籍卡片都有 class="book-item"。
    用字符串计数是最简单的做法，够用且不需要引入 HTML 解析库。
    """
    return html.count('class="book-item"')


# ===========================================================================
# 一、搜索：命中
# ===========================================================================
def test_search_by_title(client):
    """按书名搜索，只返回匹配的书"""
    resp = client.get("/", params={"q": "测试"})

    assert resp.status_code == 200
    assert "测试书籍" in resp.text
    # 页面上要有"共找到 1 本"这类提示
    assert "共找到 1 本" in resp.text


def test_search_by_author(client):
    """按作者搜索也能命中（后端是 title OR author 的模糊匹配）"""
    resp = client.get("/", params={"q": "测试作者"})

    assert resp.status_code == 200
    assert "测试书籍" in resp.text


def test_search_is_case_insensitive(client, db_session_factory):
    """
    大小写不敏感：库里存的是 "Python入门"，用小写 python 也能搜到。
    这验证的是 ilike 的效果；如果用 like，在部分数据库上会区分大小写。
    """
    db = db_session_factory()
    db.add(Book(title="Python入门", author="张三", intro="编程书"))
    db.commit()
    db.close()

    resp = client.get("/", params={"q": "python"})

    assert resp.status_code == 200
    assert "Python入门" in resp.text


def test_search_keyword_is_trimmed(client):
    """
    关键字前后的空格会被去掉，不会因为用户多敲了空格就搜不到。
    注意 URL 里的空格要编码成 %20，TestClient 用 params 传参会自动处理。
    """
    resp = client.get("/", params={"q": "  测试  "})

    assert "测试书籍" in resp.text


# ===========================================================================
# 二、搜索：未命中 / 空关键字
# ===========================================================================
def test_search_no_result(client):
    """搜不到时返回 200（不是 404），并给出"换个关键字"的提示"""
    resp = client.get("/", params={"q": "根本不存在的书"})

    assert resp.status_code == 200
    assert _book_count(resp.text) == 0
    assert "没有找到" in resp.text


def test_search_empty_keyword_shows_all(client):
    """关键字为空时等同于不搜索，返回全部书籍"""
    resp = client.get("/", params={"q": ""})

    assert resp.status_code == 200
    assert "测试书籍" in resp.text


def test_search_keyword_too_long_rejected(client):
    """
    关键字超过 50 字会被 Query(max_length=50) 拦下来，返回 422。
    这类校验能防止超长字符串打到数据库上做无意义的模糊查询。
    """
    resp = client.get("/", params={"q": "书" * 51})

    assert resp.status_code == 422


# ===========================================================================
# 三、分页
# ===========================================================================
def test_pagination_not_shown_when_single_page(client):
    """只有 1 页时，不显示分页条（数据太少，翻页是干扰）"""
    resp = client.get("/")

    assert resp.status_code == 200
    assert "pagination" not in resp.text


def test_pagination_first_page(client, db_session_factory):
    """第 1 页：显示 PAGE_SIZE 本书，有"下一页"，没有可点的"上一页" """
    _fill_books(db_session_factory, 12)   # 加上原有的 1 本，共 13 本 → 3 页

    resp = client.get("/")
    html = resp.text

    assert resp.status_code == 200
    assert _book_count(html) == PAGE_SIZE
    assert "第 1 / 3 页" in html
    assert "下一页" in html


def test_pagination_second_page_is_offset(client, db_session_factory):
    """
    第 2 页显示的是"另外一批"书，和第 1 页不能重复。
    这是分页最容易写错的地方：offset 算错会导致第 1、2 页内容一样。
    """
    _fill_books(db_session_factory, 12)

    page1 = client.get("/", params={"page": 1}).text
    page2 = client.get("/", params={"page": 2}).text

    assert _book_count(page2) == PAGE_SIZE
    assert "第 2 / 3 页" in page2

    # 两页的书名不应该重复：第 1 页第一本书，在第 2 页里找不到
    first_title_page1 = "批量书1"
    assert first_title_page1 in page1
    assert first_title_page1 not in page2


def test_pagination_last_page(client, db_session_factory):
    """最后一页：剩下的条数不足一页，且"下一页"不可点"""
    _fill_books(db_session_factory, 12)   # 13 本 → 第 3 页只有 3 本

    resp = client.get("/", params={"page": 3})
    html = resp.text

    assert _book_count(html) == 3
    assert "第 3 / 3 页" in html
    # 末页的"下一页"应该是禁用状态的 span，而不是可点链接
    assert 'href="/?q=&page=4"' not in html


def test_pagination_page_too_large_is_clamped(client, db_session_factory):
    """
    页码越界（?page=999）：不报错、不白屏，自动按最后一页显示。
    这是体验上的容错——用户手改 URL 或书被删除后旧链接仍可用。
    """
    _fill_books(db_session_factory, 12)

    resp = client.get("/", params={"page": 999})

    assert resp.status_code == 200
    assert "第 3 / 3 页" in resp.text        # 被纠正成最后一页
    assert _book_count(resp.text) == 3


@pytest.mark.parametrize("bad_page", [0, -1])
def test_pagination_invalid_page_rejected(client, bad_page):
    """page=0 或负数：Query(ge=1) 直接拦掉，返回 422"""
    resp = client.get("/", params={"page": bad_page})

    assert resp.status_code == 422


def test_pagination_non_int_page_rejected(client):
    """page=abc：类型转换失败，返回 422"""
    resp = client.get("/", params={"page": "abc"})

    assert resp.status_code == 422


# ===========================================================================
# 四、搜索 + 分页组合
# ===========================================================================
def test_pagination_keeps_search_keyword_in_links(client, db_session_factory):
    """
    带关键字搜索后，翻页链接必须把关键字带上，
    否则用户点"下一页"搜索条件就丢了，会看到全部书。
    """
    _fill_books(db_session_factory, 12, prefix="测试书")   # 12 本 + 1 本"测试书籍"

    resp = client.get("/", params={"q": "测试", "page": 1})
    html = resp.text

    assert resp.status_code == 200
    # 链接里要同时出现关键字（中文会被 urlencode 成 %E6%B5%8B%E8%AF%95）和页码
    assert "q=%E6%B5%8B%E8%AF%95" in html
    assert "page=2" in html


def test_search_with_pagination_second_page(client, db_session_factory):
    """搜索 + 第 2 页能同时生效，且总数是搜索结果的总数"""
    _fill_books(db_session_factory, 12, prefix="测试书")   # 命中 13 本 → 3 页

    resp = client.get("/", params={"q": "测试", "page": 2})
    html = resp.text

    assert resp.status_code == 200
    assert "共找到 13 本" in html
    assert "第 2 / 3 页" in html
    assert _book_count(html) == PAGE_SIZE
