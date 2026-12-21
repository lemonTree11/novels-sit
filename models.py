"""
models.py —— 数据层，整个项目的地基

职责：
1. 创建数据库连接（SQLite 单文件数据库 novel.db）
2. 定义表结构：Book（书）和 Chapter（章节），两者是一对多关系
3. 提供 get_db()，作为 FastAPI 的依赖，给每个请求发一个数据库会话
4. 首次导入时自动建表（Base.metadata.create_all）

说明：create_all 只会新建缺失的表，**不会给已有表加字段**。
      所以本项目的表结构改动，都配了一个迁移脚本（如 migrate_add_cover.py），
      用 ALTER TABLE 给老数据库补字段，不需要删库重来。
      正式项目会用 Alembic 统一管理迁移版本。
"""

from pathlib import Path

from sqlalchemy import create_engine, Column, Integer, String, Text, ForeignKey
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
# 建表
# ---------------------------------------------------------------------------
# 根据上面定义的两个类，在数据库里创建对应的表。
# create_all 是"检查式创建"：表已存在就跳过，不会删数据，所以可以放心重复执行。
# 注意：它只会新建缺失的表，不会修改已存在表的字段结构。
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
