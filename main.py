"""
main.py —— mini读书站的程序入口

职责：
1. 创建 FastAPI 应用对象（app）
2. 配置模板引擎（Jinja2）和静态文件目录（css、图片等）
3. 定义各个页面路由（首页 / 书籍详情 / 章节阅读）
4. 作为脚本直接运行时，启动 uvicorn 服务器

启动方式：
    python main.py
然后浏览器访问 http://127.0.0.1:8000/
"""

import hashlib
import hmac
import math
import os
import uuid
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Request, Depends, Form, Query, File, UploadFile, HTTPException
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

# 从 models.py 导入：get_db 是数据库会话依赖，Book / Chapter 是两张表的模型类
from models import get_db, Book, Chapter

# ---------------------------------------------------------------------------
# 基础路径
# ---------------------------------------------------------------------------
# __file__ 是当前这个 main.py 文件的路径
# .resolve() 转成绝对路径（把相对路径、符号链接都解开）
# .parent 取所在目录，也就是项目根目录 D:\PythonProject\novels-site
#
# 为什么要这么做？
# 如果直接写 Jinja2Templates(directory="templates")，这个相对路径是相对
# 「启动命令时所在的工作目录」解析的，不是相对 main.py 的位置。
# 一旦你在别的文件夹下执行 python D:\...\novels-site\main.py，就会找不到模板。
# 用绝对路径可以彻底避免这个问题。
BASE_DIR = Path(__file__).resolve().parent

# 首页每页显示多少本书。抽成常量，方便以后调整（也方便测试里对齐预期）
PAGE_SIZE = 5


# ---------------------------------------------------------------------------
# 书架 / 阅读记录：Cookie 名与序列化工具
# ---------------------------------------------------------------------------
# Cookie 的值只能是字符串，所以要把"一堆 id"编码成字符串再存、取出时再解析。
# 分隔符选点号和短横线，因为 Cookie 规范里分号和逗号都不适合出现在值里。
SHELF_COOKIE = "mini_shelf"        # 书架：    "1.3.5"
PROGRESS_COOKIE = "mini_progress"  # 阅读进度："1-2.3-5"（书id-章节id）
COOKIE_MAX_AGE = 60 * 60 * 24 * 180  # 有效期 180 天（秒）


def parse_shelf(raw: str) -> list[int]:
    """
    把 Cookie 字符串解析成书 id 列表。
    只用 isdigit 判断，遇到脏数据（"abc"、"" 、"1..2"）直接跳过，
    宁可少显示一本书，也不能因为一条烂 Cookie 让整页 500。
    """
    result = []
    for item in (raw or "").split("."):
        if item.isdigit():
            book_id = int(item)
            if book_id not in result:   # 顺手去重，防手工改坏的 Cookie
                result.append(book_id)
    return result


def dump_shelf(ids: list[int]) -> str:
    """把书 id 列表编码成 Cookie 字符串，例如 [1, 3, 5] -> "1.3.5" """
    return ".".join(str(i) for i in ids)


def parse_progress(raw: str) -> dict[int, int]:
    """
    把阅读进度 Cookie 解析成 {书id: 章节id} 字典。
    格式 "1-2.3-5"，同样对脏数据做容错。
    """
    result = {}
    for item in (raw or "").split("."):
        if "-" not in item:
            continue
        book_part, chapter_part = item.split("-", 1)
        if book_part.isdigit() and chapter_part.isdigit():
            result[int(book_part)] = int(chapter_part)
    return result


def dump_progress(mapping: dict[int, int]) -> str:
    """把 {书id: 章节id} 编码成 Cookie 字符串，例如 {1: 2} -> "1-2" """
    return ".".join(f"{book_id}-{chapter_id}" for book_id, chapter_id in mapping.items())


def _is_https(request: Request) -> bool:
    """
    判断"用户这次访问是不是走的 HTTPS"。

    为什么要单独判断，而不是写死 False：
      Cookie 的 secure 标记如果永远开，本地 http 调试时浏览器根本不收这个 Cookie，
      功能全废；如果永远关，上线 HTTPS 后凭证仍然可能被明文链路泄露。

    两种判断方式，缺一不可：
      1. request.url.scheme —— 直连 HTTPS 时是 "https"；
         走 Nginx 反代时要靠 uvicorn 的 --proxy-headers 把 X-Forwarded-Proto 转进来
      2. 直接读 X-Forwarded-Proto 头 —— 兜底，避免忘了加 --proxy-headers 就失效
         （多个代理串联时该头可能是 "https, http"，只取第一段）
    """
    if request.url.scheme == "https":
        return True
    forwarded = request.headers.get("x-forwarded-proto", "")
    return forwarded.split(",")[0].strip().lower() == "https"


def _set_cookie(response, key: str, value: str, secure: bool = False) -> None:
    """
    统一的 Cookie 写入封装，避免每个路由都重复写一堆参数。

    参数含义：
      max_age  —— 有效期（秒）。不设的话关掉浏览器就没了
      httponly —— 禁止网页里的 JS 读取这个 Cookie（降低 XSS 偷数据的风险）
      samesite —— 只在本站请求时发送，缓解跨站请求伪造（CSRF）
      secure   —— 只在 HTTPS 链路上发送。走 HTTPS 时务必开启，
                  否则 Cookie 可能随明文请求泄露（中间人可直接拿走凭证）
    """
    response.set_cookie(
        key=key,
        value=value,
        max_age=COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=secure,
    )


# ---------------------------------------------------------------------------
# 封面图上传：保存 / 删除
# ---------------------------------------------------------------------------
# 设计要点（都是踩过坑才总结出来的）：
#   1. 只认白名单里的扩展名 —— 否则用户能上传 .html / .svg，
#      这些文件在浏览器里可能执行脚本，等于给自己开了个后门
#   2. 限制大小 —— 不然一个 50MB 的图就能把服务器磁盘撑爆
#   3. 用 uuid 重命名 —— 用户传上来的文件名可能是 "a b.jpg"、中文、
#      甚至 "../../main.py"，直接用会覆盖项目文件（这叫路径穿越）
#   4. 数据库只存相对路径 /static/covers/xxx.jpg，不存图片本身
COVER_DIR = BASE_DIR / "static" / "covers"
COVER_DIR.mkdir(parents=True, exist_ok=True)   # 首次运行自动建目录，省得手动创建

ALLOWED_COVER_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
MAX_COVER_SIZE = 2 * 1024 * 1024              # 2MB
COVER_URL_PREFIX = "/static/covers/"


def save_cover(upload: UploadFile | None) -> str | None:
    """
    把上传的封面图存进 static/covers/，返回可以给网页用的路径。

    返回 None 表示"这次没有选文件"，调用方应该保持原来的封面不变。
    文件不合法时抛 HTTPException(400)，请求直接被拒，不会写任何东西。
    """
    # 用户没选文件时，浏览器也会提交一个 filename 为空的字段，要判掉
    if upload is None or not upload.filename:
        return None

    ext = Path(upload.filename).suffix.lower()
    if ext not in ALLOWED_COVER_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"封面只支持 {'、'.join(sorted(ALLOWED_COVER_EXTS))} 格式",
        )

    # 同步读文件内容。这里没用 await，因为路由函数是普通 def（不是 async def），
    # FastAPI 会把整个函数丢到线程池里执行，阻塞读不会卡住事件循环。
    content = upload.file.read()

    # 空文件（0 字节）当作没传，避免存一个打不开的破图
    if not content:
        return None

    if len(content) > MAX_COVER_SIZE:
        raise HTTPException(status_code=400, detail="封面不能超过 2MB")

    filename = f"{uuid.uuid4().hex}{ext}"   # 例：3f2a9c...e1.jpg，天然不重名
    (COVER_DIR / filename).write_bytes(content)
    return f"{COVER_URL_PREFIX}{filename}"


def delete_cover_file(cover: str | None) -> None:
    """
    删除 static/covers/ 下的封面文件。

    安全考虑：先确认路径确实以 /static/covers/ 开头，再确认解析后的真实路径
    仍然在这个目录里面。否则数据库里被人写个 "../../main.py"，
    我们就会把源码给删了。
    """
    if not cover or not cover.startswith(COVER_URL_PREFIX):
        return

    target = (COVER_DIR / cover[len(COVER_URL_PREFIX):]).resolve()
    if target.parent != COVER_DIR.resolve():
        return

    try:
        if target.is_file():
            target.unlink()
    except OSError:
        # 文件删不掉（被占用、没权限）不该影响主流程：数据库记录删了就行，
        # 最多留个没人引用的孤儿文件，比让用户看到 500 好得多。
        pass


# ---------------------------------------------------------------------------
# 后台口令保护
# ---------------------------------------------------------------------------
# 目标：没登录的人不能进 /admin，也就不能删你的书。
#
# 为什么不用"用户表 + 密码哈希"那一套？
#   这个项目只有一个管理员，建表、注册、找回密码都是纯粹的浪费。
#   真实系统里"单管理员"也常用这种方案（比如很多自带的后台面板）。
#
# 密码从哪来？
#   生产环境用环境变量 ADMIN_PASSWORD 注入，代码里只留一个本地开发用的默认值。
#   ⚠️ 那个默认密码必须当成"公开的"：它写在代码里，谁看仓库都知道。
#   部署到公网前一定要改，学习文档里有说明。

ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "mini-admin-123")
ADMIN_COOKIE = "mini_admin"          # 登录凭证 Cookie 的名字
ADMIN_COOKIE_MAX_AGE = 60 * 60 * 8   # 8 小时，比书架短：后台权限更敏感


def admin_token() -> str:
    """
    算出"登录凭证"的值。

    它不是密码本身，而是密码的 HMAC 摘要：
      - 浏览器里的 Cookie 拿不到明文密码，日志泄漏也不算漏密码
      - 光看 Cookie 的值推不出密码（SHA-256 单向）
      - 改密码后旧 Cookie 自动失效（因为摘要变了），不用手动踢人

    为什么用固定的盐 "mini-admin-session"？
      同一份密码永远算出同一个值，服务重启后用户不用重新登录。
    """
    return hmac.new(
        ADMIN_PASSWORD.encode("utf-8"),
        b"mini-admin-session",
        hashlib.sha256,
    ).hexdigest()


def is_admin(request: Request) -> bool:
    """
    判断当前请求是不是已登录的管理员。

    注意用 hmac.compare_digest 而不是 ==：
      普通的 == 比较到第一个不同的字符就返回，攻击者能靠响应时间差
      一个字符一个字符地猜出正确值（时序攻击 timing attack）。
      compare_digest 无论对错都花一样的时间。
    """
    supplied = request.cookies.get(ADMIN_COOKIE, "")
    return hmac.compare_digest(supplied, admin_token())


def _safe_next(target: str) -> str:
    """
    校验登录后要跳转的地址，防止"开放重定向"。

    如果直接把用户传来的 next 拼到跳转里，攻击者可以构造
      /admin/login?next=https://钓鱼站.com
    骗管理员登录后被送去一个假页面。所以只认本站 /admin 开头的路径。
    """
    if target and target.startswith("/admin") and not target.startswith("//"):
        return target
    return "/admin"


# ---------------------------------------------------------------------------
# 创建应用 & 配置模板、静态文件
# ---------------------------------------------------------------------------

# FastAPI 应用对象，title 会显示在 /docs 文档页面的标题上
app = FastAPI(title="mini读书")

# 模板引擎：告诉 Jinja2 去哪个目录找 .html 模板文件
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

# 挂载静态文件目录：
# 第一个参数 "/static" 是浏览器访问时用的 URL 前缀
# 第二个参数是本地真实目录
# name="static" 是给这个挂载点起的内部名字，模板里可以用 url_for 引用它
# 效果：访问 /static/style.css → 实际返回 static/style.css 文件内容
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


# ---------------------------------------------------------------------------
# 后台守卫：一个中间件管住所有 /admin 路由
# ---------------------------------------------------------------------------
# 为什么用中间件，而不是给每个路由加 Depends(is_admin)？
#
#   依赖注入是"每个路由自己声明我要校验"，好处是精确，坏处是**会漏**：
#   将来你新加一个 /admin/book/{id}/export 忘了写 Depends，
#   那条路由就是裸奔的，而且没有任何提示。
#
#   中间件是"默认拒绝"：只要路径以 /admin 开头就拦，新加的后台路由自动受保护。
#   安全设计上这叫 fail-safe default（默认安全），比"记得每个都加"可靠得多。
#
# 放行名单只有登录页本身 —— 否则登录页自己也会被拦住，形成死循环。
@app.middleware("http")
async def admin_guard(request: Request, call_next):
    path = request.url.path

    if path.startswith("/admin") and path != "/admin/login":
        if not is_admin(request):
            # 记住用户原本想去哪，登录后送他回去（体验细节，但很影响使用感受）。
            # quote(..., safe="") 把斜杠也编码成 %2F：
            # 一是让 next 参数整体成为一个值，不会和后面的 & 混淆；
            # 二是路径里万一出现 # 或 & 也不会破坏 URL 结构。
            return RedirectResponse(
                url=f"/admin/login?next={quote(path, safe='')}",
                status_code=303,
            )

    return await call_next(request)


# ---------------------------------------------------------------------------
# 后台登录 / 登出
# ---------------------------------------------------------------------------
@app.get("/admin/login")
def admin_login_form(request: Request):
    """显示登录表单。已经登录过的话直接送回后台，省一次输入"""
    if is_admin(request):
        return RedirectResponse(url="/admin", status_code=303)

    nxt = _safe_next(request.query_params.get("next", "/admin"))
    return templates.TemplateResponse(
        request, "admin_login.html", {"next": nxt, "error": None}
    )


@app.post("/admin/login")
def admin_login(
    request: Request,
    password: str = Form(..., min_length=1, max_length=200),
    next: str = Form("/admin"),
):
    """校验口令：对了发凭证，错了留在原页并给出提示"""
    nxt = _safe_next(next)

    if not hmac.compare_digest(password, ADMIN_PASSWORD):
        # 401 而不是 403：含义是"你还没证明自己是谁"，正好对应登录失败
        # 状态码给 401，但页面还是正常渲染登录表单，用户能直接重试
        return templates.TemplateResponse(
            request,
            "admin_login.html",
            {"next": nxt, "error": "口令不正确，请重新输入"},
            status_code=401,
        )

    response = RedirectResponse(url=nxt, status_code=303)
    # 凭证 Cookie 和书架 Cookie 一样设 httponly，禁止 JS 读取（防 XSS 偷凭证）。
    # samesite="lax" 顺带缓解 CSRF：别的网站发起的跨站 POST 不会带上这个 Cookie。
    # secure：走 HTTPS 时加上，凭证只会在加密链路上传输。
    response.set_cookie(
        key=ADMIN_COOKIE,
        value=admin_token(),
        max_age=ADMIN_COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=_is_https(request),
    )
    return response


@app.post("/admin/logout")
def admin_logout():
    """退出：把凭证 Cookie 删掉，回到前台首页"""
    response = RedirectResponse(url="/", status_code=303)
    # delete_cookie 的本质是"写一个过期时间为过去时间的同名 Cookie"，
    # 浏览器收到就把它清了。路径必须和当初设置时一致，否则删不掉。
    response.delete_cookie(ADMIN_COOKIE, path="/")
    return response


# ---------------------------------------------------------------------------
# 路由 1：首页 —— 书籍列表（支持搜索 + 分页）
# ---------------------------------------------------------------------------
# @app.get("/") 是装饰器，含义：当浏览器用 GET 方法访问 "/" 这个路径时，
# 就调用下面的 index 函数来处理。
#
# 函数参数说明：
#   request: Request   —— FastAPI 自动传入当前请求对象，模板渲染时必须要用到
#   q: str             —— 搜索关键字，来自 URL 查询参数，例如 /?q=java
#   page: int          —— 页码，例如 /?page=2
#   db: Session = Depends(get_db)
#       Depends 是"依赖注入"：不用自己创建数据库连接，
#       框架会自动调用 get_db() 拿到一个数据库会话传进来，
#       并且在请求处理结束后自动执行 get_db() 里的 finally 部分关闭会话。
#
# 关于 Query(...)：
#   它是"查询参数"的声明方式，可以顺带做校验：
#     Query("", max_length=50)  给默认值空字符串，并限制最长 50 字
#     Query(1, ge=1)            默认第 1 页，且必须 >= 1（页面写 page=0 会返回 422）
@app.get("/")
def index(
    request: Request,
    q: str = Query("", max_length=50),
    page: int = Query(1, ge=1),
    db: Session = Depends(get_db),
):
    # 去掉首尾空格，避免用户只输入空格也触发搜索
    keyword = q.strip()

    # 先构造一个"基础查询"，后面按需往上加条件
    query = db.query(Book)

    if keyword:
        # 模糊匹配：书名或作者里包含关键字都算命中
        #   ilike 是"忽略大小写的 like"，对英文关键字更友好（java 能搜到 Java）
        #   % 是通配符，%java% 表示"任意位置包含 java"
        #   or_ 表示"两个条件满足任意一个即可"
        like = f"%{keyword}%"
        query = query.filter(or_(Book.title.ilike(like), Book.author.ilike(like)))

    # 总条数（用于算总页数）。注意要在分页之前统计，否则只是当前页的条数
    total = query.count()

    # 总页数：向上取整。例如 12 条、每页 5 条 → 3 页
    # max(1, ...) 是为了"一条数据都没有"时也显示 1 页，避免出现"第 1/0 页"
    total_pages = max(1, math.ceil(total / PAGE_SIZE))

    # 页码容错：用户可能手动改 URL 成 ?page=999
    # 超过总页数就按最后一页显示，而不是给一片空白
    current = min(page, total_pages)

    # 真正的分页查询：
    #   offset：跳过前面多少条 —— (当前页 - 1) * 每页条数
    #   limit ：本次最多取多少条
    # 等价 SQL：SELECT * FROM books ORDER BY id LIMIT 5 OFFSET 5;
    books = (
        query.order_by(Book.id)
        .offset((current - 1) * PAGE_SIZE)
        .limit(PAGE_SIZE)
        .all()
    )

    # 渲染模板并返回 HTML 页面
    # ⚠️ 重要：新版 starlette（1.x）的写法是把 request 放在第一个参数，
    #    老教程里的 TemplateResponse("index.html", {"request": request, ...})
    #    在新版会直接报错 TypeError: unhashable type: 'dict'
    #
    # 第三个参数是"上下文"，也就是模板里能直接使用的变量名：
    #   index.html 里写 {% for b in books %}，这里的 books 就是它
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "books": books,
            "keyword": keyword,        # 回填搜索框，让用户看到自己搜了什么
            "current": current,        # 当前页码
            "total_pages": total_pages,
            "total": total,            # 命中总条数
        },
    )


# ---------------------------------------------------------------------------
# 路由 2：书籍详情页 —— 显示简介 + 章节目录
# ---------------------------------------------------------------------------
# {book_id} 是路径参数（Path Parameter），用户访问 /book/1 时，
# FastAPI 会把 "1" 自动转换成 int 传给 book_id。
# 因为类型注解写的是 int，如果用户访问 /book/abc 会自动返回 422 参数校验错误。
@app.get("/book/{book_id}")
def book_detail(request: Request, book_id: int, db: Session = Depends(get_db)):
    # 按主键查询一本书，等价 SQL：SELECT * FROM books WHERE id = ?;
    # 注意这里是 db.get()，不是 db.query(Book).get()：
    # 后者是 SQLAlchemy 1.x 的老 API，2.x 起标记为 legacy 会持续告警。
    book = db.get(Book, book_id)

    # 防御性判断：书不存在时直接返回友好的 404 页面，
    # 否则后面的模板里访问 book.title 会抛出 NoneType 异常，变成 500。
    if book is None:
        return templates.TemplateResponse(
            request, "404.html", {"msg": "这本书不存在"}, status_code=404
        )

    # 查询这本书的所有章节，并按 sort 字段升序排列
    # 等价 SQL：SELECT * FROM chapters WHERE book_id = ? ORDER BY sort ASC;
    # 用 sort 排序而不是用 id，是为了将来章节可以插入、调整顺序。
    chapters = (
        db.query(Chapter)
        .filter(Chapter.book_id == book_id)   # 过滤条件：只看这本书的章节
        .order_by(Chapter.sort)               # 排序：按章节序号
        .all()                                # 取全部结果，返回列表
    )

    # 判断这本书是否已在书架里，用来决定详情页显示"加入书架"还是"已在书架"
    shelf_ids = parse_shelf(request.cookies.get(SHELF_COOKIE, ""))

    return templates.TemplateResponse(
        request,
        "book_detail.html",
        {
            "book": book,
            "chapters": chapters,
            "in_shelf": book_id in shelf_ids,
        },
    )


# ---------------------------------------------------------------------------
# 路由 3：阅读页 —— 显示章节正文 + 上一章/下一章导航
# ---------------------------------------------------------------------------
@app.get("/read/{chapter_id}")
def read_chapter(request: Request, chapter_id: int, db: Session = Depends(get_db)):
    # 按主键查章节，查不到返回 404
    chapter = db.get(Chapter, chapter_id)
    if chapter is None:
        return templates.TemplateResponse(
            request, "404.html", {"msg": "这个章节不存在"}, status_code=404
        )

    # 通过 relationship 直接拿到所属的书（SQLAlchemy 自动帮你做了关联查询）
    book = chapter.book

    # 查出这本书的全部章节，按 sort 排序，
    # 目的：为了让"当前章节"知道自己的前后邻居是谁
    chapter_list = (
        db.query(Chapter)
        .filter(Chapter.book_id == book.id)
        .order_by(Chapter.sort)
        .all()
    )

    # 计算当前章节在列表中的位置（下标从 0 开始）
    idx = chapter_list.index(chapter)

    # 上一章：只有当 idx > 0 才存在，否则就是第一章，没有上一章
    prev_id = chapter_list[idx - 1].id if idx > 0 else None

    # 下一章：只有当 idx 不是最后一个位置时才存在
    next_id = chapter_list[idx + 1].id if idx < len(chapter_list) - 1 else None

    # 把计算好的 prev_id / next_id 一起传给模板，
    # read.html 里用 {% if prev_id %} 决定要不要显示"上一章"链接
    response = templates.TemplateResponse(
        request,
        "read.html",
        {
            "book": book,
            "chapter": chapter,
            "prev_id": prev_id,
            "next_id": next_id,
        },
    )

    # 顺手记下"这本书读到第几章"，存进 Cookie（阅读记录）。
    # 只写 Cookie 不用查库，所以放在返回前最后一步，逻辑最清楚。
    progress = parse_progress(request.cookies.get(PROGRESS_COOKIE, ""))
    progress[book.id] = chapter.id
    _set_cookie(response, PROGRESS_COOKIE, dump_progress(progress), secure=_is_https(request))
    return response


# ---------------------------------------------------------------------------
# 书架与阅读记录（无账号版本：存 Cookie）
# ---------------------------------------------------------------------------
# 为什么用 Cookie 而不是数据库？
#   书架是"这台设备上这个人的偏好"，不需要登录就能用，也不需要建表。
#   缺点也明显：换浏览器、清 Cookie 就没了——这正好是下一步升级成"用户账号"的动机。
#
# Cookie 里存什么（都是极简字符串，避免超长和特殊字符）：
#   书架   mini_shelf     = "1.3.5"      点号分隔的书 id
#   进度   mini_progress  = "1-2.3-5"    每项是 书id-章节id，点号分隔
# 注意：Cookie 的值不能包含分号，按规范逗号也不该用，所以这里用点号和短横线做分隔符。


@app.post("/shelf/{book_id}")
def add_to_shelf(book_id: int, request: Request, db: Session = Depends(get_db)):
    """把一本书加入书架"""
    book = db.get(Book, book_id)
    if book is None:
        return templates.TemplateResponse(
            request, "404.html", {"msg": "这本书不存在"}, status_code=404
        )

    ids = parse_shelf(request.cookies.get(SHELF_COOKIE, ""))

    # 去重：同一本书点两次"加入书架"不该出现两行
    if book_id not in ids:
        ids.append(book_id)

    # 操作完回到详情页，用户能看到按钮变成"已在书架"
    response = RedirectResponse(url=f"/book/{book_id}", status_code=303)
    _set_cookie(response, SHELF_COOKIE, dump_shelf(ids), secure=_is_https(request))
    return response


@app.post("/shelf/{book_id}/remove")
def remove_from_shelf(book_id: int, request: Request):
    """把一本书移出书架"""
    ids = parse_shelf(request.cookies.get(SHELF_COOKIE, ""))
    ids = [i for i in ids if i != book_id]

    response = RedirectResponse(url="/shelf", status_code=303)
    _set_cookie(response, SHELF_COOKIE, dump_shelf(ids), secure=_is_https(request))
    return response


@app.get("/shelf")
def shelf(request: Request, db: Session = Depends(get_db)):
    """我的书架：列出收藏的书 + 上次读到哪一章"""
    ids = parse_shelf(request.cookies.get(SHELF_COOKIE, ""))
    progress = parse_progress(request.cookies.get(PROGRESS_COOKIE, ""))

    entries = []
    if ids:
        # 一次查出所有收藏的书，避免循环里查库（N+1 查询问题）
        books = db.query(Book).filter(Book.id.in_(ids)).all()
        by_id = {b.id: b for b in books}

        for book_id in ids:
            book = by_id.get(book_id)
            if book is None:
                continue  # 书已被删除，Cookie 里的旧 id 直接跳过，不报错

            # 找这本书上次读到的章节，并校验它确实属于这本书
            # （避免书被换成别的章节 id 后跳错地方）
            chapter = None
            chapter_id = progress.get(book_id)
            if chapter_id:
                candidate = db.get(Chapter, chapter_id)
                if candidate is not None and candidate.book_id == book_id:
                    chapter = candidate

            entries.append({"book": book, "chapter": chapter})

    return templates.TemplateResponse(
        request, "shelf.html", {"entries": entries, "count": len(entries)}
    )


# ---------------------------------------------------------------------------
# 后台管理：新增书籍 / 新增章节
# ---------------------------------------------------------------------------
# 这一组路由演示了三件新东西：
#   1. 接收表单提交（Form 参数）
#   2. 提交成功后重定向（RedirectResponse + 303）
#   3. 同一个路径下 GET 显示表单、POST 处理提交


@app.get("/admin")
def admin_home(request: Request, db: Session = Depends(get_db)):
    """后台首页：列出所有书籍，并提供"新增书籍"的表单"""
    # 按 id 升序，让最新添加的书排在列表末尾，方便确认刚加的书
    books = db.query(Book).order_by(Book.id).all()
    return templates.TemplateResponse(request, "admin.html", {"books": books})


@app.post("/admin/book")
def create_book(
    # Form(...) 表示这个参数从表单数据里取，而不是从 URL 或 JSON 里取
    #   ...           表示必填
    #   min_length=1  空字符串会被 FastAPI 拦下来，直接返回 422
    #   max_length=100 防止超长文本把页面撑坏
    title: str = Form(..., min_length=1, max_length=100),
    author: str = Form("", max_length=100),      # 有默认值表示选填
    intro: str = Form("", max_length=1000),
    # File(None) 表示"文件字段，可以不传"。
    # 注意：只要路由里出现 File/UploadFile，就必须装 python-multipart，
    # 否则启动就报错（表单和文件上传都是 multipart/form-data 格式）。
    cover: UploadFile | None = File(None),
    db: Session = Depends(get_db),
):
    """处理"新增书籍"表单提交"""
    # 先把封面存好，再建记录：这样万一图片不合法，
    # 异常会在写库之前抛出，不会留下一条"没有书的空记录"
    cover_url = save_cover(cover)

    # .strip() 去掉首尾空格，避免用户手滑输入一堆空格
    book = Book(
        title=title.strip(),
        author=author.strip(),
        intro=intro.strip(),
        cover=cover_url,
    )
    db.add(book)
    db.commit()

    # 提交成功后重定向回后台首页（浏览器会再发一次 GET /admin）。
    # 为什么要重定向而不是直接渲染页面？
    #   否则用户按 F5 刷新会重复提交一次表单，产生重复数据（经典的"重复提交"问题）
    # 为什么是 303？
    #   303 See Other 明确告诉浏览器"用 GET 去访问新地址"，
    #   用 302 的话某些情况下浏览器可能仍用 POST 访问新地址
    return RedirectResponse(url="/admin", status_code=303)


@app.get("/admin/book/{book_id}/edit")
def admin_book_edit_form(request: Request, book_id: int, db: Session = Depends(get_db)):
    """显示"编辑书籍"的表单，输入框里预填当前的书籍信息"""
    book = db.get(Book, book_id)
    if book is None:
        return templates.TemplateResponse(
            request, "404.html", {"msg": "这本书不存在"}, status_code=404
        )
    return templates.TemplateResponse(request, "admin_book_edit.html", {"book": book})


@app.post("/admin/book/{book_id}/edit")
def update_book(
    book_id: int,
    request: Request,
    title: str = Form(..., min_length=1, max_length=100),
    author: str = Form("", max_length=100),
    intro: str = Form("", max_length=1000),
    cover: UploadFile | None = File(None),
    # 复选框：勾上了浏览器会提交 "on"，没勾则这个字段根本不出现，
    # 所以给个默认值 "" 才不会报"缺少必填参数"
    remove_cover: str = Form(""),
    db: Session = Depends(get_db),
):
    """处理"编辑书籍"表单提交"""
    book = db.get(Book, book_id)
    if book is None:
        return templates.TemplateResponse(
            request, "404.html", {"msg": "这本书不存在"}, status_code=404
        )

    book.title = title.strip()
    book.author = author.strip()
    book.intro = intro.strip()

    # 封面的三种情况，优先级从高到低：
    #   1. 传了新图       → 换掉，并删掉旧文件（不然磁盘会越堆越多）
    #   2. 勾了"删除封面" → 清空
    #   3. 什么都没动     → 保持原样
    new_cover = save_cover(cover)
    if new_cover:
        delete_cover_file(book.cover)
        book.cover = new_cover
    elif remove_cover:
        delete_cover_file(book.cover)
        book.cover = None

    db.commit()
    return RedirectResponse(url="/admin", status_code=303)


@app.post("/admin/book/{book_id}/delete")
def delete_book(book_id: int, request: Request, db: Session = Depends(get_db)):
    """删除一本书：连带它的所有章节和封面文件一起清掉"""
    book = db.get(Book, book_id)
    if book is None:
        return templates.TemplateResponse(
            request, "404.html", {"msg": "这本书不存在"}, status_code=404
        )

    # 顺序很重要：先删章节，再删书。
    # 反过来的话会留下一堆 book_id 指向已删除书籍的"孤儿章节"。
    # （SQLite 默认不强制外键约束，所以这事数据库不会替我们拦，必须自己写对）
    db.query(Chapter).filter(Chapter.book_id == book_id).delete()

    cover = book.cover
    db.delete(book)
    db.commit()

    # 数据库删完再删文件：万一文件删除失败，也不影响数据一致性
    delete_cover_file(cover)

    return RedirectResponse(url="/admin", status_code=303)


@app.get("/admin/chapter/{chapter_id}/edit")
def admin_chapter_edit_form(
    request: Request, chapter_id: int, db: Session = Depends(get_db)
):
    """显示"编辑章节"的表单"""
    chapter = db.get(Chapter, chapter_id)
    if chapter is None:
        return templates.TemplateResponse(
            request, "404.html", {"msg": "这个章节不存在"}, status_code=404
        )
    return templates.TemplateResponse(
        request,
        "admin_chapter_edit.html",
        {"chapter": chapter, "book": chapter.book},
    )


@app.post("/admin/chapter/{chapter_id}/edit")
def update_chapter(
    chapter_id: int,
    request: Request,
    title: str = Form(..., min_length=1, max_length=100),
    content: str = Form(..., min_length=1),
    db: Session = Depends(get_db),
):
    """处理"编辑章节"表单提交（只改标题和正文，不改章节序号）"""
    chapter = db.get(Chapter, chapter_id)
    if chapter is None:
        return templates.TemplateResponse(
            request, "404.html", {"msg": "这个章节不存在"}, status_code=404
        )

    chapter.title = title.strip()
    chapter.content = content
    db.commit()

    # 回到这本书的目录，用户能立刻看到标题变了
    return RedirectResponse(url=f"/book/{chapter.book_id}", status_code=303)


@app.post("/admin/chapter/{chapter_id}/delete")
def delete_chapter(chapter_id: int, request: Request, db: Session = Depends(get_db)):
    """删除一个章节（只删这一章，不影响别的章节和书）"""
    chapter = db.get(Chapter, chapter_id)
    if chapter is None:
        return templates.TemplateResponse(
            request, "404.html", {"msg": "这个章节不存在"}, status_code=404
        )

    book_id = chapter.book_id   # 先记下来，删完对象就取不到了
    db.delete(chapter)
    db.commit()

    return RedirectResponse(url=f"/book/{book_id}", status_code=303)


@app.get("/admin/book/{book_id}/chapters")
def admin_chapter_list(request: Request, book_id: int, db: Session = Depends(get_db)):
    """
    章节管理页：列出某本书的所有章节，每行可以"编辑"或"删除"。

    为什么单独做一个页面，而不是把按钮直接放到前台详情页？
      前台详情页是给读者看的，不该出现"删除章节"这种入口。
      后台和前台视图分开，是这类项目最基本的一条线。
    """
    book = db.get(Book, book_id)
    if book is None:
        return templates.TemplateResponse(
            request, "404.html", {"msg": "这本书不存在"}, status_code=404
        )

    chapters = (
        db.query(Chapter)
        .filter(Chapter.book_id == book_id)
        .order_by(Chapter.sort)
        .all()
    )
    return templates.TemplateResponse(
        request, "admin_chapters.html", {"book": book, "chapters": chapters}
    )


@app.get("/admin/book/{book_id}/chapter")
def admin_chapter_form(request: Request, book_id: int, db: Session = Depends(get_db)):
    """显示"给某本书新增章节"的表单"""
    book = db.get(Book, book_id)
    if book is None:
        return templates.TemplateResponse(
            request, "404.html", {"msg": "这本书不存在"}, status_code=404
        )
    return templates.TemplateResponse(request, "admin_chapter.html", {"book": book})


@app.post("/admin/book/{book_id}/chapter")
def create_chapter(
    book_id: int,
    title: str = Form(..., min_length=1, max_length=100),
    content: str = Form(..., min_length=1),
    db: Session = Depends(get_db),
):
    """处理"新增章节"表单提交"""
    # 先确认书存在，否则会插入一条"孤儿章节"（指向不存在的书）
    book = db.get(Book, book_id)
    if book is None:
        # HTTPException 已经在文件顶部导入，直接抛给 FastAPI，它会返回标准 404 响应
        raise HTTPException(status_code=404, detail="书籍不存在")

    # 新章节排在最后：先查这本书当前最大的 sort，再 +1
    # func.max(...) 相当于 SQL 的 MAX(sort)
    # .scalar() 取出单个值；如果这本书还没有章节，结果是 None，所以用 or 0 兜底
    max_sort = (
        db.query(func.max(Chapter.sort)).filter(Chapter.book_id == book_id).scalar()
        or 0
    )

    chapter = Chapter(
        book_id=book_id,
        title=title.strip(),
        content=content,
        sort=max_sort + 1,   # 自动排到目录末尾，不需要用户手动填序号
    )
    db.add(chapter)
    db.commit()

    # 跳到这本书的详情页，用户能立刻看到新章节出现在目录里
    return RedirectResponse(url=f"/book/{book_id}", status_code=303)


# ---------------------------------------------------------------------------
# 程序入口
# ---------------------------------------------------------------------------
# 只有"直接运行这个文件"（python main.py）时，下面的代码才会执行；
# 如果被其他文件 import，则不会执行。这是 Python 的标准写法。
if __name__ == "__main__":
    import uvicorn

    # uvicorn.run 参数说明：
    #   "main:app"        第一个参数是"模块名:应用变量名"，
    #                     等价于告诉 uvicorn "去 main.py 里找名叫 app 的对象"
    #   host="127.0.0.1"  只允许本机访问；想局域网访问改成 "0.0.0.0"
    #   port=8000         监听端口，被占用时可改成 8001
    #   reload=True       代码一改就自动重启（开发期很方便，生产环境要关掉）
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
