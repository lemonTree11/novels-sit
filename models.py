"""
models.py —— 数据层，整个项目的地基

职责：
1. 创建数据库连接（SQLite 单文件数据库 novel.db）
2. 定义表结构：
     Book（书）、Chapter（章节）             —— 内容，一对多
     User（账号）、ShelfItem（书架）          —— 用户体系（阶段 15 新增）
     ReadingProgress（阅读进度）            —— 阶段 15
     LoginThrottle（登录失败计数）           —— 登录限流，阶段 16
     PasswordReset（找回密码令牌）           —— 阶段 17
3. 提供 get_db()，作为 FastAPI 的依赖，给每个请求发一个数据库会话
4. 首次导入时自动建表（Base.metadata.create_all）

说明：create_all 只会新建缺失的表，**不会给已有表加字段**。
      所以本项目的表结构改动，都配了一个迁移脚本（如 migrate_add_cover.py），
      用 ALTER TABLE 给老数据库补字段，不需要删库重来。
      正式项目会用 Alembic 统一管理迁移版本。
"""

from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import (
    create_engine,
    Column,
    Integer,
    String,
    Text,
    ForeignKey,
    DateTime,
    UniqueConstraint,
)
from sqlalchemy.orm import declarative_base, sessionmaker, relationship

# ---------------------------------------------------------------------------
# 数据库路径
# ---------------------------------------------------------------------------
# 同样用"以脚本自身位置为基准"的绝对路径写法。
# 如果写成 "sqlite:///./novel.db"（相对路径），
# 那么从不同目录启动程序时，会在不同位置生成不同的 novel.db，
# 出现"数据莫名其妙不见了"的假象。
BASE_DIR = Path(__file__).resolve().parent

# SQLAlchemy 连接字符串格式：方言+驱动:///数据库文件路径
# sqlite:/// 后面跟绝对路径，as_posix() 把 Windows 的反斜杠转成斜杠
# 结果类似：sqlite:///D:/PythonProject/novels-site/novel.db
SQLALCHEMY_DATABASE_URL = f"sqlite:///{(BASE_DIR / 'novel.db').as_posix()}"

# engine 是"数据库引擎"，可以理解为连接池，程序全局只创建一次
# connect_args={"check_same_thread": False} 是 SQLite 的专用参数：
#   SQLite 默认禁止一个连接被多个线程使用，而 FastAPI 是多线程处理请求的，
#   所以必须关掉这个检查，否则会报 "SQLite objects created in a thread..."
engine = create_engine(
    SQLALCHEMY_DATABASE_URL, connect_args={"check_same_thread": False}
)

# SessionLocal 是"会话工厂"。
# 调用 SessionLocal() 就会得到一个数据库会话（Session），
# 增删改查都要通过会话来执行；会话用完后必须 close() 释放。
# autocommit=False：需要手动 commit()，更可控
# autoflush=False ：查询前不自动把未提交的改动刷到数据库
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# declarative_base() 返回一个基类，所有表模型都要继承它，
# SQLAlchemy 通过它收集所有模型类，才能知道有哪些表。
Base = declarative_base()


# ---------------------------------------------------------------------------
# 时间工具
# ---------------------------------------------------------------------------
def utcnow() -> datetime:
    """
    取"当前 UTC 时间"，并且去掉时区信息（naive datetime）。

    为什么不用 datetime.utcnow()？
      Python 3.12 起它被标记为已弃用，会持续告警。
    为什么不用带时区的（aware）时间？
      SQLite 没有真正的时区类型，本项目的表都是 DateTime（不带时区），
      存 aware 对象时 SQLAlchemy 会报警告。统一存 UTC 的 naive 时间最省心，
      展示时再按需加 8 小时转北京时间。
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# 表 1：books（书）
# ---------------------------------------------------------------------------
class Book(Base):
    """一本书：一本书记录一条数据，下面可以挂很多章节"""

    __tablename__ = "books"   # 数据库中真实的表名

    # primary_key=True 主键；index=True 建索引，查询更快
    # Integer 自增主键在 SQLite 里插入时不用自己赋值
    id = Column(Integer, primary_key=True, index=True)

    # 书名：建索引是因为后面做"搜索书名""按书名排序"会很频繁
    title = Column(String, index=True)

    # 作者、简介：String 适合短文本，Text 适合长文本（简介可能比较长）
    author = Column(String)
    intro = Column(Text)

    # 封面图：存的是"能在浏览器里直接访问的路径"，例如 /static/covers/ab12cd.jpg
    # 为什么存路径而不是存图片本身？
    #   图片是二进制大文件，存进数据库会让备份、查询都变慢；
    #   业界常规做法是"文件放磁盘/对象存储，数据库只记地址"。
    # 允许为空（nullable）：绝大多数书一开始都没有封面，
    #   模板里用 {% if b.cover %} 判断，没有就显示"书名首字"的色块占位。
    cover = Column(String, nullable=True)

    # 一对多关系声明（这句不产生数据库字段，只影响 Python 层怎么访问）：
    # 有了它，就可以写 book.chapters 直接拿到这本书的所有章节对象列表，
    # 不需要自己写 SELECT ... WHERE book_id = ?
    # back_populates="book" 表示和 Chapter.book 这个属性互相指向
    chapters = relationship("Chapter", back_populates="book")


# ---------------------------------------------------------------------------
# 表 2：chapters（章节）
# ---------------------------------------------------------------------------
class Chapter(Base):
    """一个章节：必须属于某本书（靠 book_id 记录归属）"""

    __tablename__ = "chapters"

    id = Column(Integer, primary_key=True, index=True)

    # 外键：指向 books 表的 id 字段，这是数据库层面保证"章节一定属于某本书"
    book_id = Column(Integer, ForeignKey("books.id"))

    title = Column(String)     # 章节名，例如"第一章 初入江湖"
    content = Column(Text)     # 章节正文

    # 排序号：决定章节在前端目录里的先后顺序
    # 不直接用 id 排序，是因为将来可能插入章节、调整顺序，
    # 有了独立的 sort 字段就能自由控制显示顺序
    sort = Column(Integer, default=0)

    # 反向关系：chapter.book 直接拿到所属的书对象
    book = relationship("Book", back_populates="chapters")


# ---------------------------------------------------------------------------
# 表 3：users（用户账号）
# ---------------------------------------------------------------------------
class User(Base):
    """
    一个注册用户。

    这里最要紧的一件事：**数据库里绝不存明文密码**。
    存的是 password_hash，形如：

        pbkdf2_sha256$260000$3f2a9c...（32 字节盐的十六进制）$8d1e...(32 字节摘要)

    为什么不能存明文？因为数据库一旦泄漏（备份文件被下载、SQL 注入、
    运维误操作），所有人的密码就直接暴露了。而用户往往在几十个网站用同一个密码，
    一次泄漏等于全部沦陷。

    为什么不用 md5 / sha256 直接把密码算一遍？
    因为这两者算得太快，一张显卡每秒能试几十亿次，"123456"这种密码
    几秒钟就被穷举出来。所以要用"故意算得慢"的算法：
    本项目用标准库自带的 PBKDF2-HMAC-SHA256，迭代 26 万次，
    单次校验约 0.1 秒——用户感觉不到，但暴力破解的成本被放大了 26 万倍。
    （真实项目更常用 bcrypt / argon2，思路一致，都是"慢哈希 + 每个用户独立盐"）
    """

    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)

    # unique=True 在数据库层面保证用户名不重复：
    # 就算两个请求同时注册同一个名字，数据库也会拒绝第二条（抛 IntegrityError），
    # 这比"先 SELECT 查一下再 INSERT"可靠得多——后者在并发下会漏。
    username = Column(String(32), unique=True, index=True, nullable=False)

    # 长度给 200：pbkdf2_sha256$260000$<64 位盐>$<64 位摘要> 约 110 字符，留足余量
    password_hash = Column(String(200), nullable=False)

    # 阶段 17：邮箱，用来收"找回密码"的链接。
    # 为什么可空？注册时不强制填（很多人只想随便注册一个看书的号），
    # 没填的账号就享受不到自助找回，只能找站长重置——这是明确的取舍，不是遗漏。
    # 为什么不做 unique？找回密码是按"用户名"查账号的，邮箱只用来发信，
    # 不和身份绑定，就不会出现"邮箱重复导致注册失败"这种体验损失。
    # （真实产品往往要"邮箱唯一 + 发验证邮件确认"，本项目不做验证，写在文档里）
    email = Column(String(120), nullable=True)

    # default 用的是"函数对象"utcnow，不是 utcnow() 的结果。
    # 写成后者的话，模块导入时就把时间算死了，所有用户的时间戳都会一样。
    created_at = Column(DateTime, default=utcnow)

    # 一对多：user.shelf_items 直接拿到这个用户的所有收藏
    # cascade="all, delete-orphan"：删用户时，他的收藏和进度一起删掉。
    # 不加这句，删完用户会在 shelf_items 里留下一堆 user_id 指向空号的垃圾行。
    shelf_items = relationship(
        "ShelfItem", back_populates="user", cascade="all, delete-orphan"
    )
    progresses = relationship(
        "ReadingProgress", back_populates="user", cascade="all, delete-orphan"
    )
    # 阶段 17：找回密码令牌。删账号时令牌一起清，
    # 否则会留下"指向不存在用户"的令牌，谁也说不清它还能不能用来改密码。
    resets = relationship(
        "PasswordReset", back_populates="user", cascade="all, delete-orphan"
    )


# ---------------------------------------------------------------------------
# 表 4：shelf_items（书架：谁收藏了哪本书）
# ---------------------------------------------------------------------------
class ShelfItem(Base):
    """
    一条记录 = "某个用户收藏了某本书"。

    为什么不用 User 表里存一个字符串 "1.3.5"（像 Cookie 那样）？
      1. 字符串没法做关联查询，想按"收藏时间倒序"排都做不到
      2. 长度有上限，收藏 500 本书就撑爆了
      3. 删除一本书时，得把每个用户的字符串都改一遍，非常容易漏
    关系表是标准做法：一行一个关系，增删都只是插/删一行。
    """

    __tablename__ = "shelf_items"

    # 联合唯一约束：同一个用户不能重复收藏同一本书。
    # 这是"业务规则写进数据库"，比在代码里 if 判断更靠得住——
    # 用户连点两下、两个标签页同时提交，数据库都能挡住。
    __table_args__ = (
        UniqueConstraint("user_id", "book_id", name="uq_shelf_user_book"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    book_id = Column(Integer, ForeignKey("books.id"), index=True, nullable=False)
    created_at = Column(DateTime, default=utcnow)

    user = relationship("User", back_populates="shelf_items")
    book = relationship("Book")


# ---------------------------------------------------------------------------
# 表 5：reading_progress（阅读进度：谁把哪本书读到了第几章）
# ---------------------------------------------------------------------------
class ReadingProgress(Base):
    """
    一条记录 = "某个用户在某本书上，最后读到的是哪一章"。

    一本书只保留一条（不是每章一条流水），因为书架只需要展示"继续阅读"。
    真要记录"读了哪些章"是另一张表的事（阅读历史），本阶段不做。
    """

    __tablename__ = "reading_progress"
    __table_args__ = (
        UniqueConstraint("user_id", "book_id", name="uq_progress_user_book"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    book_id = Column(Integer, ForeignKey("books.id"), index=True, nullable=False)

    # 注意：这里没给 chapter_id 加 ForeignKey。
    # 章节可能被后台删掉，如果加了外键，删章节时要么报错、要么得级联删进度；
    # 我们更希望"章节没了，进度这条记录留在那儿，展示时跳过"。
    # 代价是可能出现指向已删除章节的脏数据，所以读取时必须自己校验（见 main.py）。
    chapter_id = Column(Integer, nullable=False)

    # onupdate：每次 UPDATE 自动刷新时间。想以后做"最近在读"排序就靠它
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    user = relationship("User", back_populates="progresses")
    book = relationship("Book")


# ---------------------------------------------------------------------------
# 表 6：login_throttles（登录失败计数，阶段 16）
# ---------------------------------------------------------------------------
class LoginThrottle(Base):
    """
    记录"某个 key 最近失败了几次"，用来锁住暴力破解。

    key 长什么样？两种维度分开记，各有各的用处：

        login-ip:203.0.113.5      同一台机器对 /login 的失败
        login-user:alice          同一个账号被尝试的次数（不限来源 IP）
        admin-ip:203.0.113.5      同一台机器对后台口令的失败

    为什么不用内存里的字典？
      1. 进程一重启就清零，攻击者只要等到你发版就又能试
      2. 将来上多 worker / 多实例，每个进程各记一份，5 次变成 5×N 次
    存数据库的代价是每次登录多一次读写，对登录这种低频操作完全可以接受。
    """

    __tablename__ = "login_throttles"

    id = Column(Integer, primary_key=True, index=True)

    # unique + index：一个 key 只允许一行，靠数据库兜住并发
    key = Column(String(120), unique=True, index=True, nullable=False)

    # 当前窗口内失败了几次
    fail_count = Column(Integer, default=0, nullable=False)

    # 本轮计数的起点。超过窗口（15 分钟）就重新开始计数，
    # 否则"三个月前失败过 4 次"会和"今天失败 1 次"叠加，等于永久锁死。
    window_start = Column(DateTime, default=utcnow, nullable=False)

    # 锁定到期时间。为空表示没锁。
    locked_until = Column(DateTime, nullable=True)


# ---------------------------------------------------------------------------
# 表 7：password_resets（找回密码令牌，阶段 17）
# ---------------------------------------------------------------------------
class PasswordReset(Base):
    """
    一条记录 = "某个用户申请过一次重置密码，发出去的那个链接"。

    这张表解决一个核心问题：**找回密码凭什么证明"你就是本人"？**
      - 不能靠用户名 —— 谁都知道别人的用户名
      - 不能靠密保问题 —— 生日、宠物名早就被社交网络卖了
      - 只能靠"只有本人才收得到的东西" → 邮箱里的一次性链接

    四个关键字段的用意：
      token   随机串（`secrets.token_urlsafe`），等于一次性的临时通行证。
              为什么要随机而不是用户 id 加密？因为随机串猜不出来，
              而且**没有规律**：看到 A 的令牌推测不出 B 的令牌。
      expires_at  到期时间（30 分钟）。链接会留在邮箱里很久，
              万一邮箱被日后攻破，过期令牌也不再有价值。
      used_at     用过就作废（一次性）。同一个链接不能改两次密码，
              否则邮箱里那封旧邮件永久有效。
      user_id 谁申请的。注意它和 Token 之间是"多对一"：
              同一个人可以申请多次，但**每次申请都作废旧的那些**（见 main.py）。

    安全上还有两个必须做的事（都在 main.py 里）：
      1. 令牌只存"随机串本身"，但永远只能通过 HTTPS 传输 —— 明文链路会被抓包
      2. 改密码成功后，该用户所有未使用的令牌一律作废
    """

    __tablename__ = "password_resets"

    id = Column(Integer, primary_key=True, index=True)

    # unique + index：令牌必须全局唯一，且查询极频繁（每次点链接都查一次）
    # 43 个字符左右（32 字节 base64url），给 64 位余量
    token = Column(String(64), unique=True, index=True, nullable=False)

    user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)

    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)   # 为空表示"还没用过"
    created_at = Column(DateTime, default=utcnow)

    user = relationship("User", back_populates="resets")


# ---------------------------------------------------------------------------
# 建表
# ---------------------------------------------------------------------------
# 根据上面定义的七个类，在数据库里创建对应的表。
# create_all 是"检查式创建"：表已存在就跳过，不会删数据，所以可以放心重复执行。
# 注意：
#   1. 它只会新建缺失的表 —— 所以给老库加"新表"（如 users / shelf_items）
#      不用写迁移脚本，重启一次程序就建好了；
#   2. 但它**不会给已存在的表加字段** —— 给 books 加 cover 那种改动
#      必须自己写 ALTER TABLE（见 migrate_add_cover.py）。
Base.metadata.create_all(bind=engine)


# ---------------------------------------------------------------------------
# 数据库会话依赖
# ---------------------------------------------------------------------------
def get_db():
    """
    给每个请求提供一个数据库会话。

    yield 之前：准备资源（创建会话）
    yield 之后：请求结束后的清理工作（关闭会话）

    FastAPI 的 Depends(get_db) 会自动调用这个函数，
    并且保证不管请求成功还是抛异常，finally 里的 close() 都会执行，
    不会出现"连接忘了关"导致连接泄漏的问题。
    """
    db = SessionLocal()
    try:
        yield db          # 把会话交给路由函数使用
    finally:
        db.close()        # 请求处理完一定关闭，释放资源
