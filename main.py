"""
main.py —— mini读书站的程序入口

职责：
1. 创建 FastAPI 应用对象（app）
2. 配置模板引擎（Jinja2）和静态文件目录（css、图片等）
3. 定义各个页面路由（首页 / 书籍详情 / 章节阅读）
4. 作为脚本直接运行时，启动 uvicorn 服务器

启动方式：
    python main.py
然后浏览器访问 http://127.0.0.1:8010/
（默认端口 8010，避免和本机的 casehub 抢 8000；设 PORT 环境变量可改）
"""

import hashlib
import hmac
import logging
import math
import os
import re
import secrets
import smtplib
import uuid
from datetime import timedelta
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Request, Depends, Form, Query, File, UploadFile, HTTPException
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

# 从 models.py 导入：get_db 是数据库会话依赖，Book / Chapter 是两张表的模型类
# 阶段 15 又多了三张表：User（账号）/ ShelfItem（书架）/ ReadingProgress（阅读进度）
# 阶段 16 再加一张：LoginThrottle（登录失败计数）
from models import (
    get_db,
    Book,
    Chapter,
    User,
    ShelfItem,
    ReadingProgress,
    LoginThrottle,
    PasswordReset,
    utcnow,
)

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

ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "miniadmin123")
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
# 用户账号：密码哈希 / 会话 Cookie / 当前用户
# ---------------------------------------------------------------------------
# 阶段 15 之前，书架和阅读进度都存在用户浏览器的 Cookie 里，好处是不用登录，
# 坏处非常明显：换台电脑、换个浏览器、清一次缓存，收藏全没了。
# 这一阶段加"账号"，把书架搬进数据库，Cookie 里只留一个"我是谁"的凭证。

# 签发会话 Cookie 用的密钥。
# 生产环境必须用环境变量 SECRET_KEY 注入，代码里这个默认值只能用于本地开发。
# 为什么它这么关键？因为它一旦泄漏，攻击者就能自己签一个"我是 1 号用户"的
# Cookie，直接冒充任何人——无需知道任何密码。
SECRET_KEY = os.environ.get("SECRET_KEY", "mini-dev-secret-change-me")

USER_COOKIE = "mini_user"                  # 会话 Cookie 名
USER_COOKIE_MAX_AGE = 60 * 60 * 24 * 30    # 30 天：阅读站不希望天天让人登录

# 密码哈希用的迭代次数。
# 26 万次是 OWASP 对 PBKDF2-HMAC-SHA256 的建议值之一。
# 数字越大越难破解，但每次登录也越慢；26 万次在本机约 0.1 秒，是个平衡点。
PBKDF2_ROUNDS = 260_000

# 用户名白名单：中文、英文、数字、下划线、短横线，3–20 个字符。
# 为什么不用一条"什么都允许"的规则？
#   用户名会出现在页面、URL、日志里，允许空格和符号会带来一堆麻烦
#   （比如前后空格导致"看起来一样但登录不上"）。
# 为什么允许短横线？因为大家在别的网站（github、邮箱）都习惯用 a-b 这种名字，
# 全部禁掉会显得很别扭。禁掉的是空格、引号、斜杠这些真正会惹麻烦的字符。
USERNAME_RE = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fa5]{3,20}$")

# 邮箱格式（阶段 17）。
# 只做"看起来像邮箱"的检查：有 @、前后非空、域名里有点。
# 为什么不写一个"完全符合 RFC 5322"的正则？
#   那东西长到没法读，而且**正则再严也验证不了邮箱是否真实存在**——
#   唯一可靠的办法是发一封验证邮件让对方点链接（本项目不做，写在文档的已知限制里）。
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")


def hash_password(password: str) -> str:
    """
    把明文密码变成可以安全存进数据库的字符串。

    存储格式（用 $ 分隔的四段，方便以后换算法时还能认出老格式）：
        pbkdf2_sha256$260000$<盐的十六进制>$<摘要的十六进制>

    两个关键设计：
      1. 盐（salt）：每个用户一份随机盐。没有盐的话，两个人都用 "123456"
         会算出完全相同的哈希，攻击者预先算好一张"常见密码 → 哈希"的表
         （彩虹表），一撞就出来了。加了盐，同一个密码也会算出不同结果。
      2. 慢哈希：迭代 26 万次。校验一次 0.1 秒对人无所谓，
         对"每秒试几亿次"的破解机器就是把成本放大了 26 万倍。

    用 secrets.token_hex 而不是 random：random 是可预测的伪随机，
    secrets 用的是操作系统提供的密码学安全随机源。
    """
    salt = secrets.token_hex(16)          # 16 字节盐 → 32 位十六进制字符
    digest = hashlib.pbkdf2_hmac(
        "sha256",                          # 摘要算法
        password.encode("utf-8"),          # 密码要先转成字节
        salt.encode("utf-8"),              # 盐同样要转字节
        PBKDF2_ROUNDS,
    ).hex()
    return f"pbkdf2_sha256${PBKDF2_ROUNDS}${salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    """
    校验密码是否正确。

    做法：从存储串里把"算法、迭代次数、盐"取出来，用同样的参数把用户
    输入的密码算一遍，再和存着的摘要比对。

    三个容易被写错的地方：
      1. 一定用 hmac.compare_digest 比对，不能用 ==，否则会有时序攻击
      2. 存储串格式不对（被人手工改坏、老数据）时直接返回 False，不能抛异常，
         否则一条烂数据能让整个登录接口 500
      3. 迭代次数从存储串里读，而不是用常量 PBKDF2_ROUNDS ——
         这样将来调大迭代次数时，老用户的密码依然能登录
    """
    try:
        algo, rounds_str, salt, digest = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        rounds = int(rounds_str)
    except (ValueError, AttributeError):
        return False

    computed = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), rounds
    ).hex()
    return hmac.compare_digest(computed, digest)


def password_fingerprint(stored_hash: str) -> str:
    """
    取密码哈希的"短指纹"，给会话签名用（阶段 17 新增）。

    为什么会话要和密码绑在一起？
      改密码的常见动机就是"我觉得号被人登了"。
      如果改完密码，别人那台设备上的 Cookie 还能继续用，
      那改密码等于白改 —— 这是很多小站的真实漏洞。

    做法：签名内容里掺进"当前密码哈希"的指纹。
      - 密码一变，哈希就变，指纹就变，签名全对不上 → 所有旧 Cookie 立即失效
      - 不直接存哈希进签名，只是取它的 HMAC 前 16 位，避免把哈希本身暴露在 Cookie 里

    注意：这里用的是**同一个 SECRET_KEY** 派生的另一把"子密钥"（靠前缀区分用途），
    不要拿会话签名直接当密码指纹用，两者混在一起容易互相削弱。
    """
    return hmac.new(
        SECRET_KEY.encode("utf-8"),
        f"pwd-{stored_hash}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:16]


def user_token(user_id: int, pwd_hash: str) -> str:
    """
    给"用户 id + 当前密码指纹"算一个签名，用来证明这个 Cookie 是本站签发的。

    为什么不能直接在 Cookie 里写 "1"？
      因为 Cookie 存在用户浏览器里，用户完全可以把它改成 "2"，
      那就变成"我登录一次，就能看别人的书架"。
      加上签名后，改 id 就签不上名，服务端一验就知道是伪造的。

    为什么还要带上密码指纹（阶段 17）？
      这样"改密码"这个动作天然带上了"踢下线"的效果：
      指纹变了 → 所有用旧密码签发的 Cookie 全部验签失败 → 必须重新登录。
      不需要额外维护"会话表"或"版本号"，也不会有遗漏的清理任务。

    签名 = HMAC-SHA256(密钥, "user-<id>-<密码指纹>")。
    因为只有服务端知道 SECRET_KEY，用户算不出正确的签名。
    """
    return hmac.new(
        SECRET_KEY.encode("utf-8"),
        f"user-{user_id}-{password_fingerprint(pwd_hash)}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def make_user_cookie(user_id: int, pwd_hash: str) -> str:
    """拼出 Cookie 的值，格式 "<用户id>.<签名>"，例如 "3.9f2a..." """
    return f"{user_id}.{user_token(user_id, pwd_hash)}"


def get_current_user(request: Request, db: Session) -> User | None:
    """
    从 Cookie 里认出"当前登录的是谁"。认不出来就返回 None（当作游客）。

    这函数在几乎每个页面都要调用，所以对异常必须极度宽容：
    Cookie 缺失、格式不对、签名不对、用户已被删除 —— 一律返回 None，
    绝不允许抛异常，否则一个脏 Cookie 能让整站 500。

    阶段 17 之后顺序变了：**先查用户，再验签**。
      因为验签要用到"这个人当前的密码哈希"，而哈希只在数据库里。
      代价是每次请求多一次主键查询（SQLite 里很便宜，而且大多数请求本来就要查库）。
      换来的是"改完密码旧会话立刻失效"，这个交换是划算的。

    注意：这里的 db 是路由自己的会话，不用另开一个，
    保证"查用户"和"查书架"看到的是同一份数据。
    """
    raw = request.cookies.get(USER_COOKIE, "")
    if not raw or "." not in raw:
        return None

    user_id_str, _, signature = raw.partition(".")
    if not user_id_str.isdigit():
        return None

    user = db.get(User, int(user_id_str))
    if user is None:
        return None   # 账号已注销 / 数据库被重置，旧 Cookie 自然失效

    if not hmac.compare_digest(signature, user_token(user.id, user.password_hash)):
        return None   # 签名不对，或密码已经改过（旧会话被踢下线）

    return user


def render(
    request: Request,
    template_name: str,
    context: dict | None = None,
    user: User | None = None,
    status_code: int = 200,
    headers: dict | None = None,
):
    """
    统一的页面渲染函数，包一层 templates.TemplateResponse。

    为什么要包这一层？
      导航栏每个页面都要显示"当前登录的用户名 / 登录入口"，
      如果靠每个路由自己往 context 里塞 current_user，早晚会漏一个，
      那一页的导航就变成"明明登录了却显示登录按钮"。

      包一层之后，current_user 由这里统一注入，模板里永远能直接用它。

    参数 user：由路由先算好传进来（路由本来就有 db 会话，避免重复查库）。
    参数 headers：给响应加自定义头（阶段 16 的 Retry-After 就靠它）。
    """
    ctx = dict(context or {})
    # 用 setdefault：万一某个路由想显式覆盖，也允许
    ctx.setdefault("current_user", user)
    return templates.TemplateResponse(
        request, template_name, ctx, status_code=status_code, headers=headers
    )


# ---------------------------------------------------------------------------
# 登录限流：挡住暴力破解
# ---------------------------------------------------------------------------
# 背景：上一阶段的登录接口能无限次试密码。一个 6 位纯数字密码只有 100 万种可能，
# 脚本按每秒 10 次算，不到 30 小时就能跑完；而真实用户往往用"名字+生日"这种弱密码。
# 限流的思路不是"让密码更复杂"，而是**让猜测次数变得极其有限**。
#
# 两条独立的闸门，缺一不可：
#   按 IP   —— 挡住"一台机器拼命试很多账号"（撞库）
#   按用户名—— 挡住"一堆机器分散试同一个账号"（代理池绕 IP 限制）
#
# 阈值为什么不设成一样？
#   用户名维度如果也设 5 次，任何人都能故意输错 5 次把别人的号锁死（这叫锁定型 DoS）。
#   所以用户名维度放宽到 20 次：正常用户打错几次不会中招，攻击者又必须堆量才能绕过。
MAX_IP_FAILS = 5         # 同一 IP 连错 5 次
MAX_USER_FAILS = 20      # 同一账号累计错 20 次（跨 IP 汇总）
LOCK_SECONDS = 15 * 60   # 锁 15 分钟
WINDOW_SECONDS = 15 * 60 # 计数窗口：15 分钟内的失败才算进同一轮


def client_ip(request: Request) -> str:
    """
    取"请求来自哪个 IP"，作为限流的 key。

    这里**故意不去手工解析 X-Forwarded-For**：
      那个头是客户端可以自己伪造的，谁都能写一行 "X-Forwarded-For: 1.2.3.4"
      来绕过限流。正确做法是让离用户最近的那层代理（Nginx）来写，
      后端只信任来自本机代理的这个头 —— 这正是 uvicorn 的
      `--proxy-headers --forwarded-allow-ips=127.0.0.1` 干的事。
      开启后，request.client.host 拿到的就是真实客户端 IP。

    TestClient 场景下没有真实网络，这个值固定是 "testclient"，
    测试里可以用 TestClient(app, client=("1.2.3.4", 123)) 指定不同 IP。
    """
    return request.client.host if request.client else "unknown"


def _throttle_row(db: Session, key: str) -> LoginThrottle | None:
    """查这个 key 的计数行，没有就返回 None"""
    return db.query(LoginThrottle).filter(LoginThrottle.key == key).first()


def locked_seconds(db: Session, key: str) -> int:
    """
    这个 key 还要被锁多少秒。返回 0 表示没锁、可以继续尝试。

    只读，不写库 —— 所以检查锁这一步可以在密码校验之前放心调用。
    """
    row = _throttle_row(db, key)
    if row is None or row.locked_until is None:
        return 0

    remain = int((row.locked_until - utcnow()).total_seconds())
    return remain if remain > 0 else 0


def register_failure(db: Session, key: str, limit: int) -> None:
    """
    记一次失败，够数就上锁。

    三个细节都是为了"别把正常用户误伤"：
      1. 窗口过期 → 计数从 1 重新开始（不累计历史失败）
      2. 达到阈值 → 写 locked_until，而不是删数据；到期后自动失效
      3. 一次 commit 落库（不 commit 的话请求结束会话关闭，计数就白记了）
    """
    now = utcnow()
    row = _throttle_row(db, key)

    if row is None:
        row = LoginThrottle(key=key, fail_count=1, window_start=now)
        db.add(row)
    else:
        window_expired = (now - row.window_start).total_seconds() > WINDOW_SECONDS
        if window_expired:
            row.fail_count = 1
            row.window_start = now
            row.locked_until = None
        else:
            row.fail_count += 1

    if row.fail_count >= limit:
        row.locked_until = now + timedelta(seconds=LOCK_SECONDS)

    db.commit()


def clear_failures(db: Session, *keys: str) -> None:
    """
    登录成功后清空计数。

    为什么成功也要清？否则一个人前 4 次打错、第 5 次对了，
    明天再打错 1 次就直接被锁 —— 对正常用户来说莫名其妙。
    """
    db.query(LoginThrottle).filter(LoginThrottle.key.in_(keys)).delete(
        synchronize_session=False
    )
    db.commit()


def throttle_message(wait_seconds: int) -> str:
    """把"还要等多久"翻译成人话，秒数向上取整到分钟（1 分 1 秒也说 2 分钟）"""
    minutes = max(1, math.ceil(wait_seconds / 60))
    return f"尝试次数过多，请 {minutes} 分钟后再试"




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
def admin_login_form(request: Request, db: Session = Depends(get_db)):
    """显示登录表单。已经登录过的话直接送回后台，省一次输入"""
    if is_admin(request):
        return RedirectResponse(url="/admin", status_code=303)

    nxt = _safe_next(request.query_params.get("next", "/admin"))
    return render(
        request,
        "admin_login.html",
        {"next": nxt, "error": None},
        user=get_current_user(request, db),
    )


@app.post("/admin/login")
def admin_login(
    request: Request,
    password: str = Form(..., min_length=1, max_length=200),
    next: str = Form("/admin"),
    db: Session = Depends(get_db),
):
    """
    校验口令：对了发凭证，错了留在原页并给出提示。

    阶段 16 给它加了限流：后台口令是"一个密码保护整个后台"，
    被撞开的后果比普通账号严重得多（能删你所有内容），
    所以这里同样 5 次失败锁 15 分钟。
    """
    nxt = _safe_next(next)

    # 后台只有一个"口令"、没有用户名，所以只能按 IP 限流。
    # 这台机器被锁了不会影响别人登录后台（除非他们从同一个出口 IP 来）。
    throttle_key = f"admin-ip:{client_ip(request)}"

    wait = locked_seconds(db, throttle_key)
    if wait > 0:
        return render(
            request,
            "admin_login.html",
            {"next": nxt, "error": throttle_message(wait)},
            user=get_current_user(request, db),
            status_code=429,
            headers={"Retry-After": str(wait)},
        )

    if not hmac.compare_digest(password, ADMIN_PASSWORD):
        register_failure(db, throttle_key, MAX_IP_FAILS)
        # 401 而不是 403：含义是"你还没证明自己是谁"，正好对应登录失败
        # 状态码给 401，但页面还是正常渲染登录表单，用户能直接重试
        return render(
            request,
            "admin_login.html",
            {"next": nxt, "error": "口令不正确，请重新输入"},
            user=get_current_user(request, db),
            status_code=401,
        )

    # 登录成功清计数，避免"错 4 次 → 对了 → 明天再错 1 次就被锁"
    clear_failures(db, throttle_key)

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
# 路由 0：用户注册 / 登录 / 登出
# ---------------------------------------------------------------------------
# 这一组是"读者账号"，和上面的"后台管理口令"是两套完全独立的身份：
#   后台口令  → 一个人（站长），只为了能改内容
#   用户账号  → 很多人，只为了保存自己的书架和进度
# 两者用不同的 Cookie，互不干扰：普通读者登录了也进不了后台，反之亦然。

# 登录失败时拿来"陪跑"的假哈希。
# 作用：即使查不到这个用户名，也照样跑一遍 26 万次 PBKDF2，
# 让"用户不存在"和"密码错了"耗时接近。
# 否则攻击者能靠响应时间判断哪些用户名是真的（这叫账号枚举）。
_DUMMY_HASH = f"pbkdf2_sha256${PBKDF2_ROUNDS}${'0' * 32}${'0' * 64}"


def _safe_path(target: str, default: str = "/shelf") -> str:
    """
    校验"登录后跳哪去"，防开放重定向。

    只认以单个 / 开头的站内路径：
      "/shelf"             ✓
      "//evil.com"         ✗ 浏览器会把 //evil.com 当成协议相对 URL，跳到外站
      "https://evil.com"   ✗
    """
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return default


def _merge_anonymous_data(request: Request, db: Session, user: User) -> int:
    """
    把"登录前存在 Cookie 里的书架和进度"并入账号，返回并入的书本数。

    为什么需要这一步？
      老用户可能一直在用 Cookie 版书架，突然要登录才能同步。
      如果不搬，他一点登录，原来收藏的书全"消失"了——体验上非常糟糕。
      这类"旧数据迁移"在真实系统里极其常见（换存储、换表结构都要做）。

    三条规则：
      1. 只增不覆盖：账号里已有的收藏、已有的进度一律不动
      2. 校验数据真实性：书/章节必须真的存在，Cookie 是可以被手工改的
      3. 数量设上限：Cookie 是客户端数据，理论上可以塞几千个 id，
         不设上限等于给数据库开了个批量写入的口子
    """
    ids = parse_shelf(request.cookies.get(SHELF_COOKIE, ""))[:200]
    progress = parse_progress(request.cookies.get(PROGRESS_COOKIE, ""))

    if not ids and not progress:
        return 0

    # 账号里已有的收藏，用来做去重（一次查完，别在循环里查库）
    owned = {
        row.book_id
        for row in db.query(ShelfItem).filter(ShelfItem.user_id == user.id).all()
    }

    added = 0
    for book_id in ids:
        if book_id in owned:
            continue
        if db.get(Book, book_id) is None:   # 书已被删除，跳过
            continue
        db.add(ShelfItem(user_id=user.id, book_id=book_id))
        added += 1

    # 进度：账号里已有这本书的进度就不动，避免"刚读到第 5 章被旧 Cookie 打回第 1 章"
    done = {
        row.book_id
        for row in db.query(ReadingProgress)
        .filter(ReadingProgress.user_id == user.id)
        .all()
    }
    for book_id, chapter_id in progress.items():
        if book_id in done:
            continue
        chapter = db.get(Chapter, chapter_id)
        if chapter is None or chapter.book_id != book_id:   # 章节不属于这本书 → 脏数据
            continue
        db.add(
            ReadingProgress(user_id=user.id, book_id=book_id, chapter_id=chapter_id)
        )

    db.commit()
    return added


def _clear_anonymous_cookies(response) -> None:
    """
    迁移完成后把旧 Cookie 清掉。

    为什么必须清？如果留着，用户下次以"游客"身份访问（比如退出登录后），
    会看到一份"上一个账号的书架"，既困惑又有隐私问题。
    """
    response.delete_cookie(SHELF_COOKIE, path="/")
    response.delete_cookie(PROGRESS_COOKIE, path="/")


def _login_response(request: Request, user: User, db: Session, nxt: str):
    """
    登录/注册成功后的统一收尾：发凭证 → 迁移旧数据 → 跳转。

    三个步骤的顺序有讲究：
      1. 先发凭证：保证即使后面迁移出问题，用户也至少是"登录成功"的状态
      2. 再迁移：此时才需要知道"现在是谁"
      3. 最后清 Cookie：迁移完立刻把临时数据删掉，避免重复迁移
    """
    _merge_anonymous_data(request, db, user)

    response = RedirectResponse(url=nxt, status_code=303)
    response.set_cookie(
        key=USER_COOKIE,
        value=make_user_cookie(user.id, user.password_hash),
        max_age=USER_COOKIE_MAX_AGE,
        httponly=True,          # 禁止 JS 读取，降低 XSS 偷走会话的风险
        samesite="lax",         # 缓解 CSRF：跨站 POST 不会带上它
        secure=_is_https(request),
    )
    _clear_anonymous_cookies(response)
    return response


@app.get("/register")
def register_form(request: Request, db: Session = Depends(get_db)):
    """显示注册表单"""
    user = get_current_user(request, db)
    if user:
        return RedirectResponse(url="/shelf", status_code=303)

    nxt = _safe_path(request.query_params.get("next", "/shelf"))
    return render(
        request, "auth.html", {"mode": "register", "next": nxt, "error": None}, user=user
    )


@app.post("/register")
def register(
    request: Request,
    username: str = Form(..., max_length=32),
    password: str = Form(..., max_length=64),
    password2: str = Form(""),
    email: str = Form(""),
    next: str = Form("/shelf"),
    db: Session = Depends(get_db),
):
    """
    处理注册：校验格式 → 查重名 → 存哈希 → 自动登录

    阶段 17 起多了一个可选字段 email：
      填了 → 以后能自助找回密码
      没填 → 照样能注册，但忘记密码只能找站长重置
    """
    nxt = _safe_path(next)
    name = username.strip()
    mail = email.strip()

    def fail(msg: str):
        # 状态码用 400：请求本身格式合法，是"业务规则不允许"，不是语法错误
        return render(
            request,
            "auth.html",
            {
                "mode": "register",
                "next": nxt,
                "error": msg,
                "username": name,
                "email": mail,
            },
            status_code=400,
        )

    if not USERNAME_RE.fullmatch(name):
        return fail("用户名需为 3–20 位中文、字母、数字、下划线或短横线")
    if len(password) < 6:
        return fail("密码至少 6 位")
    if password != password2:
        return fail("两次输入的密码不一致")
    if mail and not EMAIL_RE.fullmatch(mail):
        return fail("邮箱格式看起来不对，留空则暂不支持自助找回密码")

    # 先查一次给出友好提示。
    # 但注意：仅靠这一步防不住并发重名，真正的保险是数据库的 unique 约束，
    # 下面 commit 时也要接住 IntegrityError。
    if db.query(User).filter(User.username == name).first():
        return fail("这个用户名已经被注册了，换一个试试")

    user = User(
        username=name,
        password_hash=hash_password(password),
        email=mail or None,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        # 两个请求同时注册同一个名字，数据库会拒绝第二条
        db.rollback()
        return fail("这个用户名已经被注册了，换一个试试")

    db.refresh(user)   # commit 后刷新，拿到自增的 id
    return _login_response(request, user, db, nxt)


@app.get("/login")
def login_form(request: Request, reset: int = 0, db: Session = Depends(get_db)):
    """
    显示登录表单。

    reset=1 是"刚刚重置过密码"的标记，只为了在页面上显示一句成功提示。
    为什么用 URL 参数而不是 flash 消息？项目没引入会话中间件，
    一个 ?reset=1 足够表达"刚才那一步成功了"，而且刷新一次就没了，不会一直挂着。
    """
    user = get_current_user(request, db)
    if user:
        return RedirectResponse(url="/shelf", status_code=303)

    nxt = _safe_path(request.query_params.get("next", "/shelf"))
    return render(
        request,
        "auth.html",
        {
            "mode": "login",
            "next": nxt,
            "error": None,
            "notice": "密码已重置，请用新密码登录" if reset else None,
        },
        user=user,
    )


@app.post("/login")
def login(
    request: Request,
    username: str = Form(..., max_length=32),
    password: str = Form(..., max_length=64),
    next: str = Form("/shelf"),
    db: Session = Depends(get_db),
):
    """
    处理登录：查锁 → 查用户 → 校验密码 → 发凭证。

    顺序很关键：**先查锁，再校验密码**。
    反过来的话，被锁期间攻击者依然能靠响应时间/状态判断密码对不对，
    限流就只挡住了"登录成功"，没挡住"试探"。
    """
    nxt = _safe_path(next)
    name = username.strip()

    ip_key = f"login-ip:{client_ip(request)}"
    user_key = f"login-user:{name}"

    # 两道闸门谁先到期都算被锁，取等待时间更长的那个
    wait = max(locked_seconds(db, ip_key), locked_seconds(db, user_key))
    if wait > 0:
        return render(
            request,
            "auth.html",
            {
                "mode": "login",
                "next": nxt,
                "error": throttle_message(wait),
                "username": name,
            },
            status_code=429,   # 429 Too Many Requests：语义就是"你请求太多了"
            headers={"Retry-After": str(wait)},   # 告诉客户端多久后可以再试
        )

    user = db.query(User).filter(User.username == name).first()

    # 用户不存在时也跑一次哈希（用假哈希），让耗时保持一致，防账号枚举
    ok = verify_password(password, user.password_hash if user else _DUMMY_HASH)

    if not user or not ok:
        # 失败要记在**两个维度**上：这个 IP 记一次，这个用户名也记一次。
        # 只记 IP 的话，攻击者换代理就能继续试同一个账号；
        # 只记用户名的话，一台机器可以换着账号刷。
        register_failure(db, ip_key, MAX_IP_FAILS)
        register_failure(db, user_key, MAX_USER_FAILS)

        # 提示语刻意不区分"用户不存在"和"密码错误"：
        # 区分开就等于告诉攻击者"这个用户名是真的，继续试密码吧"
        return render(
            request,
            "auth.html",
            {
                "mode": "login",
                "next": nxt,
                "error": "用户名或密码不正确",
                "username": name,
            },
            status_code=401,
        )

    # 登录成功：两个计数器都清零，避免"昨天错了 4 次"影响今天
    clear_failures(db, ip_key, user_key)

    return _login_response(request, user, db, nxt)


@app.post("/logout")
def logout():
    """退出登录：删会话 Cookie，回首页"""
    response = RedirectResponse(url="/", status_code=303)
    response.delete_cookie(USER_COOKIE, path="/")
    return response


# ---------------------------------------------------------------------------
# 路由 0.5：改密码 / 找回密码（阶段 17）
# ---------------------------------------------------------------------------
# 这一组补的是"账号体系最后一块缺口"：
#   改密码   —— 登录状态下，用旧密码换新密码（最安全、也最常用的路径）
#   找回密码 —— 忘了密码，靠"只有本人收得到的一次性链接"重设
#
# 三个贯穿全篇的原则：
#   1. 改密码必须验旧密码。只验新密码的话，别人用你忘关的电脑就能把号占走
#   2. 重置链接自己就是"通行证"，所以它必须：随机、一次性、30 分钟过期、越权拿不到
#   3. 任何"找回"类接口都不能泄漏"这个用户名存不存在"，否则等于白送一个账号枚举接口

# 重置链接的存活时间。为什么不是 24 小时？
#   链接会长期躺在邮箱里，邮箱一旦被攻破（或者别人用过你电脑的网页版邮箱），
#   越长的有效期 = 越长的可利用窗口。30 分钟足够本人操作。
RESET_TOKEN_TTL_MINUTES = 30

# 找回密码接口的频率上限：同一 IP 15 分钟内最多 5 次。
# 为什么单独一条限制？因为这个接口会"发信"，
# 不限流就等于给攻击者一个免费的信件轰炸器（拿你的邮箱去骚扰别人）。
MAX_RESET_REQUESTS = 5

# ---- 发信配置（环境变量驱动，默认什么都不配也能跑）----
# 配了 SMTP_HOST 就真发邮件；没配就把链接打到日志里。
# 这样"学习者本地"和"上线后的真实服务器"用的是同一份代码，只是配置不同。
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_FROM = os.environ.get("SMTP_FROM", SMTP_USER)

# 调试开关：=1 时，找回密码页面直接显示重置链接（省得去翻日志）。
# 默认关闭 —— 生产环境千万不能开，等于谁都能重置任何人的密码。
RESET_DEBUG_SHOW_LINK = os.environ.get("MINI_RESET_DEBUG", "") == "1"

logger = logging.getLogger("uvicorn.error")


def account_redirect() -> RedirectResponse:
    """未登录用户访问"账号设置"类页面时的统一跳转：去登录，登完再回来"""
    return RedirectResponse(url="/login?next=/account/password", status_code=303)


def _reissue_session(request: Request, user: User) -> RedirectResponse:
    """
    用"新的密码哈希"重签一次会话 Cookie。

    改密码之后，旧签名全部失效（因为签名里掺了密码指纹）。
    包括**当前这台设备**——所以必须马上给当前浏览器发一个新 Cookie，
    否则用户改完密码就被自己踢下线，体验很怪。
    """
    response = RedirectResponse(url="/account/password?changed=1", status_code=303)
    response.set_cookie(
        key=USER_COOKIE,
        value=make_user_cookie(user.id, user.password_hash),
        max_age=USER_COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=_is_https(request),
    )
    return response


def change_password(db: Session, user: User, new_password: str) -> None:
    """
    真正落地"换密码"这一个动作，三个地方共用（改密码 / 重置 / 命令行脚本）：
      1. 写新哈希
      2. 作废这个用户所有还没用的重置令牌
      3. 清掉登录失败计数（否则刚重置完，结果还因为旧计数被锁着）

    第 2 步为什么重要？改完密码还留着旧令牌，
    等于"我换了锁，但前房客的钥匙还能开"，必须一起作废。
    """
    user.password_hash = hash_password(new_password)
    db.query(PasswordReset).filter(
        PasswordReset.user_id == user.id,
        PasswordReset.used_at.is_(None),
    ).update({"used_at": utcnow()}, synchronize_session=False)
    db.commit()
    # 只清"这个账号"的失败计数。
    # 不去清 IP 维度的计数：那等于"只要重置成功一次，这个 IP 的撞库记录就归零"，
    # 攻击者反而能用"重置自己的号"来给自己解锁。
    clear_failures(db, f"login-user:{user.username}")


def create_reset_token(db: Session, user: User) -> str:
    """
    给某个用户生成一条重置令牌，返回令牌字符串。

    token_urlsafe(32) 生成 43 个字符的随机串（32 字节熵）。
    为什么必须用 secrets 而不是 random？random 是可预测的伪随机，
    攻击者观察若干个令牌就能推算出下一个；secrets 用的是操作系统的密码学随机源。

    生成新令牌前，先把这个人**旧的那些没用过的**全部作废：
    用户点了两次"发送链接"，邮箱里会有两封，
    只有最新那封能用 —— 否则一年前的邮件永久有效，泄漏面无限扩大。
    """
    now = utcnow()
    db.query(PasswordReset).filter(
        PasswordReset.user_id == user.id,
        PasswordReset.used_at.is_(None),
    ).update({"used_at": now}, synchronize_session=False)

    token = secrets.token_urlsafe(32)
    db.add(
        PasswordReset(
            token=token,
            user_id=user.id,
            expires_at=now + timedelta(minutes=RESET_TOKEN_TTL_MINUTES),
        )
    )
    db.commit()
    return token


def load_valid_reset(db: Session, token: str) -> PasswordReset | None:
    """
    校验令牌是否可用：存在、没用过、没过期。任一不满足返回 None。

    为什么三种情况都返回 None、不区分原因？
      页面上没必要告诉攻击者"你这个令牌是真的但过期了"，
      统一提示"链接无效或已过期，请重新申请"就够了。
    """
    row = db.query(PasswordReset).filter(PasswordReset.token == token).first()
    if row is None or row.used_at is not None:
        return None
    if row.expires_at <= utcnow():
        return None
    return row


def reset_url(request: Request, token: str) -> str:
    """
    拼出完整的重置链接。

    为什么不能用相对路径 "/reset/xxx"？因为链接是要发到邮箱里的，
    收件人点开的是一个绝对 URL。request.base_url 会带上协议和域名
    （反代场景靠 uvicorn 的 --proxy-headers 拿到真实的 scheme 和 Host）。
    """
    return f"{str(request.base_url).rstrip('/')}/reset/{token}"


def send_reset_mail(to_addr: str, username: str, link: str) -> bool:
    """
    发重置邮件。返回是否"真的发出去了"。

    两条路径：
      配了 SMTP_HOST → 用标准库 smtplib 真发（不需要任何第三方包）
      没配           → 打一条 WARNING 日志，把链接写进去，方便本地/练习环境自测

    为什么用可以返回 False 而不是抛异常？
      邮件发不出去是"外部服务问题"，不该让用户的请求 500。
      调用方拿到 False 后照样提示"如果账号存在，链接已发送"——
      对用户来说结果一致，对攻击者来说拿不到"发信成功/失败"这个信息。
    """
    if not SMTP_HOST:
        logger.warning(
            "[找回密码] 未配置 SMTP，重置链接只写日志：user=%s link=%s", username, link
        )
        return False

    msg = EmailMessage()
    msg["Subject"] = "mini读书 · 重置密码"
    msg["From"] = SMTP_FROM
    msg["To"] = to_addr
    msg.set_content(
        f"{username}，你好：\n\n"
        f"有人（希望是你本人）申请重置 mini读书 的密码。\n"
        f"链接 {RESET_TOKEN_TTL_MINUTES} 分钟内有效，且只能用一次：\n\n{link}\n\n"
        "如果不是你本人操作，忽略这封邮件即可，你的密码不会变。"
    )

    try:
        # 587 端口走 STARTTLS（先明文握手再升级加密），465 走 SSL。
        # 这里只处理 587 这一种最常见的写法，够用且好懂。
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=10) as server:
            server.starttls()
            if SMTP_USER:
                server.login(SMTP_USER, SMTP_PASSWORD)
            server.send_message(msg)
        return True
    except Exception as exc:   # 网络、认证、被拒收…… 一律当作"没发出去"
        logger.warning("[找回密码] 发信失败：%s", exc)
        return False


@app.get("/account/password")
def change_password_form(request: Request, changed: int = 0, db: Session = Depends(get_db)):
    """
    改密码表单。

    必须登录 —— 未登录直接 303 到登录页，并把"登完回哪"带上（next）。
    """
    user = get_current_user(request, db)
    if user is None:
        return account_redirect()

    return render(
        request,
        "account_password.html",
        {"error": None, "changed": bool(changed), "username": user.username},
        user=user,
    )


@app.post("/account/password")
def change_password_submit(
    request: Request,
    old_password: str = Form(..., max_length=64),
    new_password: str = Form(..., max_length=64),
    new_password2: str = Form(""),
    db: Session = Depends(get_db),
):
    """
    处理改密码：验旧密码 → 校验新密码 → 写库 → 重签会话。

    为什么**必须先验旧密码**？
      会话 Cookie 只能证明"这台浏览器登录过"，不能证明"坐在这台电脑前的是本人"。
      图书馆、网吧、借同事电脑，Cookie 都在。改密码是能锁死原主人的高危操作，
      所以必须要一次"只有本人才知道"的凭据。
    """
    user = get_current_user(request, db)
    if user is None:
        return account_redirect()

    def fail(msg: str, status_code: int = 400):
        return render(
            request,
            "account_password.html",
            {"error": msg, "changed": False, "username": user.username},
            user=user,
            status_code=status_code,
        )

    if not verify_password(old_password, user.password_hash):
        # 401 而不是 400：语义上是"你的身份凭据不对"
        return fail("当前密码不正确", status_code=401)

    if len(new_password) < 6:
        return fail("新密码至少 6 位")
    if new_password != new_password2:
        return fail("两次输入的新密码不一致")
    if new_password == old_password:
        # 不改也算成功？不行 —— 用户以为改了，其实没改，风险还在
        return fail("新密码不能和当前密码相同")

    change_password(db, user, new_password)
    return _reissue_session(request, user)


@app.get("/forgot")
def forgot_form(request: Request):
    """找回密码：输入用户名的表单"""
    return render(
        request,
        "forgot.html",
        {"message": None, "error": None, "dev_link": None, "ttl": RESET_TOKEN_TTL_MINUTES},
    )


@app.post("/forgot")
def forgot_submit(
    request: Request,
    username: str = Form("", max_length=32),
    db: Session = Depends(get_db),
):
    """
    处理找回申请：查用户 → 有邮箱就生成令牌并发信。

    两条铁律：

    1. **不管账号存不存在，页面提示必须一模一样**
       "这个用户名不存在"这种友好提示，等于送攻击者一个账号枚举接口。
       真实产品（GitHub、Google）全是一个腔调："如果账号存在，我们已经发送了邮件"。

    2. **这个接口要限流**
       它每次都可能发一封邮件出去。不限流 = 免费给攻击者一个"用你的域名轰别人邮箱"的工具。
    """
    name = username.strip()
    ip_key = f"reset-ip:{client_ip(request)}"

    wait = locked_seconds(db, ip_key)
    if wait > 0:
        return render(
            request,
            "forgot.html",
            {
                "message": None,
                "error": throttle_message(wait),
                "dev_link": None,
                "ttl": RESET_TOKEN_TTL_MINUTES,
            },
            status_code=429,
            headers={"Retry-After": str(wait)},
        )

    # 每一次请求都记一次（成功也记）：这是"频率限制"，不是"失败计数"
    register_failure(db, ip_key, MAX_RESET_REQUESTS)

    user = db.query(User).filter(User.username == name).first() if name else None

    dev_link = None
    # 统一的提示文案，注意它和"账号不存在""没绑邮箱"返回的内容完全一致
    message = "如果这个账号存在并且绑定了邮箱，我们已经把重置链接发了过去。"

    if user is not None and user.email:
        token = create_reset_token(db, user)
        link = reset_url(request, token)
        sent = send_reset_mail(user.email, user.username, link)
        # 调试开关：没配 SMTP 且开了 MINI_RESET_DEBUG 时，直接把链接显示在页面上
        if RESET_DEBUG_SHOW_LINK and not sent:
            dev_link = link
    elif user is not None and not user.email:
        # 这种情况确实需要给用户一条不同的出路，否则他永远等不到邮件。
        # 但它会泄漏"这个用户名存在"，所以只在**他自己已经知道用户名**的前提下成立——
        # 我们接受这个取舍，并把它写进文档的已知限制里。
        message = (
            "这个账号没有绑定邮箱，无法自助找回。"
            "请联系站长（后台管理员）帮你重置密码。"
        )

    return render(
        request,
        "forgot.html",
        {
            "message": message,
            "error": None,
            "dev_link": dev_link,
            "ttl": RESET_TOKEN_TTL_MINUTES,
        },
    )


@app.get("/reset/{token}")
def reset_form(request: Request, token: str, db: Session = Depends(get_db)):
    """重置密码表单：先验令牌，无效就只给一个"链接无效"的页面"""
    row = load_valid_reset(db, token)
    if row is None:
        return render(
            request,
            "reset.html",
            {"invalid": True, "error": None, "token": None, "username": None},
            status_code=400,
        )

    return render(
        request,
        "reset.html",
        {"invalid": False, "error": None, "token": token, "username": row.user.username},
    )


@app.post("/reset/{token}")
def reset_submit(
    request: Request,
    token: str,
    new_password: str = Form(..., max_length=64),
    new_password2: str = Form(""),
    db: Session = Depends(get_db),
):
    """
    用令牌重设密码。

    成功后：写新哈希 → 令牌标记已用 → 该用户所有旧会话失效 → 跳去登录页。
    为什么成功也要作废令牌？因为它是"一次性通行证"，
    留在浏览器历史/邮箱里还能被重复利用，就失去了一次性的意义。
    """
    row = load_valid_reset(db, token)
    if row is None:
        return render(
            request,
            "reset.html",
            {"invalid": True, "error": None, "token": None, "username": None},
            status_code=400,
        )

    user = row.user

    def fail(msg: str):
        return render(
            request,
            "reset.html",
            {"invalid": False, "error": msg, "token": token, "username": user.username},
            status_code=400,
        )

    if len(new_password) < 6:
        return fail("新密码至少 6 位")
    if new_password != new_password2:
        return fail("两次输入的新密码不一致")

    # 先把这个令牌标成已用，再改密码。
    # 顺序很重要：万一中间出错，令牌已经废了，不会出现"密码没改但链接还能用"。
    row.used_at = utcnow()
    db.commit()

    # change_password 会把该用户其余未用令牌也一起作废
    change_password(db, user, new_password)

    # 重置完不自动登录：让用户用新密码自己登一次，
    # 这样能立刻验证"新密码确实记住了"，也避免在公共电脑上留下会话。
    response = RedirectResponse(url="/login?reset=1", status_code=303)
    response.delete_cookie(USER_COOKIE, path="/")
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

    # 先认人（阶段 18）：首页要显示"继续阅读"，得知道这个人读到哪了。
    # 这里取一次、最后传给 render，避免下面再查一遍库。
    user = get_current_user(request, db)

    # ------------------------------------------------------------------
    # 阶段 18：继续阅读卡片
    # 只在"没在搜索"时显示 —— 搜索是带着明确目的来的，
    # 这时候在顶部塞一张"你上次读的书"，属于打扰。
    # ------------------------------------------------------------------
    resume = None
    if not keyword:
        pair = recent_reading(request, db, user)
        if pair is not None:
            book_id, chapter_id = pair
            book = db.get(Book, book_id)
            # 一个 info 只算一本书，所以这里传单元素字典；
            # 复用 progress_infos 是为了让"百分比"只有一套算法，
            # 首页和书架不会算出两个不一样的结果。
            info = progress_infos(db, {book_id: chapter_id}).get(book_id)
            # 书被删了、或者进度指向的章节已不属于这本书（脏数据）→ 干脆不显示
            if book is not None and info is not None:
                resume = {"book": book, **info}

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
    #
    # render() 是本项目自己的封装（见文件上方），多干了一件事：
    # 把当前登录用户顺手塞进上下文，导航栏靠它决定显示"用户名"还是"登录"。
    return render(
        request,
        "index.html",
        {
            "books": books,
            "keyword": keyword,        # 回填搜索框，让用户看到自己搜了什么
            "current": current,        # 当前页码
            "total_pages": total_pages,
            "total": total,            # 命中总条数
            "resume": resume,          # 阶段 18：继续阅读卡片的数据（可能为 None）
        },
        user=user,
    )


# ---------------------------------------------------------------------------
# 路由 2：书籍详情页 —— 显示简介 + 章节目录
# ---------------------------------------------------------------------------
# {book_id} 是路径参数（Path Parameter），用户访问 /book/1 时，
# FastAPI 会把 "1" 自动转换成 int 传给 book_id。
# 因为类型注解写的是 int，如果用户访问 /book/abc 会自动返回 422 参数校验错误。
@app.get("/book/{book_id}")
def book_detail(request: Request, book_id: int, db: Session = Depends(get_db)):
    # 先认人：登录了就用数据库里的书架，没登录就用 Cookie 里的
    user = get_current_user(request, db)

    # 按主键查询一本书，等价 SQL：SELECT * FROM books WHERE id = ?;
    # 注意这里是 db.get()，不是 db.query(Book).get()：
    # 后者是 SQLAlchemy 1.x 的老 API，2.x 起标记为 legacy 会持续告警。
    book = db.get(Book, book_id)

    # 防御性判断：书不存在时直接返回友好的 404 页面，
    # 否则后面的模板里访问 book.title 会抛出 NoneType 异常，变成 500。
    if book is None:
        return render(
            request, "404.html", {"msg": "这本书不存在"}, user=user, status_code=404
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
    in_shelf = book_id in shelf_book_ids(request, db, user)

    return render(
        request,
        "book_detail.html",
        {
            "book": book,
            "chapters": chapters,
            "in_shelf": in_shelf,
        },
        user=user,
    )


# ---------------------------------------------------------------------------
# 路由 3：阅读页 —— 显示章节正文 + 上一章/下一章导航
# ---------------------------------------------------------------------------
@app.get("/read/{chapter_id}")
def read_chapter(request: Request, chapter_id: int, db: Session = Depends(get_db)):
    user = get_current_user(request, db)

    # 按主键查章节，查不到返回 404
    chapter = db.get(Chapter, chapter_id)
    if chapter is None:
        return render(
            request, "404.html", {"msg": "这个章节不存在"}, user=user, status_code=404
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
    response = render(
        request,
        "read.html",
        {
            "book": book,
            "chapter": chapter,
            "prev_id": prev_id,
            "next_id": next_id,
        },
        user=user,
    )

    # 顺手记下"这本书读到第几章"。
    # 登录用户写数据库，游客写 Cookie —— 这就是本阶段的"双轨存储"。
    record_progress(request, db, user, book.id, chapter.id, response)
    return response


# ---------------------------------------------------------------------------
# 书架与阅读记录：双轨存储（登录 → 数据库，游客 → Cookie）
# ---------------------------------------------------------------------------
# 阶段 15 之前这里只有 Cookie 一套。现在改成"两条腿走路"，为什么？
#
#   游客（没注册）：还是要能收藏、能记进度，否则一进来就要登录，人会跑光。
#                  这类"先让人用起来，再让他注册"的设计叫渐进式注册。
#   登录用户：     数据进数据库，换设备、换浏览器都在，这才是账号的价值。
#
# Cookie 里存什么（游客用）：
#   书架   mini_shelf     = "1.3.5"      点号分隔的书 id
#   进度   mini_progress  = "1-2.3-5"    每项是 书id-章节id，点号分隔
# 注意：Cookie 的值不能包含分号，按规范逗号也不该用，所以用点号和短横线做分隔符。
#
# 两条轨道的写入时机不同，但"读"的逻辑完全一样：
# 下面三个函数（shelf_book_ids / progress_map / record_progress）就是那个统一出口，
# 页面代码只管调用，不用关心数据到底存在哪里。


def shelf_book_ids(request: Request, db: Session, user: User | None) -> list[int]:
    """
    取"当前这个人书架里的书 id 列表"。

    登录了 → 查 shelf_items 表，按收藏先后排序（id 递增 ≈ 收藏顺序）
    没登录 → 解析 Cookie

    两者的返回类型一致，所以调用方（详情页、书架页）不需要 if/else 两套代码。
    """
    if user is None:
        return parse_shelf(request.cookies.get(SHELF_COOKIE, ""))

    rows = (
        db.query(ShelfItem)
        .filter(ShelfItem.user_id == user.id)
        .order_by(ShelfItem.id)
        .all()
    )
    return [row.book_id for row in rows]


def progress_map(request: Request, db: Session, user: User | None) -> dict[int, int]:
    """取"每本书读到第几章"的映射 {书id: 章节id}。登录查库，游客读 Cookie。"""
    if user is None:
        return parse_progress(request.cookies.get(PROGRESS_COOKIE, ""))

    rows = (
        db.query(ReadingProgress)
        .filter(ReadingProgress.user_id == user.id)
        .all()
    )
    return {row.book_id: row.chapter_id for row in rows}


def record_progress(
    request: Request,
    db: Session,
    user: User | None,
    book_id: int,
    chapter_id: int,
    response,
) -> None:
    """
    记录"这本书读到了第几章"，顺便把结果挂到返回的 response 上。

    登录用户：INSERT 或 UPDATE 一行（一个用户一本书只保留一条最新进度）
    游客    ：把整个映射重新编码，写回 Cookie
    """
    if user is None:
        progress = parse_progress(request.cookies.get(PROGRESS_COOKIE, ""))
        # 阶段 18 的一个小细节：先删再插。
        # 字典里"给已有的 key 赋新值"不会改变它的位置，
        # 所以"读完 A 再读 B 又回 A"时，A 仍排在 B 前面，
        # 首页的"继续阅读"就会跳去 B（其实是最近在读的那本）。
        # pop 掉再重新插入，等于把这个键移到末尾 —— 顺序就代表"最近读的"。
        progress.pop(book_id, None)
        progress[book_id] = chapter_id
        _set_cookie(
            response,
            PROGRESS_COOKIE,
            dump_progress(progress),
            secure=_is_https(request),
        )
        return

    row = (
        db.query(ReadingProgress)
        .filter(ReadingProgress.user_id == user.id)
        .filter(ReadingProgress.book_id == book_id)
        .first()
    )
    if row is None:
        db.add(
            ReadingProgress(
                user_id=user.id, book_id=book_id, chapter_id=chapter_id
            )
        )
    else:
        row.chapter_id = chapter_id   # updated_at 由模型里的 onupdate 自动刷新
    db.commit()


# ---------------------------------------------------------------------------
# 阶段 18：继续阅读 —— "最近在读哪本" 与 "读到第几章 / 共几章"
# ---------------------------------------------------------------------------


def recent_reading(
    request: Request, db: Session, user: User | None
) -> tuple[int, int] | None:
    """
    找"最近在读的那本书"，返回 (书id, 章节id)；一条阅读记录都没有则返回 None。

    两种身份两条路，和书架、进度一样是"双轨"：

    登录用户：查 reading_progress 表，按 updated_at 倒序取第一条。
        这张表上有唯一约束 (user_id, book_id) —— 一个用户一本书只有一行，
        每读一个新章节是把 chapter_id UPDATE 掉，所以 updated_at
        天然就是"这本书最后一次阅读的时间"，不需要额外记日志。
        兜底再按 id 倒序，是为了 updated_at 精确到秒、同一秒读两本时也有确定结果。

    游客：取 Cookie 里的最后一项。
        mini_progress 的格式是 "1-2.3-5"，解析出来是一个普通字典，
        Python 3.7 起字典保持插入顺序；而 record_progress 每次写入都是
        "先删再插"，所以最后一项恰好就是最近读的那本（见那个函数里的注释）。
    """
    if user is None:
        pairs = parse_progress(request.cookies.get(PROGRESS_COOKIE, ""))
        if not pairs:
            return None
        return list(pairs.items())[-1]

    row = (
        db.query(ReadingProgress)
        .filter(ReadingProgress.user_id == user.id)
        .order_by(ReadingProgress.updated_at.desc(), ReadingProgress.id.desc())
        .first()
    )
    if row is None:
        return None
    return row.book_id, row.chapter_id


def progress_infos(db: Session, pairs: dict[int, int]) -> dict[int, dict]:
    """
    把 {书id: 章节id} 换算成"带位置信息的进度"：

        {书id: {"chapter_id": 12, "chapter_title": "第三章 …",
                "index": 3, "total": 8, "percent": 38}}

    为什么同时给 index / total / percent？
      index/total 用来在页面上写"3 / 8 章"，给人一种整体的量感；
      percent 是给进度条宽度用的（style="width: 38%"）。
      三个值都能互相算出来，但让模板里做除法最容易出错（除以 0、四舍五入、
      浮点数显示成 12.333333%），所以统一在 Python 里算一次。

    为什么只查三列、不查整行？
      正文 content 可能几十 KB，为了算一个百分比把全站正文读进内存太浪费。
      这就是"只取需要的列"（相当于 SQL 里写 SELECT id, book_id, title）。

    为什么要"先批量查完再在内存里分组"？
      如果在循环里对每本书查一次章节，20 本书就是 21 次查询，这叫 N+1 查询问题。
      一次 WHERE book_id IN (...) 拿回来再自己分组，只需要 1 次。

    排序口径必须和详情页、阅读页一致（都按 sort 升序），
    否则会出现"阅读页还有下一章、按百分比却已经 100%"这种自相矛盾。
    额外用 id 做次序兜底：sort 相同的章节至少顺序是确定的。
    """
    if not pairs:
        return {}

    rows = (
        db.query(Chapter.id, Chapter.book_id, Chapter.title)
        .filter(Chapter.book_id.in_(list(pairs.keys())))
        .order_by(Chapter.book_id, Chapter.sort, Chapter.id)
        .all()
    )

    grouped: dict[int, list] = {}
    for row in rows:
        grouped.setdefault(row.book_id, []).append(row)

    infos: dict[int, dict] = {}
    for book_id, chapters in grouped.items():
        current = pairs.get(book_id)
        total = len(chapters)
        for index, chapter in enumerate(chapters, start=1):
            if chapter.id != current:
                continue
            infos[book_id] = {
                "chapter_id": chapter.id,
                "chapter_title": chapter.title,
                "index": index,
                "total": total,
                # 第 1 章算 1/8 = 13%，不是 0% —— 一开读进度条就该有点东西，
                # 全是 0 会让人怀疑"是不是没记上"
                "percent": round(index * 100 / total),
            }
            break   # 已经找到当前章节，不用再往后扫
        # 扫完都没匹配上 = 这个 chapter_id 不属于这本书（章节被删或数据错乱），
        # infos 里就不放它，调用方按"没有进度"处理即可。
    return infos


@app.post("/shelf/{book_id}")
def add_to_shelf(book_id: int, request: Request, db: Session = Depends(get_db)):
    """把一本书加入书架（登录写库，游客写 Cookie）"""
    user = get_current_user(request, db)

    book = db.get(Book, book_id)
    if book is None:
        return render(
            request, "404.html", {"msg": "这本书不存在"}, user=user, status_code=404
        )

    if user is not None:
        # 已经收藏过就什么都不做。注意这里没有依赖"先查再插"，
        # 因为并发点击时两个请求可能同时通过检查；
        # 真正的兜底是表上的唯一约束（uq_shelf_user_book），下面接住它即可。
        exists = (
            db.query(ShelfItem)
            .filter(ShelfItem.user_id == user.id)
            .filter(ShelfItem.book_id == book_id)
            .first()
        )
        if exists is None:
            db.add(ShelfItem(user_id=user.id, book_id=book_id))
            try:
                db.commit()
            except IntegrityError:
                db.rollback()   # 别人抢先插了同一行，等于已经收藏，忽略即可
        return RedirectResponse(url=f"/book/{book_id}", status_code=303)

    ids = parse_shelf(request.cookies.get(SHELF_COOKIE, ""))

    # 去重：同一本书点两次"加入书架"不该出现两行
    if book_id not in ids:
        ids.append(book_id)

    # 操作完回到详情页，用户能看到按钮变成"已在书架"
    response = RedirectResponse(url=f"/book/{book_id}", status_code=303)
    _set_cookie(response, SHELF_COOKIE, dump_shelf(ids), secure=_is_https(request))
    return response


@app.post("/shelf/{book_id}/remove")
def remove_from_shelf(
    book_id: int, request: Request, db: Session = Depends(get_db)
):
    """把一本书移出书架（登录删库，游客改 Cookie）"""
    user = get_current_user(request, db)

    if user is not None:
        db.query(ShelfItem).filter(ShelfItem.user_id == user.id).filter(
            ShelfItem.book_id == book_id
        ).delete()
        db.commit()
        return RedirectResponse(url="/shelf", status_code=303)

    ids = parse_shelf(request.cookies.get(SHELF_COOKIE, ""))
    ids = [i for i in ids if i != book_id]

    response = RedirectResponse(url="/shelf", status_code=303)
    _set_cookie(response, SHELF_COOKIE, dump_shelf(ids), secure=_is_https(request))
    return response


@app.get("/shelf")
def shelf(request: Request, db: Session = Depends(get_db)):
    """我的书架：列出收藏的书 + 上次读到哪一章"""
    user = get_current_user(request, db)
    ids = shelf_book_ids(request, db, user)
    progress = progress_map(request, db, user)

    entries = []
    if ids:
        # 一次查出所有收藏的书，避免循环里查库（N+1 查询问题）
        books = db.query(Book).filter(Book.id.in_(ids)).all()
        by_id = {b.id: b for b in books}

        # 阶段 18：一次性把"每本书读到第几章、共几章、百分比"全算出来。
        # 只把确实有进度的书传进去（progress 里可能有本书已被删掉的残留记录）。
        infos = progress_infos(
            db, {book_id: progress[book_id] for book_id in ids if book_id in progress}
        )

        for book_id in ids:
            book = by_id.get(book_id)
            if book is None:
                continue  # 书已被删除，但收藏记录还在，直接跳过，不报错

            # info 可能是 None，两种原因：从没读过、或者进度指向的章节
            # 已经不属于这本书（章节被后台删掉、换了书 id 等脏数据）。
            # 这两种情况在页面上都显示"还没开始读"，不会报错。
            entries.append({"book": book, "info": infos.get(book_id)})

    return render(
        request,
        "shelf.html",
        {"entries": entries, "count": len(entries)},
        user=user,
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
    return render(
        request, "admin.html", {"books": books}, user=get_current_user(request, db)
    )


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
    user = get_current_user(request, db)
    book = db.get(Book, book_id)
    if book is None:
        return render(
            request, "404.html", {"msg": "这本书不存在"}, user=user, status_code=404
        )
    return render(request, "admin_book_edit.html", {"book": book}, user=user)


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
        return render(
            request,
            "404.html",
            {"msg": "这本书不存在"},
            user=get_current_user(request, db),
            status_code=404,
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
        return render(
            request,
            "404.html",
            {"msg": "这本书不存在"},
            user=get_current_user(request, db),
            status_code=404,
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
        return render(
            request,
            "404.html",
            {"msg": "这个章节不存在"},
            user=get_current_user(request, db),
            status_code=404,
        )
    return render(
        request,
        "admin_chapter_edit.html",
        {"chapter": chapter, "book": chapter.book},
        user=get_current_user(request, db),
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
        return render(
            request,
            "404.html",
            {"msg": "这个章节不存在"},
            user=get_current_user(request, db),
            status_code=404,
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
        return render(
            request,
            "404.html",
            {"msg": "这个章节不存在"},
            user=get_current_user(request, db),
            status_code=404,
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
        return render(
            request,
            "404.html",
            {"msg": "这本书不存在"},
            user=get_current_user(request, db),
            status_code=404,
        )

    chapters = (
        db.query(Chapter)
        .filter(Chapter.book_id == book_id)
        .order_by(Chapter.sort)
        .all()
    )
    return render(
        request,
        "admin_chapters.html",
        {"book": book, "chapters": chapters},
        user=get_current_user(request, db),
    )


@app.get("/admin/book/{book_id}/chapter")
def admin_chapter_form(request: Request, book_id: int, db: Session = Depends(get_db)):
    """显示"给某本书新增章节"的表单"""
    book = db.get(Book, book_id)
    if book is None:
        return render(
            request,
            "404.html",
            {"msg": "这本书不存在"},
            user=get_current_user(request, db),
            status_code=404,
        )
    return render(
        request, "admin_chapter.html", {"book": book}, user=get_current_user(request, db)
    )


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

    # 本地监听端口。为什么默认是 8010 而不是常见的 8000？
    #   本机 8000 留给了 casehub（接口自动化练习平台，日常主项目）。
    #   两个项目都能随时起，互不抢端口，省得每次先想"现在谁占着 8000"。
    # 想临时换端口不用改代码，设环境变量即可：$env:PORT = "8020"; python main.py
    # 注意：服务器上不是跑 `python main.py`，而是 `uvicorn main:app --port 8000`
    # （见 deploy/supervisord.conf），命令行参数优先，所以这个默认值不影响部署。
    PORT = int(os.environ.get("PORT", "8010"))

    # uvicorn.run 参数说明：
    #   "main:app"        第一个参数是"模块名:应用变量名"，
    #                     等价于告诉 uvicorn "去 main.py 里找名叫 app 的对象"
    #   host="127.0.0.1"  只允许本机访问；想局域网访问改成 "0.0.0.0"
    #   port=PORT         监听端口，来自上面的 PORT（默认 8010）
    #   reload=True       代码一改就自动重启（开发期很方便，生产环境要关掉）
    uvicorn.run("main:app", host="127.0.0.1", port=PORT, reload=True)
