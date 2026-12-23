"""
test_e2e.py —— Playwright 端到端（E2E）用例

和前面所有 pytest 用例的区别：
    TestClient 测的是"服务器返回了什么 HTML"，
    Playwright 测的是"真人打开浏览器、点按钮，看到什么"。
    所以浏览器里跑的 JS、localStorage、页面跳转，只有 E2E 能验证。

运行方式：
    python -m pytest tests/test_e2e.py -v          # 只跑 E2E
    python -m pytest -m e2e -v                     # 按标记跑
    python -m pytest -m "not e2e" -v               # 跳过 E2E，只跑接口用例

准备工作（只需一次）：
    pip install playwright==1.65.2
    python -m playwright install chromium

本文件用到的三个夹具：
    live_server —— 在后台线程里真的启动一个 uvicorn，监听一个空闲端口
    browser     —— 整个模块共用一个浏览器进程（省时间）
    page        —— 每条用例一个全新的浏览器上下文（Cookie / localStorage 天然隔离）
"""

import re
import socket
import threading
import time

import pytest

# 没装 playwright 就整体跳过，不要让接口用例跟着变红
pytest.importorskip("playwright.sync_api")

import uvicorn
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
import main
from main import app
from models import Base, Book, Chapter

# 所有 E2E 用例打上 e2e 标记，方便单独执行或排除
pytestmark = pytest.mark.e2e


def _free_port() -> int:
    """向系统要一个空闲端口，避免和你正在跑的 8000 端口冲突"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def live_server(tmp_path_factory):
    """
    真的启动一个 Web 服务，供浏览器访问。

    为什么不能直接用 TestClient？
        因为 Playwright 需要一个真实的 HTTP 地址去打开页面，
        而 TestClient 只是"在进程内模拟请求"，没有真实端口。

    做法：
      1. 用一个临时的文件型 SQLite（不用内存库：服务器在另一个线程里跑，
         文件库跨线程更稳）
      2. 插入固定的测试数据
      3. 用 dependency_overrides 把 get_db 换掉（和接口用例一样的套路）
      4. 在线程里跑 uvicorn，等端口通了再交给用例
      5. 用完把服务停掉、恢复依赖
    """
    db_path = tmp_path_factory.mktemp("e2e_db") / "e2e.db"
    engine = create_engine(
        f"sqlite:///{db_path.as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    # 固定的测试数据：一本书、两章，用例里可以写死 id
    db = Session()
    db.add(Book(id=1, title="端到端测试书", author="测试作者", intro="用于 E2E 的书"))
    db.add_all(
        [
            Chapter(id=1, book_id=1, title="第一章", content="第一章正文内容", sort=1),
            Chapter(id=2, book_id=1, title="第二章", content="第二章正文内容", sort=2),
        ]
    )
    db.commit()
    db.close()

    def override_get_db():
        session = Session()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[models.get_db] = override_get_db

    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    # 等服务真正起来（最多等 10 秒），否则用例会偶发连接失败
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                break
        except OSError:
            time.sleep(0.1)
    else:
        pytest.skip("本地服务启动失败，跳过 E2E")

    yield f"http://127.0.0.1:{port}"

    # 收尾：通知 uvicorn 退出，并清掉依赖覆盖
    server.should_exit = True
    thread.join(timeout=5)
    app.dependency_overrides.clear()
    engine.dispose()


@pytest.fixture(scope="module")
def browser():
    """
    整个模块共用一个浏览器进程。
    浏览器启动一次要一两秒，每条用例都开关太浪费。

    如果浏览器内核没装（或版本不匹配），直接 skip 而不是让用例失败——
    环境问题不该被误判成代码缺陷。
    """
    with sync_playwright() as p:
        try:
            chromium = p.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Chromium 无法启动，跳过 E2E：{exc}")
        yield chromium
        chromium.close()


@pytest.fixture()
def page(browser):
    """
    每条用例一个独立的浏览器上下文。

    为什么要 new_context 而不是直接用 browser.new_page()？
      上下文是 Cookie 和 localStorage 的隔离单元。
      书架、阅读进度都存在 Cookie 里，如果共用上下文，
      上一条用例加的书会出现在下一条用例的书架里。
    """
    context = browser.new_context()
    page = context.new_page()
    # 默认超时 5 秒，比 Playwright 默认的 30 秒更快暴露问题
    page.set_default_timeout(5000)
    yield page
    context.close()


def admin_login(page, live_server):
    """
    辅助函数：在真实浏览器里走一遍完整的登录流程。

    为什么不用 page.context.add_cookies(...) 直接把凭证塞进去？
      那样既绕过了登录页，也绕过了"表单提交 + 303 跳转"这条链路，
      一旦登录页坏了（比如表单 action 写错），后台用例会照样"通过"。
      走真流程虽然慢一点，但测到的是用户真正会经历的东西。
    """
    page.goto(f"{live_server}/admin/login")
    page.get_by_label("管理口令").fill(main.ADMIN_PASSWORD)
    page.get_by_role("button", name="登录").click()
    # 登录成功后应该已经在后台首页
    expect(page).to_have_url(re.compile(r"/admin$"))


# ===========================================================================
# 一、核心用户旅程：首页 → 详情 → 阅读
# ===========================================================================
def test_home_to_reading_flow(page, live_server):
    """模拟真人：打开首页 → 点书名 → 点第一章 → 看到正文"""
    page.goto(live_server)

    # 用"角色 + 名称"定位链接，比写 CSS 选择器更接近用户视角，也不怕样式改版
    page.get_by_role("link", name="端到端测试书").click()
    expect(page).to_have_url(re.compile(r"/book/1$"))
    expect(page.locator("h2")).to_have_text("端到端测试书")

    page.get_by_role("link", name="第一章").click()
    expect(page).to_have_url(re.compile(r"/read/1$"))
    expect(page.locator(".content")).to_contain_text("第一章正文内容")


def test_next_chapter_navigation(page, live_server):
    """点"下一章"能翻到第二章，正文随之变化"""
    page.goto(f"{live_server}/read/1")

    page.get_by_role("link", name="下一章").click()

    expect(page).to_have_url(re.compile(r"/read/2$"))
    expect(page.locator(".content")).to_contain_text("第二章正文内容")


def test_first_chapter_has_no_prev_link(page, live_server):
    """
    边界：第一章页面上不应该出现"上一章"链接。
    这条只能靠 E2E 才能确认——后端不渲染，浏览器里自然就没有。
    """
    page.goto(f"{live_server}/read/1")

    expect(page.get_by_role("link", name="上一章")).to_have_count(0)


# ===========================================================================
# 二、阅读设置：字号 / 主题 / 刷新后是否记住
#    这三条是阶段 11 的成果，pytest 完全测不了，是 Playwright 的主场
# ===========================================================================
def _content_font_size(page) -> float:
    """读取正文实际渲染出来的字号（浏览器算好的最终值，单位 px）"""
    return float(
        page.eval_on_selector(".content", "el => getComputedStyle(el).fontSize")
        .replace("px", "")
    )


def test_font_size_increase(page, live_server):
    """点 A+ 之后，正文的字号要真的变大"""
    page.goto(f"{live_server}/read/1")

    before = _content_font_size(page)
    page.get_by_role("button", name="A+").click()
    after = _content_font_size(page)

    assert after > before, f"字号没变大：{before} -> {after}"


def test_theme_switch_to_dark(page, live_server):
    """点"夜间"后，html 上出现 data-reader-theme=dark，且页面背景真的变深"""
    page.goto(f"{live_server}/read/1")

    page.get_by_role("button", name="夜间").click()

    expect(page.locator("html")).to_have_attribute("data-reader-theme", "dark")

    # 坑：style.css 里写了 transition: background-color 0.2s，
    # 点完立刻读颜色会读到过渡中的灰色中间值，导致用例时好时坏（flaky）。
    # 解决：用 wait_for_function 轮询等待，直到变成最终色才继续。
    # 这类"等界面稳定再断言"是 UI 自动化和接口测试最大的差别。
    page.wait_for_function(
        "() => getComputedStyle(document.body).backgroundColor === 'rgb(27, 27, 27)'",
        timeout=3000,
    )
    bg = page.eval_on_selector("body", "el => getComputedStyle(el).backgroundColor")
    assert bg == "rgb(27, 27, 27)", f"背景色没变成夜间色，实际是 {bg}"


def test_settings_persist_after_reload(page, live_server):
    """
    刷新后字号设置还在 —— 验证 localStorage 真的生效了。
    这是整个项目里"只有 E2E 能测"的典型场景：
      接口用例看不到 localStorage，单元测试也没有浏览器环境。
    """
    page.goto(f"{live_server}/read/1")

    page.get_by_role("button", name="A+").click()
    page.get_by_role("button", name="A+").click()
    bigger = _content_font_size(page)

    page.reload()

    assert _content_font_size(page) == bigger, "刷新后字号被重置了"


# ===========================================================================
# 三、书架：加入 → 刷新仍在 → 书架能看到
# ===========================================================================
def test_add_to_shelf_and_persist(page, live_server):
    """点"加入书架"→ 按钮变状态 → 刷新后状态还在 → 书架里能看到这本书"""
    page.goto(f"{live_server}/book/1")

    page.get_by_role("button", name="+ 加入书架").click()
    expect(page.get_by_text("已在书架")).to_be_visible()

    # 刷新验证 Cookie 生效（服务端渲染，靠的是 Cookie 而不是前端状态）
    page.reload()
    expect(page.get_by_text("已在书架")).to_be_visible()

    # exact=True 是必须的：页面上还有"去我的书架"这个链接，
    # 不加 exact 会同时匹配到两个，Playwright 的严格模式会直接报错
    # （这是好事：宁可报错，也不要悄悄点了错误的元素）
    page.get_by_role("link", name="我的书架", exact=True).click()
    expect(page).to_have_url(re.compile(r"/shelf$"))
    expect(page.get_by_role("link", name="端到端测试书")).to_be_visible()


def test_reading_progress_shows_on_shelf(page, live_server):
    """
    先加书架、再读第二章，回到书架应该显示"上次读到：第二章"，
    并且"继续阅读"链接能直接跳回第二章。
    """
    page.goto(f"{live_server}/book/1")
    page.get_by_role("button", name="+ 加入书架").click()

    page.goto(f"{live_server}/read/2")

    page.goto(f"{live_server}/shelf")
    expect(page.get_by_text("上次读到")).to_be_visible()

    page.get_by_role("link", name="第二章").click()
    expect(page).to_have_url(re.compile(r"/read/2$"))


# ===========================================================================
# 四、搜索
# ===========================================================================
def test_search_flow(page, live_server):
    """在首页搜索框输入关键字，点搜索，列表只留下匹配的书"""
    page.goto(live_server)

    page.get_by_placeholder("搜书名或作者").fill("端到端")
    page.get_by_role("button", name="搜索").click()

    expect(page.get_by_text("共找到 1 本")).to_be_visible()
    expect(page.get_by_role("link", name="端到端测试书")).to_be_visible()


# ===========================================================================
# 五、后台：编辑 / 删除（涉及文件上传和 confirm 弹窗）
# ===========================================================================
def test_admin_edit_book_title(page, live_server):
    """
    后台编辑书名 → 前台首页显示新名字。

    这条用例真正验证的是"表单能提交成功"：
    admin 表单现在带 enctype="multipart/form-data"（因为有文件上传），
    一旦有人把它改回默认编码，纯文字字段也会一起提交失败，
    接口用例（TestClient）不一定能暴露这种编码问题，真浏览器可以。
    """
    admin_login(page, live_server)   # 后台现在有口令保护，先登录
    page.goto(f"{live_server}/admin/book/1/edit")

    # 输入框要预填当前值，这也是"编辑"和"新增"的关键区别
    title_input = page.get_by_label("书名（必填）")
    expect(title_input).to_have_value("端到端测试书")

    title_input.fill("我在浏览器里改的书名")
    page.get_by_role("button", name="保存修改").click()

    # 303 之后回到后台列表
    expect(page).to_have_url(re.compile(r"/admin$"))
    expect(page.get_by_text("我在浏览器里改的书名")).to_be_visible()

    page.goto(live_server)
    expect(page.get_by_role("link", name="我在浏览器里改的书名")).to_be_visible()


def test_admin_delete_book_needs_dialog_accept(page, live_server):
    """
    后台新建一本书 → 再删掉它。

    这里有两个必须知道的点：

    1. Playwright 对 alert/confirm 默认是"自动取消"（dismiss）。
       不注册 dialog 处理器的话，confirm 返回 false，onsubmit 返回 false，
       表单根本不会提交，用例会卡在"书还在"上。必须先 accept。

    2. 为什么自己建一本书再删，而不是直接删那条固定数据？
       因为 E2E 用例共用同一个服务和一个数据库，
       上一条用例把书名改掉了，这条如果按旧书名去找就会找不到。
       每条用例自己造数据、自己清理，才能互不影响 —— 这是测试隔离的基本原则。
    """
    admin_login(page, live_server)   # 后台现在有口令保护，先登录
    page.goto(f"{live_server}/admin")

    # 先造一本专门用来删的书
    page.get_by_label("书名（必填）").fill("待删除的书")
    page.get_by_role("button", name="添加书籍").click()
    expect(page.get_by_text("待删除的书")).to_be_visible()

    # 注册处理器：弹窗一出就点"确定"
    page.on("dialog", lambda dialog: dialog.accept())

    # 用行定位缩小范围，避免点到别的书
    row = page.get_by_role("row").filter(has_text="待删除的书")
    row.get_by_role("button", name="删除").click()

    # 删除后列表里不该再有这本书
    expect(page.get_by_text("待删除的书")).to_have_count(0)


# ===========================================================================
# 六、后台口令保护（真浏览器里验证）
# ===========================================================================
def test_admin_redirects_stranger_to_login(page, live_server):
    """
    陌生人直接敲 /admin，应该被送到登录页，而不是看到后台。

    接口用例只能证明"服务器返回了 303"，
    这里证明的是"浏览器真的跟着跳过去，用户真的看到登录框"。
    """
    page.goto(f"{live_server}/admin")

    expect(page).to_have_url(re.compile(r"/admin/login"))
    expect(page.get_by_role("heading", name="后台登录")).to_be_visible()
    # 后台的东西一个都不该露出来
    expect(page.get_by_text("新增书籍")).to_have_count(0)


def test_admin_wrong_password_shows_error(page, live_server):
    """口令输错：留在登录页，看到明确提示，而不是白屏或 500"""
    page.goto(f"{live_server}/admin/login")

    page.get_by_label("管理口令").fill("definitely-wrong")
    page.get_by_role("button", name="登录").click()

    expect(page.get_by_text("口令不正确")).to_be_visible()
    expect(page).to_have_url(re.compile(r"/admin/login"))

    # 输错之后密码框应该还能继续输入（没被禁用或清空到不可用）
    page.get_by_label("管理口令").fill(main.ADMIN_PASSWORD)
    page.get_by_role("button", name="登录").click()
    expect(page).to_have_url(re.compile(r"/admin$"))


def test_admin_logout_in_browser(page, live_server):
    """
    登录 → 点"退出后台" → 再进后台又被拦。

    这条是 test_logout_clears_cookie 的"真浏览器版"：
    接口用例只能断言服务端下发了 Max-Age=0 的 Set-Cookie，
    但"浏览器到底有没有按指令把 Cookie 删掉"只有真浏览器能证明。
    """
    admin_login(page, live_server)

    # 登录后页头出现"退出后台"按钮
    page.get_by_role("button", name="退出后台").click()

    # 退出后回到前台首页
    expect(page).to_have_url(re.compile(r":\d+/$"))

    # 再想进后台，又被送回登录页 —— 说明 Cookie 真的被浏览器删了
    page.goto(f"{live_server}/admin")
    expect(page).to_have_url(re.compile(r"/admin/login"))
