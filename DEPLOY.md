# mini读书 部署文档（阶段 13）

> 目标：把本地跑得通的 mini读书 放到一台 Linux 云服务器上，
> 让**别人用浏览器能打开**，并且**进程挂了能自己起来**。

---

## 一、部署后是什么结构

```
             浏览器
               │  http://服务器IP:80
               ▼
        ┌──────────────┐
        │    Nginx     │  ① 静态文件（CSS/JS/封面）自己直接返回
        │  (80 端口)   │  ② 其它请求转发给后端
        └──────┬───────┘
               │  proxy_pass http://127.0.0.1:8000
               ▼
        ┌──────────────┐
        │   uvicorn    │  只监听 127.0.0.1，外网碰不到（安全）
        │  (8000 端口) │
        └──────┬───────┘
               ▼
        ┌──────────────┐
        │   FastAPI    │  main.py
        └──────┬───────┘
               ▼
          SQLite (novel.db) + static/covers/（上传的封面）
```

**为什么要这套结构，而不是直接 `uvicorn --host 0.0.0.0`：**

| 做法 | 问题 |
|---|---|
| `uvicorn --host 0.0.0.0:8000` 直接暴露 | 端口裸奔、没有静态文件加速、没有 80 端口、进程挂了不会重启 |
| Nginx + uvicorn(127.0.0.1) + 守护 | 静态文件走 Nginx 更快；应用不直接面对公网；挂了自动拉起 |

**进程守护二选一**（看服务器上有没有 systemd）：

| 环境 | 用哪个 | 原因 |
|---|---|---|
| 真实云服务器（阿里云/腾讯云/轻量应用服务器） | `deploy/novels-site.service`（systemd） | 系统自带，`systemctl` 一把梭，日志进 journald |
| Docker 容器 / 沙箱 | `deploy/supervisord.conf` | 容器里 PID 1 通常是 dumb-init，`systemctl` 存在但用不了 |

---

## 二、前置条件

- 一台 Linux 服务器（本文按 Ubuntu 20.04+ / Debian 11+ 写），能 SSH 登录
- 有 `sudo` 权限
- 安全组/防火墙放行要用的端口（用 80 就放行 80）

检查一下自己是不是 systemd 环境：

```bash
ps -p 1 -o comm=      # 输出 systemd  -> 用 systemd
                      # 输出 dumb-init / tini -> 用 supervisord
```

---

## 三、方式一：一键部署（推荐先跑这个）

```bash
# 1) 把代码弄到服务器
sudo mkdir -p /opt/novels-site
sudo git clone https://github.com/lemonTree11/novels-sit.git /opt/novels-site
cd /opt/novels-site

# 2) 跑部署脚本（口令自己换一个）
sudo ADMIN_PASSWORD='换成你的强口令' bash deploy/deploy.sh
```

脚本会依次做：装依赖 → 建 venv → 装 Python 包 → 初始化数据库 → 配守护 → 配 Nginx → 自检 4 个 URL。

也可以不 clone，直接在已有代码目录里跑（脚本会检测 `main.py` 就地部署）：

```bash
cd /opt/novels-site
sudo bash deploy/deploy.sh
```

可用变量：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `APP_DIR` | 脚本上一级目录 | 项目路径 |
| `ADMIN_PASSWORD` | `MiniReader@2026` | 后台口令，**上线必须改** |
| `NGINX_PORT` | `80` | Nginx 端口；沙箱禁 80 时改 `8001` |
| `APP_PORT` | `8000` | uvicorn 端口，只监听 127.0.0.1 |
| `REPO_URL` | 本仓库地址 | 目录里没 `main.py` 时才 clone |

---

## 四、方式二：手动分步（想搞清楚每一步在干什么就看这个）

### 第 1 步：装系统依赖

```bash
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip nginx git curl
```

### 第 2 步：建虚拟环境、装依赖

```bash
cd /opt/novels-site
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

> 为什么不用 `pip install` 全局装：虚拟环境把依赖锁在项目里，不污染系统 Python，
> 换服务器时 `requirements.txt` 就是唯一依据。**这个文件是阶段 13 新加的。**

### 第 3 步：初始化数据库

```bash
.venv/bin/python init_data.py     # 只有 novel.db 不存在时才需要跑
```

线上已有数据时**绝对不要重跑**——`init_data.py` 会插入示例数据。

### 第 4 步：先手动跑起来，确认应用本身没问题

```bash
ADMIN_PASSWORD='你的口令' .venv/bin/uvicorn main:app --host 127.0.0.1 --port 8000
# 另一个终端：
curl -I http://127.0.0.1:8000/     # 期望 200
```

看到 200 再往下配 Nginx。**先排掉应用问题，再排 Nginx 问题**，不然 502 时分不清是谁的错。

### 第 5 步：配进程守护

**有 systemd：**

```bash
sudo sed "s#__APP_DIR__#/opt/novels-site#g" deploy/novels-site.service \
  | sudo tee /etc/systemd/system/novels-site.service
sudo systemctl daemon-reload
sudo systemctl enable --now novels-site
sudo systemctl status novels-site        # 期望 active (running)
sudo journalctl -u novels-site -f        # 实时日志
```

**没有 systemd（容器）：**

```bash
sudo apt-get install -y supervisor
mkdir -p logs
sed "s#__APP_DIR__#/opt/novels-site#g" deploy/supervisord.conf > deploy/supervisord.runtime.conf
sudo supervisord -c deploy/supervisord.runtime.conf
supervisorctl -c deploy/supervisord.runtime.conf status    # 期望 RUNNING
```

### 第 6 步：配 Nginx

```bash
sudo sed "s#__APP_DIR__#/opt/novels-site#g" deploy/nginx.conf \
  | sudo tee /etc/nginx/sites-available/novels-site
sudo ln -sf /etc/nginx/sites-available/novels-site /etc/nginx/sites-enabled/novels-site
sudo rm -f /etc/nginx/sites-enabled/default     # 两者都 listen 80 default_server 会冲突
sudo nginx -t                                   # 必须先测语法，通过再 reload
sudo systemctl reload nginx
```

`nginx.conf` 里三个关键点：

1. `client_max_body_size 5m` —— Nginx 默认 1MB，不改的话传 2MB 封面直接 **413**，后端根本收不到请求
2. `location /static/ { alias ... }` —— CSS/JS/封面由 Nginx 直接给，不占 Python 进程
3. `proxy_set_header Host $host` —— 不透传的话，后端做重定向会拼出 `127.0.0.1:8000`，登录后跳到内网地址

---

## 五、验证清单（部署完照着敲一遍）

| # | 命令 | 期望 | 说明 |
|---|---|---|---|
| 1 | `curl -I http://127.0.0.1/` | `200` | 首页通 |
| 2 | `curl -I http://127.0.0.1/static/style.css` | `200` + `Cache-Control: max-age=604800` | 静态由 Nginx 给 |
| 3 | `curl -I http://127.0.0.1/book/1` | `200` | 详情页通 |
| 4 | `curl -I http://127.0.0.1/admin` | `303` → `/admin/login?next=%2Fadmin` | 后台默认拒绝 |
| 5 | `curl -X POST -d 'password=错的&next=/admin' http://127.0.0.1/admin/login` | `401` | 错口令进不去 |
| 6 | `curl -i -X POST -d 'password=你的口令&next=/admin' http://127.0.0.1/admin/login` | `303` + `Set-Cookie: mini_admin=...; HttpOnly; SameSite=lax` | 登录成功下发凭证 |
| 7 | 带 cookie 再访问 `/admin` | `200` | 鉴权通过 |
| 8 | `curl -I http://127.0.0.1/book/99999` | `404` | 兜底正常 |
| 9 | `kill -9` 应用进程，等 5 秒 | 进程换新 PID、页面仍 `200` | **守护生效** |
| 10 | 浏览器开 `http://服务器公网IP/` | 页面正常、样式正常 | 外网可达 |

---

## 六、常见故障排查

| 现象 | 原因 | 解决 |
|---|---|---|
| **502 Bad Gateway** | uvicorn 没起来 / 端口不对 | `curl 127.0.0.1:8000` 先确认应用活着；看 `logs/app.log` 或 `journalctl -u novels-site` |
| **413 Request Entity Too Large** | Nginx 默认 1MB 限制 | `client_max_body_size 5m;` 后 reload |
| 静态文件 **404**、页面没样式 | `alias` 路径写错（少了结尾 `/`） | 必须是 `alias /opt/novels-site/static/;` 结尾带斜杠 |
| 后台传封面 **500** | `static/covers` 没写权限 | `sudo chown -R 运行用户 static/covers` |
| 登录后跳到 `127.0.0.1:8000` | 少了 `proxy_set_header Host` | 补上后 reload |
| `systemctl` 报 `System has not been booted with systemd` | 容器环境，PID 1 不是 systemd | 改用 `supervisord.conf` |
| 服务反复重启、日志 `address already in use` | 旧进程占着 8000 没退 | `ss -ltnp \| grep 8000` 找 PID 杀掉；supervisord 配 `killasgroup=true` |
| `nginx -t` 报 `bind() to 0.0.0.0:80 failed (13: Permission denied)` | 环境禁止绑定 80（容器沙箱常见） | 换端口：`NGINX_PORT=8001 bash deploy/deploy.sh` |
| `bash deploy/deploy.sh` 报 `$'\r': command not found` | 文件被 Windows 转成 CRLF | 仓库已有 `.gitattributes` 强制 LF；本地可用 `dos2unix` 修 |
| 脚本第一步就退出，`E: Package 'python3-venv' has no installation candidate` | apt 源不可达（内网/沙箱/没换镜像），但 nginx、venv 其实早已装好 | 脚本已改成"缺什么才装什么"：依赖齐全时直接跳过 apt；真缺包时先手动装好再跑 |
| 明明自己的 `python3` 能建 venv，脚本却报缺 `python3-venv` | **`sudo` 会重置 PATH**，脚本里的 `python3` 变成 `/usr/bin/python3`（可能 3.10 且没装 venv），不是你自己终端里的那个 | 脚本已改为按绝对路径探测能 `import ensurepip` 的解释器；也可显式指定 `sudo PYTHON_BIN=/usr/bin/python3.12 bash deploy/deploy.sh` |

---

## 七、上线前必须改的 3 件事

1. **后台口令**：`ADMIN_PASSWORD` 换成强口令，别用代码里的默认值 `mini-admin-123`
   ```bash
   sudo ADMIN_PASSWORD='新口令' bash deploy/deploy.sh
   ```
2. **域名**：`nginx.conf` 里 `server_name _;` 改成 `server_name 你的域名;`
3. **HTTPS**：现在还是 http，密码是明文传的。用 Let's Encrypt 免费证书：
   ```bash
   sudo apt-get install -y certbot python3-certbot-nginx
   sudo certbot --nginx -d 你的域名     # 自动改 Nginx 配置并加 301 跳转
   ```

---

## 八、本次实测记录（阶段 13 的真实结果）

部署环境：Ubuntu 22.04.5 LTS、Python 3.12.11、Nginx 1.18.0、无 systemd（PID 1 = dumb-init）。

| 项目 | 结果 |
|---|---|
| 克隆代码 | 成功（仓库公开，HTTPS 正常） |
| 依赖安装 | 全部按 `requirements.txt` 装成功：fastapi 0.168.3 / starlette 1.11.2 / sqlalchemy 2.1.10 / jinja2 3.1.6 / uvicorn 0.58.0 |
| 数据库初始化 | `novel.db` 24KB，表 `books` / `chapters`，1 本书 2 章 |
| 应用启动 | 成功，`127.0.0.1:8000` 返回 200 |
| 静态文件 | 由 Nginx 直出，`Cache-Control: max-age=604800`；uvicorn 日志中**没有** `/static` 请求（证明没经过 Python） |
| 后台登录 | 错口令 401；对口令 303 + `Set-Cookie: mini_admin=...; HttpOnly; Max-Age=28800; SameSite=lax` |
| 带 cookie 访问后台 | 200 |
| 搜索 / 阅读 / 404 | 200 / 200 / 404 |
| 未登录访问 `/admin/book/new` | 303 → `/admin/login?next=%2Fadmin%2Fbook%2Fnew` |
| 守护测试 | `kill -9` → 1 秒内拉起新 PID → 3 秒后 RUNNING → 首页仍 200 |

> **注意两个真实细节**：
> 1. 崩溃后到拉起前的那 1 秒里，Nginx 会返回 **502**（后端确实没了），这是单进程部署的固有窗口。
>    要求"零中断"就得跑多实例（Gunicorn 多 worker / 多端口 + upstream 负载均衡），这是阶段 14 的内容。
> 2. `supervisorctl` 若要手动敲，得加 `sudo` —— socket 文件属主是 root：
>    `sudo supervisorctl -c deploy/supervisord.runtime.conf status`

**踩到并解决的两个坑：**

1. **`pkill -f "uvicorn main:app"` 把自己杀了**
   `pkill -f` 匹配整条命令行，执行它的那个 shell 命令行里也含这串字符，于是脚本自己收到 SIGTERM 退出（exit 143）。
   正确做法：按端口反查 PID 再杀 ——
   `ss -ltnp | grep :8000` 拿到 `pid=xxx`，再 `kill -9 xxx`。

2. **`--workers 2` 时 `kill -9` 主进程，服务"半死"**
   主进程被杀，两个 worker 变孤儿继续占着 8000，supervisord 拉起的新实例绑不上端口，连试几次后进入 `FATAL`，
   而此时旧 worker 还在对外服务——状态和实际完全不一致。
   解决：单进程 + supervisord 守护（`killasgroup=true` 收掉整个进程组）；要多进程就上 Gunicorn，
   或者复制一个 program 换端口交给 Nginx upstream。

**结论**：这台练习机禁止绑定 80 端口（连 root 都被 `Permission denied` 拒绝），所以实测用的是
`8001 → 8000` 链路，Nginx 配置逻辑与真实服务器上用 80 完全一致（改一个 `NGINX_PORT` 变量即可）。

---

## 九、还可以继续做的（阶段 14 备选）

- **HTTPS + 域名**：certbot 一条命令，之后就不要再明文传密码了
- **Docker 化**：`Dockerfile` + `docker compose`，把 Nginx/supervisord 一起编排
- **数据库备份**：`sqlite3 novel.db ".backup backup-$(date +%F).db"` 加进 crontab
- **日志**：应用日志用 `logging` 写文件并轮转，Nginx 访问日志接上分析
- **Gunicorn 多进程**：`gunicorn -k uvicorn.workers.UvicornWorker -w 4`
- **CI 部署**：GitHub Actions 推 tag 自动部署到服务器
