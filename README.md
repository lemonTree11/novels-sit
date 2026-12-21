# mini读书

一个用来练习 Python 后端技术栈的阅读站点练手项目：FastAPI + SQLAlchemy + Jinja2 + SQLite。

## 已实现

- 首页：书籍列表，支持**关键字搜索**（书名/作者，忽略大小写）与**分页**
- 详情页：简介 + 章节目录
- 阅读页：章节正文 + 上一章 / 下一章
- 阅读体验：字号调节（14~28px）、四种背景主题（白/米黄/护眼/夜间），选择用 localStorage 记住
- 书架与阅读记录：加入/移出书架、自动记录读到哪一章并"继续阅读"，基于 Cookie，无需登录
- 后台管理：书籍与章节的**增 / 删 / 改**（表单提交 + PRG 重定向 + 章节序号自动递增，删除书籍时级联清理章节与图片文件）
- 封面图：后台上传（jpg/png/webp/gif，≤2MB，uuid 重命名防覆盖），换图自动清理旧文件，没有封面时显示书名首字占位块
- 书或章节不存在时返回友好 404 页面
- 自动化测试：92 条接口用例 + 11 条 Playwright 端到端用例

## 本地运行

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install fastapi uvicorn sqlalchemy jinja2 python-multipart

python init_data.py        # 插入测试数据，只需执行一次
python migrate_add_cover.py # 如果你的库是早期版本建的（没有 cover 字段），跑一次；新库无需执行
python main.py             # 启动服务
```

打开 <http://127.0.0.1:8000/>，接口文档在 <http://127.0.0.1:8000/docs>，后台管理在 <http://127.0.0.1:8000/admin>。

搜索：<http://127.0.0.1:8000/?q=测试>　分页：<http://127.0.0.1:8000/?page=2>

## 测试

```powershell
pip install pytest httpx httpx2 playwright==1.65.2
python -m playwright install chromium   # 首次跑端到端用例前执行一次

python -m pytest -m "not e2e"   # 只跑接口用例，约 2 秒
python -m pytest -m e2e         # 只跑端到端用例，约 15 秒
python -m pytest                # 全部 74 条
```

- **92 条接口用例**（`pytest` + `TestClient`）：覆盖正常场景、首末章导航边界、404 / 422 / 400 异常、后台表单提交与数据联动、编辑与级联删除、封面上传（非法格式 / 超 2MB / 换图清理旧文件）、搜索命中与未命中、分页偏移与页码越界、阅读设置页面契约、书架 Cookie 流程与脏数据容错。使用内存数据库，不会改动本地的 `novel.db`。
- **11 条端到端用例**（`pytest` + `Playwright`）：真开 Chromium 浏览器，覆盖「首页→详情→阅读」核心旅程、下一章跳转、字号调节、夜间主题、刷新后设置保留（localStorage）、加入书架并刷新仍在、书架显示阅读进度、搜索流程、后台编辑书名、confirm 弹窗删除。用例会自建临时服务（动态空闲端口 + 临时数据库 + 后台线程），不依赖手动启动的 8000 端口。

> `playwright` 版本锁在 `1.65.2`，它对应的浏览器内核是 `chromium-1255`。换版本会报 `Executable doesn't exist`，需重新执行 `playwright install chromium`。

## 更多

项目进度、代码结构、知识点和踩坑记录见 [学习文档.md](学习文档.md)。

> 内容仅用于个人学习，请勿抓取或传播受版权保护的作品。
