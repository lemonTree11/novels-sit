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

import math
from pathlib import Path

from fastapi import FastAPI, Request, Depends, Form, Query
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

    return templates.TemplateResponse(
        request, "book_detail.html", {"book": book, "chapters": chapters}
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
    return templates.TemplateResponse(
        request,
        "read.html",
        {
            "book": book,
            "chapter": chapter,
            "prev_id": prev_id,
            "next_id": next_id,
        },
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
    db: Session = Depends(get_db),
):
    """处理"新增书籍"表单提交"""
    # .strip() 去掉首尾空格，避免用户手滑输入一堆空格
    book = Book(title=title.strip(), author=author.strip(), intro=intro.strip())
    db.add(book)
    db.commit()

    # 提交成功后重定向回后台首页（浏览器会再发一次 GET /admin）。
    # 为什么要重定向而不是直接渲染页面？
    #   否则用户按 F5 刷新会重复提交一次表单，产生重复数据（经典的"重复提交"问题）
    # 为什么是 303？
    #   303 See Other 明确告诉浏览器"用 GET 去访问新地址"，
    #   用 302 的话某些情况下浏览器可能仍用 POST 访问新地址
    return RedirectResponse(url="/admin", status_code=303)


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
        # 这里没有 request 参数，无法渲染模板，直接用异常让 FastAPI 返回标准 404
        from fastapi import HTTPException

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
