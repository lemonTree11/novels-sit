# mini读书

一个用来练习 Python 后端技术栈的阅读站点练手项目：FastAPI + SQLAlchemy + Jinja2 + SQLite。

## 已实现

- 首页：书籍列表，支持**关键字搜索**（书名/作者，忽略大小写）与**分页**
- 详情页：简介 + 章节目录
- 阅读页：章节正文 + 上一章 / 下一章
- 阅读体验：字号调节（14~28px）、四种背景主题（白/米黄/护眼/夜间），选择用 localStorage 记住
- 书架与阅读记录：加入/移出书架、自动记录读到哪一章并"继续阅读"，基于 Cookie，无需登录
- 后台管理：新增书籍、新增章节（表单提交 + PRG 重定向 + 章节序号自动递增）
- 书或章节不存在时返回友好 404 页面

## 本地运行

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install fastapi uvicorn sqlalchemy jinja2 python-multipart

python init_data.py   # 插入测试数据，只需执行一次
python main.py        # 启动服务
```

打开 <http://127.0.0.1:8000/>，接口文档在 <http://127.0.0.1:8000/docs>，后台管理在 <http://127.0.0.1:8000/admin>。

搜索：<http://127.0.0.1:8000/?q=测试>　分页：<http://127.0.0.1:8000/?page=2>

## 测试

```powershell
pip install pytest httpx httpx2
python -m pytest -v
```

65 条接口用例，覆盖正常场景、首末章导航边界、404 / 422 异常、后台表单提交与数据联动、搜索命中与未命中、分页偏移与页码越界、阅读设置页面契约、书架 Cookie 流程与脏数据容错。测试使用内存数据库，不会改动本地的 `novel.db`。

## 更多

项目进度、代码结构、知识点和踩坑记录见 [学习文档.md](学习文档.md)。

> 内容仅用于个人学习，请勿抓取或传播受版权保护的作品。
