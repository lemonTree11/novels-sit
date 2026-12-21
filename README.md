# mini读书

一个用来练习 Python 后端技术栈的阅读站点练手项目：FastAPI + SQLAlchemy + Jinja2 + SQLite。

## 已实现

- 首页：书籍列表
- 详情页：简介 + 章节目录
- 阅读页：章节正文 + 上一章 / 下一章
- 书或章节不存在时返回友好 404 页面

## 本地运行

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install fastapi uvicorn sqlalchemy jinja2

python init_data.py   # 插入测试数据，只需执行一次
python main.py        # 启动服务
```

打开 <http://127.0.0.1:8000/>，接口文档在 <http://127.0.0.1:8000/docs>。

## 更多

项目进度、代码结构、知识点和踩坑记录见 [学习文档.md](学习文档.md)。

> 内容仅用于个人学习，请勿抓取或传播受版权保护的作品。
