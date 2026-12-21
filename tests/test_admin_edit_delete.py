"""
test_admin_edit_delete.py —— 编辑 / 删除 / 封面图上传用例

被测接口（都在 main.py 里）：
    GET  /admin/book/{book_id}/edit        编辑书籍的表单页
    POST /admin/book/{book_id}/edit        保存书籍修改（可换封面、可删封面）
    POST /admin/book/{book_id}/delete      删除书籍（连带章节和封面文件）
    GET  /admin/book/{book_id}/chapters    章节管理页
    GET  /admin/chapter/{chapter_id}/edit  编辑章节的表单页
    POST /admin/chapter/{chapter_id}/edit  保存章节修改
    POST /admin/chapter/{chapter_id}/delete 删除章节
    POST /admin/book                       新增书籍（现在支持附带封面）

和"新增"相比，"编辑 / 删除"多出三类必须验证的东西：
    1. 覆盖写：改完要真的改了，旧值不能还留着
    2. 级联删除：删书必须把章节一起删掉，不能留下指不到书的孤儿数据
    3. 副作用清理：换封面之后，磁盘上的旧图要删掉，否则文件会越堆越多

封面用例的特别处理：
    真实的 static/covers/ 是项目目录，测试往里写文件会弄脏工作区。
    所以用 monkeypatch 把 main.COVER_DIR 临时指到 pytest 的 tmp_path，
    跑完自动清理。这招叫"打补丁替换全局常量"，是隔离外部依赖的标准做法。
"""

import pytest

import main
from models import Book, Chapter


# ===========================================================================
# 夹具：把封面目录改到临时目录
# ===========================================================================
@pytest.fixture()
def cover_dir(tmp_path, monkeypatch):
    """
    返回一个临时封面目录，并把 main.py 里的 COVER_DIR 指向它。

    monkeypatch 的妙处：用例结束后会自动把 COVER_DIR 还原成原值，
    不用担心污染后面的用例。
    """
    d = tmp_path / "covers"
    d.mkdir()
    monkeypatch.setattr(main, "COVER_DIR", d)
    return d


def _book_field(db_session_factory, book_id, field):
    """查一本书的某个字段值。用完立刻关会话，避免连接泄漏。"""
    db = db_session_factory()
    try:
        book = db.get(Book, book_id)
        return getattr(book, field) if book else None
    finally:
        db.close()


def _chapter_field(db_session_factory, chapter_id, field):
    db = db_session_factory()
    try:
        chapter = db.get(Chapter, chapter_id)
        return getattr(chapter, field) if chapter else None
    finally:
        db.close()


# ===========================================================================
# 一、编辑书籍
# ===========================================================================
def test_edit_book_form_shows_current_values(client):
    """编辑页要预填当前值，否则用户改一个字段得把其他字段重新输一遍"""
    resp = client.get("/admin/book/1/edit")

    assert resp.status_code == 200
    assert 'value="测试书籍"' in resp.text
    assert 'value="测试作者"' in resp.text
    assert "这是测试用的简介" in resp.text


def test_edit_book_form_missing_book_404(client):
    """**异常**：编辑不存在的书，返回友好的 404 页而不是 500"""
    resp = client.get("/admin/book/999/edit")

    assert resp.status_code == 404
    assert "这本书不存在" in resp.text


def test_edit_book_updates_title(client):
    """提交修改后 303 回后台，并且前台首页能看到新书名"""
    resp = client.post(
        "/admin/book/1/edit",
        data={"title": "改过的书名", "author": "改过的作者", "intro": "改过的简介"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin"

    home = client.get("/")
    assert "改过的书名" in home.text
    assert "改过的作者" in home.text
    # 旧值必须消失，这是"覆盖写"和"追加写"最重要的区别
    assert "测试书籍" not in home.text


def test_edit_book_blank_title_rejected(client, db_session_factory):
    """**异常**：书名清空 → 422，且数据库里的旧值不能被改掉"""
    resp = client.post(
        "/admin/book/1/edit",
        data={"title": "", "author": "x", "intro": "y"},
    )

    assert resp.status_code == 422
    # 校验在写库之前生效，所以数据没被动过
    assert _book_field(db_session_factory, 1, "title") == "测试书籍"


def test_edit_book_partial_change_keeps_others(client, db_session_factory):
    """只改作者，书名和简介保持原样 —— 防"表单没回填导致字段被清空"这种事故"""
    client.post(
        "/admin/book/1/edit",
        data={"title": "测试书籍", "author": "新作者", "intro": "这是测试用的简介"},
    )

    assert _book_field(db_session_factory, 1, "author") == "新作者"
    assert _book_field(db_session_factory, 1, "title") == "测试书籍"


# ===========================================================================
# 二、删除书籍（级联）
# ===========================================================================
def test_delete_book_redirects_to_admin(client):
    """删除后 303 回后台列表"""
    resp = client.post("/admin/book/1/delete", follow_redirects=False)

    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin"

    # 后台列表里已经看不到这本书了
    assert "测试书籍" not in client.get("/admin").text


def test_delete_book_cascades_chapters(client):
    """
    **核心逻辑**：删书必须连带删章节。

    如果只删 books 表的记录，chapters 表里会留下一堆 book_id=1 的孤儿数据，
    既占空间，又可能让详情页/阅读页读到"没有书的章节"。
    """
    client.post("/admin/book/1/delete")

    # 书没了
    assert client.get("/book/1").status_code == 404
    # 它的章节也没了
    assert client.get("/read/1").status_code == 404
    assert client.get("/read/2").status_code == 404


def test_delete_missing_book_404(client):
    """**异常**：删不存在的书 → 404，不是 500"""
    assert client.post("/admin/book/999/delete").status_code == 404


def test_delete_book_then_shelf_ignores_it(client):
    """
    用户收藏过这本书，书被删了之后书架不能 500。
    Cookie 里存的是 id，删库不会同步删用户的 Cookie，所以必须容错。
    """
    client.cookies.set("mini_shelf", "1")
    client.post("/admin/book/1/delete")

    resp = client.get("/shelf")

    assert resp.status_code == 200
    assert "书架还是空的" in resp.text


# ===========================================================================
# 三、章节管理页
# ===========================================================================
def test_chapter_list_page_returns_200(client):
    """章节管理页列出所有章节，并给出编辑/删除入口"""
    resp = client.get("/admin/book/1/chapters")

    assert resp.status_code == 200
    assert "第一章" in resp.text
    assert "第二章" in resp.text
    assert 'href="/admin/chapter/1/edit"' in resp.text
    assert 'action="/admin/chapter/1/delete"' in resp.text


def test_chapter_list_missing_book_404(client):
    assert client.get("/admin/book/999/chapters").status_code == 404


# ===========================================================================
# 四、编辑章节
# ===========================================================================
def test_edit_chapter_form_shows_current_values(client):
    resp = client.get("/admin/chapter/1/edit")

    assert resp.status_code == 200
    assert 'value="第一章"' in resp.text
    assert "第一章的正文内容" in resp.text


def test_edit_chapter_form_missing_404(client):
    assert client.get("/admin/chapter/999/edit").status_code == 404


def test_edit_chapter_updates_title_and_content(client, db_session_factory):
    """改完 303 回目录页，阅读页显示的是新标题和新正文"""
    resp = client.post(
        "/admin/chapter/1/edit",
        data={"title": "第一章（修订版）", "content": "这是修改后的正文"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/book/1"

    read = client.get("/read/1")
    assert "第一章（修订版）" in read.text
    assert "这是修改后的正文" in read.text

    assert _chapter_field(db_session_factory, 1, "content") == "这是修改后的正文"


def test_edit_chapter_blank_content_rejected(client, db_session_factory):
    """**异常**：正文清空 → 422，旧正文保留"""
    resp = client.post(
        "/admin/chapter/1/edit",
        data={"title": "第一章", "content": ""},
    )

    assert resp.status_code == 422
    assert _chapter_field(db_session_factory, 1, "content") == "第一章的正文内容"


def test_edit_chapter_does_not_change_sort(client, db_session_factory):
    """编辑只改文字，不动排序号 —— 否则目录顺序会被打乱"""
    client.post(
        "/admin/chapter/2/edit",
        data={"title": "第二章（改名）", "content": "新正文"},
    )

    assert _chapter_field(db_session_factory, 2, "sort") == 2


# ===========================================================================
# 五、删除章节
# ===========================================================================
def test_delete_chapter_redirects_to_book(client):
    resp = client.post("/admin/chapter/2/delete", follow_redirects=False)

    assert resp.status_code == 303
    assert resp.headers["location"] == "/book/1"


def test_delete_chapter_removes_it_only(client, db_session_factory):
    """只删这一章：其他章节和书都还在"""
    client.post("/admin/chapter/2/delete")

    assert client.get("/read/2").status_code == 404
    # 第一章仍然能读
    assert client.get("/read/1").status_code == 200
    assert client.get("/book/1").status_code == 200
    assert _chapter_field(db_session_factory, 1, "title") == "第一章"


def test_delete_missing_chapter_404(client):
    assert client.post("/admin/chapter/999/delete").status_code == 404


# ===========================================================================
# 六、封面图上传
# ===========================================================================
def test_create_book_with_cover(client, cover_dir, db_session_factory):
    """传了封面：文件真的落盘、数据库存的是 /static/covers/ 路径、前台有 img 标签"""
    resp = client.post(
        "/admin/book",
        data={"title": "有封面的书", "author": "作者", "intro": "简介"},
        files={"cover": ("cover.jpg", b"fake-jpeg-bytes", "image/jpeg")},
        follow_redirects=False,
    )
    assert resp.status_code == 303

    # 文件落在临时目录里，且是一次性随机名（不是用户传的 cover.jpg）
    files = list(cover_dir.iterdir())
    assert len(files) == 1
    assert files[0].suffix == ".jpg"
    assert files[0].name != "cover.jpg", "必须重命名，否则同名文件会互相覆盖"

    # 数据库里存的是访问路径，不是文件名
    cover = _book_field(db_session_factory, 2, "cover")
    assert cover == f"/static/covers/{files[0].name}"

    # 前台首页渲染出 img 标签
    assert f'src="{cover}"' in client.get("/").text


def test_create_book_rejects_bad_extension(client, cover_dir):
    """
    **异常**：非图片扩展名一律拒绝。

    这条用例防的是"上传 .html/.svg 后浏览器执行脚本"这类安全问题，
    也就是常说的存储型 XSS 入口。
    """
    resp = client.post(
        "/admin/book",
        data={"title": "坏图"},
        files={"cover": ("evil.html", b"<script>alert(1)</script>", "text/html")},
        follow_redirects=False,
    )

    assert resp.status_code == 400
    assert "封面只支持" in resp.text
    # 校验发生在写文件之前，磁盘上不该留下任何东西
    assert list(cover_dir.iterdir()) == []


def test_create_book_rejects_oversize_cover(client, cover_dir):
    """**边界**：超过 2MB 拒绝（差 1 字节也要拦住）"""
    too_big = b"x" * (2 * 1024 * 1024 + 1)

    resp = client.post(
        "/admin/book",
        data={"title": "大图"},
        files={"cover": ("big.png", too_big, "image/png")},
        follow_redirects=False,
    )

    assert resp.status_code == 400
    assert "2MB" in resp.text
    assert list(cover_dir.iterdir()) == []


def test_create_book_without_cover_uses_placeholder(client, cover_dir, db_session_factory):
    """没传封面：cover 存 None，前台显示"书名首字"的占位块"""
    client.post("/admin/book", data={"title": "无封面书"})

    db = db_session_factory()
    try:
        book = db.query(Book).filter(Book.title == "无封面书").one()
        assert book.cover is None
        book_id = book.id
    finally:
        db.close()

    # 详情页应该走"占位块"分支，而不是渲染一个 src 为空的 img
    detail = client.get(f"/book/{book_id}").text
    assert "cover-placeholder" in detail
    assert "<img" not in detail
    assert list(cover_dir.iterdir()) == []


def test_edit_book_replaces_cover_and_deletes_old_file(client, cover_dir, db_session_factory):
    """
    换封面：新文件落盘、旧文件被删掉。

    如果只改数据库不清文件，用户每换一次封面就多一张图躺在磁盘上，
    跑上一年就是几百张没人引用的垃圾文件。
    """
    client.post(
        "/admin/book/1/edit",
        data={"title": "测试书籍", "author": "测试作者", "intro": ""},
        files={"cover": ("first.jpg", b"first-image", "image/jpeg")},
    )
    first_cover = _book_field(db_session_factory, 1, "cover")
    first_file = cover_dir / first_cover.split("/")[-1]
    assert first_file.is_file()

    client.post(
        "/admin/book/1/edit",
        data={"title": "测试书籍", "author": "测试作者", "intro": ""},
        files={"cover": ("second.png", b"second-image", "image/png")},
    )
    second_cover = _book_field(db_session_factory, 1, "cover")

    assert second_cover != first_cover
    assert not first_file.exists(), "旧封面文件应该被清理掉"
    assert (cover_dir / second_cover.split("/")[-1]).is_file()


def test_edit_book_remove_cover(client, cover_dir, db_session_factory):
    """勾选"删除封面"：cover 置空、文件删除、前台退回占位块"""
    client.post(
        "/admin/book/1/edit",
        data={"title": "测试书籍", "author": "测试作者", "intro": ""},
        files={"cover": ("c.jpg", b"img", "image/jpeg")},
    )
    cover = _book_field(db_session_factory, 1, "cover")
    assert cover is not None

    client.post(
        "/admin/book/1/edit",
        data={"title": "测试书籍", "author": "测试作者", "intro": "", "remove_cover": "on"},
    )

    assert _book_field(db_session_factory, 1, "cover") is None
    assert list(cover_dir.iterdir()) == []
    # 前台回到了"书名首字"占位块
    assert "cover-placeholder" in client.get("/book/1").text


def test_edit_book_without_new_file_keeps_cover(client, cover_dir, db_session_factory):
    """改了文字但没碰图片：原封面必须保留（最容易写错的场景）"""
    client.post(
        "/admin/book/1/edit",
        data={"title": "测试书籍", "author": "测试作者", "intro": ""},
        files={"cover": ("keep.jpg", b"img", "image/jpeg")},
    )
    cover = _book_field(db_session_factory, 1, "cover")

    client.post(
        "/admin/book/1/edit",
        data={"title": "只改书名", "author": "测试作者", "intro": ""},
    )

    assert _book_field(db_session_factory, 1, "cover") == cover
    assert _book_field(db_session_factory, 1, "title") == "只改书名"


def test_delete_book_removes_cover_file(client, cover_dir):
    """删书时封面文件也要一起清掉，不能留孤儿文件"""
    client.post(
        "/admin/book/1/edit",
        data={"title": "测试书籍", "author": "测试作者", "intro": ""},
        files={"cover": ("gone.jpg", b"img", "image/jpeg")},
    )
    assert len(list(cover_dir.iterdir())) == 1

    client.post("/admin/book/1/delete")

    assert list(cover_dir.iterdir()) == []
