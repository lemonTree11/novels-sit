"""
test_resume.py —— 阶段 18：继续阅读卡片 + 进度百分比

被测对象（都在 main.py 里）：
    GET  /            首页顶部的"继续阅读"卡片（变量名 resume）
    GET  /shelf       书架每本书的"第 N / M 章 · X%"进度条
    recent_reading()  找"最近在读的那本书"
    progress_infos()  把 {书id: 章节id} 换算成 index / total / percent

三层测试各有用处，别只写第一层：
    1. 页面级（TestClient 请求 HTML，断言里面有哪些字）—— 验证"用户真的能看到"
    2. 排序级（连读几本书，断言取的是最近那本）—— 验证业务规则
    3. 函数级（直接调 progress_infos）—— 验证百分比这种纯计算，不用起 HTTP

测试数据：
    conftest.py 里固定插了 Book(id=1)"测试书籍"，带 Chapter(id=1,2) 两章。
    本文件需要"第二本书"来验证"多本书之间谁最近"，用 _seed_second_book 补，
    章节 id 从 101 起，避免和固定数据的 1、2 撞号。
"""

from datetime import datetime

import main
from main import PROGRESS_COOKIE
from models import Book, Chapter, ReadingProgress


# ===========================================================================
# 测试数据助手
# ===========================================================================
def _seed_second_book(db_session_factory, chapters: int = 3, title: str = "第二本书"):
    """
    往测试库里再塞一本书（默认 3 章），用来验证"多本书时的最近阅读"。

    为什么必须走 db_session_factory 自己插？
      conftest 的固定数据只有一本书，而"最近在读哪本"这个功能
      至少要两本书才测得出来。

    章节 id 用 100 + 序号，避开固定数据的 1、2。
    """
    db = db_session_factory()
    db.add(Book(id=2, title=title, author="某作者", intro="第二本书的简介"))
    for i in range(1, chapters + 1):
        db.add(
            Chapter(
                id=100 + i,
                book_id=2,
                title=f"第二本第{i}章",
                content=f"第二本第{i}章的正文",
                sort=i,
            )
        )
    db.commit()
    db.close()


def _register_and_login(client, username="resume_user", password="secret123"):
    """
    注册一个新账号。

    注册成功后后端会直接种下登录 Cookie（自动登录），
    所以不需要再单独调一次 /login。
    """
    return client.post(
        "/register",
        data={"username": username, "password": password, "password2": password},
        follow_redirects=False,
    )


def _set_updated_at(db_session_factory, book_id: int, moment: datetime):
    """
    手工改写某条阅读进度的 updated_at。

    为什么测试里要动这个字段？
      "最近在读"是按 updated_at 倒序取第一条，而它精确到秒。
      用例里连着发三个请求，很可能落在同一秒里，排序就变成"看运气"（flaky 测试）。
      与其 time.sleep(1.1) 拖慢测试，不如直接把时间改成想要的样子——
      测的是"排序逻辑对不对"，不是"数据库时钟准不准"。
    """
    db = db_session_factory()
    db.query(ReadingProgress).filter(ReadingProgress.book_id == book_id).update(
        {"updated_at": moment}
    )
    db.commit()
    db.close()


# ===========================================================================
# 一、首页卡片：什么时候出现、什么时候不出现
# ===========================================================================
def test_index_has_no_resume_card_when_never_read(client):
    """
    从没读过书的人，首页不应该出现"继续阅读"那块区域。
    空状态要干净——这是"没有数据就不渲染"，不是"渲染一个空壳"。
    """
    html = client.get("/").text

    assert "resume-card" not in html
    assert "继续阅读" not in html


def test_index_shows_resume_after_reading(client):
    """
    游客读了一章后，首页立刻出现继续阅读卡片：
    书名、章节名、跳转链接、"第 2 / 2 章 · 100%"、进度条宽度 100%。
    """
    client.get("/read/2")     # 读第一章之前先读第二章（两章书的最后一章）

    html = client.get("/").text

    assert "resume-card" in html
    assert "继续阅读" in html
    assert "测试书籍" in html
    assert "第二章" in html
    assert 'href="/read/2"' in html
    assert "第 2 / 2 章" in html
    assert "100%" in html
    # 进度条宽度是内联样式，值来自后端算好的 percent
    assert "width: 100%" in html


def test_resume_percent_for_first_chapter(client):
    """
    两章的书读到第 1 章 = 50%。
    特意验证"第 1 章不是 0%"这个取舍：一开读进度条就有东西。
    """
    client.get("/read/1")

    html = client.get("/").text

    assert "第 1 / 2 章" in html
    assert "50%" in html
    assert "width: 50%" in html


def test_resume_hidden_on_search_page(client):
    """
    搜索时不显示继续阅读卡片。
    搜索是"带着目的来的"，顶部再塞一张上次读的书属于打扰。
    """
    client.get("/read/2")

    html = client.get("/?q=测试").text

    assert "resume-card" not in html
    # 但搜索本身还是正常的
    assert "搜索「测试」" in html


# ===========================================================================
# 二、取哪本书：最近读的那本
# ===========================================================================
def test_resume_uses_most_recent_book_for_guest(client, db_session_factory):
    """
    游客连读两本书，卡片要显示"最后读的那本"。

    顺序特意设计成 A → B → A：
      读 A 第一章、读 B 第二章、再回 A 读第二章。
      如果实现只是"给字典里已有的 key 赋值"，A 的位置不会变（还排在 B 前面），
      卡片就会错误地停在 B —— 这正是 record_progress 里"先删再插"要修的问题。
    """
    _seed_second_book(db_session_factory)

    client.get("/read/1")      # A：测试书籍第一章
    client.get("/read/102")    # B：第二本书第二章
    client.get("/read/2")      # 回到 A，读第二章

    html = client.get("/").text

    # A 的两章书读到第 2 章 = 第 2 / 2 章；B 的三章书读第 2 章会是"第 2 / 3 章"，
    # 所以这条断言能唯一确定卡片指向的是 A
    assert "第 2 / 2 章" in html
    assert 'href="/read/2"' in html
    assert 'href="/read/102"' not in html


def test_resume_for_logged_in_user_uses_database(client, db_session_factory):
    """
    登录用户的进度存在 reading_progress 表里，首页照样能显示。
    顺便确认 Cookie 里没有塞进度（登录后走的是数据库这条轨）。
    """
    _register_and_login(client)
    resp = client.get("/read/2")

    # 登录用户不该再收到进度 Cookie（双轨：库里有的就不写 Cookie）
    assert PROGRESS_COOKIE not in resp.cookies

    html = client.get("/").text
    assert "resume-card" in html
    assert "第 2 / 2 章" in html

    # 库里确实有一行
    db = db_session_factory()
    row = db.query(ReadingProgress).first()
    db.close()
    assert row is not None
    assert row.book_id == 1
    assert row.chapter_id == 2


def test_resume_follows_updated_at_for_logged_in_user(client, db_session_factory):
    """
    登录用户有两本书的进度时，按 updated_at 取最近的那本。

    时间用 _set_updated_at 显式指定，避免同一秒内多次写入导致排序不确定。
    """
    _seed_second_book(db_session_factory)
    _register_and_login(client)

    client.get("/read/2")      # A：测试书籍第二章
    client.get("/read/102")    # B：第二本书第二章

    # 故意把 A 的时间改得更晚 —— 即使 B 是后读的，也应该显示 A
    _set_updated_at(db_session_factory, 1, datetime(2030, 1, 2, 0, 0, 0))
    _set_updated_at(db_session_factory, 2, datetime(2030, 1, 1, 0, 0, 0))

    html = client.get("/").text

    assert "第 2 / 2 章" in html
    assert "第二本书" not in html.split("resume-card")[1].split("</div>")[0]


# ===========================================================================
# 三、脏数据：宁可少显示，也不能报错
# ===========================================================================
def test_resume_ignores_deleted_chapter(client):
    """
    进度 Cookie 指向一个不存在的章节（999）时：
    首页正常打开，只是不显示卡片。绝不能 500。
    """
    client.cookies.set(PROGRESS_COOKIE, "1-999")

    resp = client.get("/")

    assert resp.status_code == 200
    assert "resume-card" not in resp.text


def test_resume_ignores_chapter_of_another_book(client, db_session_factory):
    """
    进度写成"书 1 → 章节 101"，但 101 其实是书 2 的章节。
    这种数据如果不管，点"接着读"会跳到另一本书里，用户会懵。
    实现里靠"章节必须属于这本书"的校验挡掉。
    """
    _seed_second_book(db_session_factory)
    client.cookies.set(PROGRESS_COOKIE, "1-101")

    html = client.get("/").text

    assert "resume-card" not in html


# ===========================================================================
# 四、书架：百分比与进度条
# ===========================================================================
def test_shelf_shows_percent_and_bar(client):
    """书架上每本书都带"第几章 / 共几章 · 百分比"和进度条"""
    client.post("/shelf/1")
    client.get("/read/1")

    html = client.get("/shelf").text

    assert "progress-bar" in html
    assert "第 1 / 2 章" in html
    assert "50%" in html
    assert "continue" in html          # btn-continue 的 class 片段


def test_shelf_shows_100_percent_at_last_chapter(client):
    """读完最后一章，进度是 100%"""
    client.post("/shelf/1")
    client.get("/read/2")

    html = client.get("/shelf").text

    assert "第 2 / 2 章" in html
    assert "100%" in html


def test_shelf_without_progress_has_no_bar(client):
    """只收藏没读过：显示"还没开始读"，不画进度条（0% 的条比没有更让人困惑）"""
    client.post("/shelf/1")

    html = client.get("/shelf").text

    assert "还没开始读" in html
    assert "progress-bar" not in html


# ===========================================================================
# 五、纯函数：progress_infos 的百分比计算
# ===========================================================================
def test_progress_infos_percent_rounding(db_session_factory):
    """
    三章的书：第 1 章 33%、第 2 章 67%、第 3 章 100%。

    这里直接用数据库会话调函数，不经过 HTTP —— 纯计算就该用最快的测法。
    round(33.33...) = 33、round(66.66...) = 67，正好覆盖"四舍五入"两个方向。
    """
    _seed_second_book(db_session_factory, chapters=3)
    db = db_session_factory()

    first = main.progress_infos(db, {2: 101})[2]
    second = main.progress_infos(db, {2: 102})[2]
    third = main.progress_infos(db, {2: 103})[2]
    db.close()

    assert (first["index"], first["total"], first["percent"]) == (1, 3, 33)
    assert (second["index"], second["total"], second["percent"]) == (2, 3, 67)
    assert (third["index"], third["total"], third["percent"]) == (3, 3, 100)


def test_progress_infos_returns_empty_for_no_input(db_session_factory):
    """
    空字典直接返回空字典（不能去查库，更不能因为 IN () 报错）。
    这种"空输入保护"在真实项目里很常见：调用方懒得判断，函数自己兜住。
    """
    db = db_session_factory()
    assert main.progress_infos(db, {}) == {}
    db.close()


def test_progress_infos_skips_dirty_chapter(db_session_factory):
    """
    章节 id 不属于该书的，直接不出现在结果里（调用方按"没进度"处理）。
    """
    db = db_session_factory()
    infos = main.progress_infos(db, {1: 999})
    db.close()

    assert infos == {}
