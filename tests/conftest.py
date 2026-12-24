"""
conftest.py —— pytest 的公共夹具（fixture）配置文件

pytest 会自动加载这个文件，里面的 fixture 可以被 tests 目录下所有用例使用，
不需要 import。

本文件解决两个问题：
1. 测试数据从哪来 —— 用一份"内存数据库"，不碰你真实的 novel.db
2. 测试怎么发请求 —— 用 FastAPI 官方测试客户端 TestClient，不用真的启动 8000 端口

关于后台鉴权：
   client       —— 已登录管理员（自动带凭证 Cookie），大部分用例用它
   client_anon  —— 未登录的陌生人，用来验证"没登录进不去后台"

核心技巧：依赖覆盖（dependency_overrides）
   main.py 里每个路由都写了 db: Session = Depends(get_db)，
   正常情况下 get_db 会连真实数据库。
   测试时把 get_db 替换成"连内存数据库"的版本，
   路由代码一行都不用改，这就叫依赖注入的好处。
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models
from main import app
from models import Base, Book, Chapter
import main


@pytest.fixture()
def db_session_factory():
    """
    准备一套"全新"的测试数据库，并在里面插入固定数据。

    scope 是默认的 function：每条用例都重新建库、重新插数据。
    为什么不用 session 级别共用一个库？
      因为后台管理用例会"新增书籍/章节"，
      如果全测试共用一个库，前一条用例插入的数据会残留下来影响后面的用例
      （比如断言"共 1 本书"就会失败）。
      每条用例一套干净数据，是自动化测试里最重要的原则：用例之间必须互不影响。

    几个关键点：
    - "sqlite://"（没有路径）表示纯内存数据库，进程结束就没了，不会留下垃圾文件
    - StaticPool：让所有线程共用同一个内存数据库连接。
      内存数据库默认每个连接都是一份独立的空库，不共用的话会查不到数据
    - check_same_thread=False：TestClient 在别的线程里跑请求，必须关掉这个检查
    """
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    # 按 models.py 里定义的结构建表
    Base.metadata.create_all(engine)

    # 创建会话工厂，和 models.py 里的 SessionLocal 用法一致
    TestingSessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    # ------------------- 插入固定的测试数据 -------------------
    # 固定 id 是为了让用例里可以直接写 /book/1、/read/2，
    # 不用先查一遍 id 是多少（测试数据可控，是自动化测试的基本原则）
    db = TestingSessionLocal()
    db.add(Book(id=1, title="测试书籍", author="测试作者", intro="这是测试用的简介"))
    db.add_all(
        [
            Chapter(id=1, book_id=1, title="第一章", content="第一章的正文内容", sort=1),
            Chapter(id=2, book_id=1, title="第二章", content="第二章的正文内容", sort=2),
        ]
    )
    db.commit()
    db.close()

    yield TestingSessionLocal  # 把会话工厂交给后面的 client 夹具使用

    # 用例结束后释放数据库连接（内存库随之销毁）
    engine.dispose()


@pytest.fixture()
def _client_factory(db_session_factory):
    """
    内部夹具：返回"创建测试客户端"的函数，供下面两个 client 复用。

    为什么抽出这一层？
      带登录凭证的 client 和未登录的 client 除了一个 Cookie 之外完全一样，
      复制两份代码将来改一处忘一处。抽成工厂，两边都调用它。
    """

    def override_get_db():
        db = db_session_factory()
        try:
            yield db
        finally:
            db.close()

    # 注意：这里必须用 models.get_db 这个"原函数对象"作为 key，
    # 因为 main.py 里 Depends(get_db) 用的就是它
    app.dependency_overrides[models.get_db] = override_get_db

    def make(
        as_admin: bool = True,
        base_url: str = "http://testserver",
        client_ip: str | None = None,
    ):
        # base_url 决定 request.url.scheme：
        #   传 "https://testserver" 就等价于"用户是从 HTTPS 进来的"，
        #   用来验证 Cookie 的 Secure 标记有没有正确加上（见 test_https_cookie.py）
        #
        # client_ip 决定 request.client.host：
        #   阶段 16 的登录限流按 IP 计数，测试里要靠它模拟"不同机器"。
        #   不传就用 TestClient 的默认值 "testclient"。
        kwargs = {"base_url": base_url}
        if client_ip:
            kwargs["client"] = (client_ip, 50000)

        test_client = TestClient(app, **kwargs)
        if as_admin:
            # 直接塞一个合法的管理员凭证 Cookie，跳过"输密码"这一步。
            # 这样既有的 41 条后台用例一行都不用改，
            # 而"登录流程本身"由 test_admin_auth.py 单独覆盖。
            test_client.cookies.set(main.ADMIN_COOKIE, main.admin_token())
        return test_client

    yield make

    app.dependency_overrides.clear()


@pytest.fixture()
def client(_client_factory):
    """
    已登录管理员的测试客户端 —— 大多数用例用这个。

    它带的 Cookie 等价于"管理员刚刚输对了口令"。
    如果你要测"没登录会被拦住"，请用 client_anon。
    """
    test_client = _client_factory(as_admin=True)
    with test_client:
        yield test_client


@pytest.fixture()
def client_anon(_client_factory):
    """
    未登录的测试客户端（没有任何凭证 Cookie）。

    后台加了鉴权之后，必须有这样一个"陌生人视角"的客户端，
    才能验证"未登录 → 被拦到登录页"这条路径。
    """
    test_client = _client_factory(as_admin=False)
    with test_client:
        yield test_client


@pytest.fixture()
def client_https(_client_factory):
    """
    "走 HTTPS"的测试客户端 —— 用来验证 Secure Cookie。

    TestClient 并不会真的建立 TLS 连接，它只是把请求的 scheme 标成 https。
    对我们的代码来说这就够了：_is_https() 判断的正是 scheme / X-Forwarded-Proto，
    不需要真证书也能覆盖这段逻辑。
    """
    test_client = _client_factory(as_admin=False, base_url="https://testserver")
    with test_client:
        yield test_client
