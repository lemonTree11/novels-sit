# mini读书

[![tests](https://github.com/lemonTree11/novels-sit/actions/workflows/tests.yml/badge.svg)](https://github.com/lemonTree11/novels-sit/actions/workflows/tests.yml)

一个用来练习 Python 后端技术栈的阅读站点练手项目：FastAPI + SQLAlchemy + Jinja2 + SQLite。

## 已实现

- 首页：书籍列表，支持**关键字搜索**（书名/作者，忽略大小写）与**分页**
- 详情页：简介 + 章节目录
- 阅读页：章节正文 + 上一章 / 下一章
- 阅读体验：字号调节（14~28px）、四种背景主题（白/米黄/护眼/夜间），选择用 localStorage 记住
- 书架与阅读记录：加入/移出书架、自动记录读到哪一章并"继续阅读"；**游客存 Cookie，登录后存数据库**（换设备不丢）
- 读者账号：注册 / 登录 / 登出，密码用 **PBKDF2-HMAC-SHA256（26 万次迭代 + 每用户随机盐）** 哈希，会话 Cookie 带 **HMAC 签名**防篡改；登录时自动把游客的收藏与进度迁进账号（只增不覆盖）
- 后台管理：书籍与章节的**增 / 删 / 改**（表单提交 + PRG 重定向 + 章节序号自动递增，删除书籍时级联清理章节与图片文件）
- 封面图：后台上传（jpg/png/webp/gif，≤2MB，uuid 重命名防覆盖），换图自动清理旧文件，没有封面时显示书名首字占位块
- 后台口令保护：未登录访问 `/admin` 一律跳登录页（中间件按路径前缀默认拒绝），凭证用 HMAC 摘要而非明文密码
- 书或章节不存在时返回友好 404 页面
- 登录限流：按 IP（5 次）与用户名（20 次）双维度计数，15 分钟窗口，命中返回 **429 + Retry-After**，成功后清零；计数存库，重启不失忆
- 继续阅读：首页顶部展示「最近在读」的书与章节（`第 N / M 章 · 百分比`），一键回到上次读的地方；书架每本书都有进度条
- 改密码：登录后凭旧密码换成新密码；会话签名掺了"密码指纹"，**改完密码其它设备立即掉线**，当前设备自动续期
- 找回密码：一次性令牌链接（30 分钟过期、用过即废、新申请作废旧链接），找回接口返回统一文案**防账号枚举**并做频率限制；发信可插拔（配 `SMTP_HOST` 真发邮件，没配则写日志 + 调试开关直显）
- 自动化测试：201 条接口用例 + 14 条 Playwright 端到端用例（全部在内存/临时库上跑，不动 `novel.db`）
- 持续集成：GitHub Actions 每次 push 自动跑两个 job（接口用例 / 端到端用例），失败时上传 Playwright 现场
- 可部署：`requirements.txt` 锁依赖 + `deploy/deploy.sh` 一键部署 + Nginx 反向代理 + systemd / supervisord 进程守护
- 可上 HTTPS：`deploy/enable-https.sh` 一条命令签 Let's Encrypt 证书，HTTP 全量 301 跳转、HSTS 与安全头，**Cookie 按协议自动加 Secure**
- 界面：主题「纸感书房」——纸色底 + 衬线标题 + 单一墨绿强调色，列表式首页；颜色/字号/间距全部收进 CSS 设计令牌，四种阅读主题只覆盖变量（`static/style.css` 开头有完整的设计规划注释）

## 本地运行

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

python init_data.py        # 插入测试数据，只需执行一次
python migrate_add_cover.py # 如果你的库是早期版本建的（没有 cover 字段），跑一次；新库无需执行
python migrate_add_email.py # 同上，阶段 17 给 users 补 email 字段；新库无需执行
python main.py             # 启动服务
```

打开 <http://127.0.0.1:8010/>，接口文档在 <http://127.0.0.1:8010/docs>，后台管理在 <http://127.0.0.1:8010/admin>。

> **为什么是 8010 而不是 8000**：本机 8000 留给 casehub（另一个练习项目），两个都能同时起。
> 想换端口不用改代码：`$env:PORT = "8020"; python main.py`。

搜索：<http://127.0.0.1:8010/?q=测试>　分页：<http://127.0.0.1:8010/?page=2>

### 后台口令

后台默认口令是 `miniadmin123`（写在 `main.py` 里，本地开发用）。**部署到公网前必须用环境变量覆盖**：

```powershell
$env:ADMIN_PASSWORD = "换成一个足够长的口令"
python main.py
```

### 读者账号（本地测试用）

本地测试账号：**`admin` / `admin123`**。新克隆的仓库里数据库是空的，跑一次下面这行就能建出来（账号已存在则把密码重置成它，忘了密码也用同一行）：

```powershell
python create_user.py admin admin123
```

想知道某个账号在不在，加 `--check` 只查不改：`python create_user.py admin --check`
（库里只存 PBKDF2 哈希，原密码查不回来，只能重置。）

### 会话密钥（读者账号）

会话 Cookie 的签名密钥来自 `SECRET_KEY`，默认值 `mini-dev-secret-change-me` 等于公开的，**上公网前必须换**：

```powershell
$env:SECRET_KEY = "一串足够长的随机字符"
python main.py
```

换掉密钥会让所有已登录用户下线（旧签名失效），这是预期行为。

### 邮件（找回密码，可选）

不配也能跑：重置链接会写进服务端日志。想真发邮件就配这四个环境变量（587 端口 + STARTTLS）：

```powershell
$env:SMTP_HOST = "smtp.example.com"
$env:SMTP_USER = "noreply@example.com"
$env:SMTP_PASSWORD = "授权码"
$env:SMTP_FROM = "noreply@example.com"
python main.py
```

练习环境想省事：`$env:MINI_RESET_DEBUG = "1"` 会让找回密码页直接把重置链接显示出来。**生产环境绝对不要开**——等于谁都能重置任何人的密码。

## 测试

```powershell
pip install pytest httpx httpx2 playwright==1.65.2
python -m playwright install chromium   # 首次跑端到端用例前执行一次

python -m pytest -m "not e2e"   # 只跑接口用例，约 25 秒
python -m pytest -m e2e         # 只跑端到端用例，约 15 秒
python -m pytest                # 全部 215 条
```

- **201 条接口用例**（`pytest` + `TestClient`）：覆盖正常场景、首末章导航边界、400 / 401 / 404 / 422 异常、后台表单提交与数据联动、编辑与级联删除、封面上传（非法格式 / 超 2MB / 换图清理旧文件）、后台越权拦截（陌生人 / 伪造 Cookie / 匿名删书 / 退出）、搜索命中与未命中、分页偏移与页码越界、阅读设置页面契约、书架 Cookie 流程与脏数据容错，账号体系的注册校验 / 登录失败提示统一 / 伪造与换密钥签名被拒 / 跨用户书架隔离 / 进度 UPDATE / 匿名数据迁移不覆盖新进度，登录限流的 IP 与账号双维度锁定 / 锁后正确密码仍被拒 / 窗口与锁定过期 / 后台口令不连坐读者登录，改密码的旧密码校验与踢下线、重置令牌的一次性与过期、防账号枚举、无邮件环境下的调试链路，继续阅读卡片的出现时机与隐藏规则、多本书之间「按最近阅读取哪本」、进度百分比计算（含四舍五入与脏章节 id 降级）。使用内存数据库，不会改动本地的 `novel.db`。
- **14 条端到端用例**（`pytest` + `Playwright`）：真开 Chromium 浏览器，覆盖「首页→详情→阅读」核心旅程、下一章跳转、字号调节、夜间主题、刷新后设置保留（localStorage）、加入书架并刷新仍在、书架显示阅读进度、搜索流程、后台编辑书名与 confirm 弹窗删除、口令登录与浏览器内真实退出。用例会自建临时服务（动态空闲端口 + 临时数据库 + 后台线程），不依赖你手动启动的服务。

> `playwright` 版本锁在 `1.65.2`，它对应的浏览器内核是 `chromium-1255`。换版本会报 `Executable doesn't exist`，需重新执行 `playwright install chromium`。

## 部署到云服务器

Linux 服务器（Ubuntu 20.04+ / Debian 11+）上一条命令：

```bash
git clone https://github.com/lemonTree11/novels-sit.git /opt/novels-site
cd /opt/novels-site
sudo ADMIN_PASSWORD='换成你的强口令' bash deploy/deploy.sh
```

脚本自动完成：装依赖 → 建 venv → 初始化库 → 配进程守护（有 systemd 用 systemd，容器里用 supervisord）→ 配 Nginx 反代 → 自检 4 个 URL。

| 文件 | 作用 |
|---|---|
| `requirements.txt` | 锁死生产依赖版本，和开发环境一致 |
| `deploy/deploy.sh` | 一键部署脚本 |
| `deploy/nginx.conf` | Nginx 反代 + 静态文件 + 5MB 上传上限 |
| `deploy/novels-site.service` | systemd 守护单元 |
| `deploy/supervisord.conf` | 无 systemd 环境（Docker）的守护配置 |
| `deploy/enable-https.sh` | 一键开启 HTTPS（certbot 签证书 + 自动改 Nginx） |
| `deploy/nginx-https.conf` | HTTPS 配置模板（443 + 强制跳转 + HSTS + 安全头） |

完整步骤、验证清单、故障排查（502 / 413 / 静态 404 / 端口占用）见 **[DEPLOY.md](DEPLOY.md)**。

## 更多

项目进度、代码结构、知识点和踩坑记录见 [学习文档.md](学习文档.md)。

> 内容仅用于个人学习，请勿抓取或传播受版权保护的作品。
