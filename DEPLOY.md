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
| `ADMIN_PASSWORD` | `miniadmin123` | 后台口令，**上线必须改** |
| `SECRET_KEY` | `mini-dev-secret-change-me` | 读者会话 Cookie 的签名密钥，**上线必须改**（泄漏等于谁都能冒充登录用户） |

> `SECRET_KEY` 的处理方式：脚本优先用你传进来的值；没传就读取 `deploy/.secret_key`；
> 文件也不存在才随机生成一个并写入（权限 600，已进 `.gitignore`）。
> 这样重复部署不会把已登录用户踢下线——密钥一换，所有会话立刻失效。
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

> 阶段 15 新增的三张表（`users` / `shelf_items` / `reading_progress`）**不用跑迁移脚本**：
> `models.py` 导入时的 `create_all()` 会自动建出"缺失的表"，老库也能直接升级。
> 但它不会给已有表加字段——那种改动才需要 `migrate_add_cover.py` 这类脚本。

### 第 4 步：先手动跑起来，确认应用本身没问题

```bash
ADMIN_PASSWORD='你的口令' SECRET_KEY='一串长随机字符' .venv/bin/uvicorn main:app --host 127.0.0.1 --port 8000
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

## 七、上线前必须改的 4 件事

1. **后台口令**：`ADMIN_PASSWORD` 换成强口令，别用代码里的默认值 `miniadmin123`
   ```bash
   sudo ADMIN_PASSWORD='新口令' bash deploy/deploy.sh
   ```
2. **会话密钥**：`SECRET_KEY` 换成随机长串（阶段 15 新增）。
   默认值写在代码里，等于公开；泄漏了任何人都能自己签一个"我是 1 号用户"的 Cookie。
   ```bash
   python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # 生成一个
   ```
   改完记得重启应用，并且**所有已登录用户会掉线一次**（旧签名失效，属预期）。
3. **域名**：`nginx.conf` 里 `server_name _;` 改成 `server_name 你的域名;`
4. **HTTPS**：现在还是 http，后台口令和读者密码都是明文传的。下面第八节专门讲。

> 阶段 17 补充两条：想让真实用户自助找回密码，`SMTP_HOST` 等四个变量必须配（见「七点四五」）；
> `MINI_RESET_DEBUG` 必须保持关闭，开了等于谁都能重置任何人的密码。

---

## 七点四、登录限流（阶段 16，无需额外配置）

限流逻辑内置在应用里，用的是**同一份 SQLite 库的新表 `login_throttles`**，部署时不用改任何配置，也不用装 Redis。

| 维度 | key | 阈值 | 锁定 |
|---|---|---|---|
| 按 IP（读者登录） | `login-ip:<IP>` | 15 分钟内错 5 次 | 15 分钟 |
| 按用户名（读者登录） | `login-user:<用户名>` | 15 分钟内错 20 次 | 15 分钟 |
| 按 IP（后台口令） | `admin-ip:<IP>` | 15 分钟内错 5 次 | 15 分钟 |

命中后返回 **429 + `Retry-After: <秒>`**，页面提示"尝试次数过多，请 N 分钟后再试"。

**上线要确认的两件事：**

1. **uvicorn 必须带 `--proxy-headers --forwarded-allow-ips=127.0.0.1`**（`deploy.sh` 生成的启动命令里已包含）。
   否则 `request.client.host` 拿到的是 `127.0.0.1`——**所有访客共用一个 IP key**，
   一个人输错 5 次就把全站登录锁了。这是限流上线最容易踩的坑。
2. **Nginx 要透传真实 IP**（`nginx.conf` 里已有）：
   ```nginx
   proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
   proxy_set_header X-Real-IP $remote_addr;
   ```
   后端**故意不自己解析这个头**（客户端可伪造），只信任本机代理写的值。

**验证手法（部署后敲一遍）：**

```bash
# 连错 5 次，第 6 次应该看到 429 和 Retry-After 头
for i in $(seq 1 6); do
  curl -s -o /dev/null -w "%{http_code} " -X POST http://127.0.0.1:8001/login \
    -d "username=nobody&password=wrong&next=/shelf"
done; echo
curl -s -D - -o /dev/null -X POST http://127.0.0.1:8001/login \
  -d "username=nobody&password=wrong&next=/shelf" | grep -i retry-after

# 想立即解锁（比如自己测乱了）：删掉对应的计数行
sqlite3 /opt/novels-site/novel.db "DELETE FROM login_throttles;"
```

**调阈值**：改 `main.py` 顶部的 `MAX_IP_FAILS` / `MAX_USER_FAILS` / `LOCK_SECONDS` / `WINDOW_SECONDS` 四个常量，重启应用生效。
注意**用户名阈值不要往 5 那种小数调**——那等于把"锁死别人账号"的能力交到任何路人手里（锁定型 DoS）。

**已知取舍**：计数存库，冷门站点的表会长期只有几十行；如果将来流量大，可以换成 Redis 并加个清理任务，接口形态（`locked_seconds` / `register_failure` / `clear_failures`）不用改。

---

## 七点四五、改密码 / 找回密码（阶段 17）

这一阶段上线要做三件事，**只做前两件就能用**，第三件是可选的邮件服务。

### 第 1 件：给老库补 `users.email` 字段（必做）

`create_all` 只会建新表、不会给老表加字段，所以老库必须先跑迁移（幂等，跑几次都行）：

```bash
cd /opt/novels-site
sudo .venv/bin/python migrate_add_email.py
# [完成] 已给 novel.db 的 users 表添加 email 字段。
```

新表 `password_resets` 不用管，程序启动时会自动建出来。

### 第 2 件：确认反代头透传（必做）

重置链接是拼**绝对 URL** 的（要发到邮箱里），后端靠 `request.base_url` 拿协议和域名：

```nginx
proxy_set_header Host $host;
proxy_set_header X-Forwarded-Proto $scheme;   # 少了它，HTTPS 站点会生成 http:// 的链接
```

uvicorn 也要带 `--proxy-headers --forwarded-allow-ips=127.0.0.1`（部署模板里已有）。

验证方法：随便打开一个页面，看 HTML 里有没有绝对地址；或在找回页提交一次，看日志里那条 `link=https://...` 用的是不是 https。

### 第 3 件：配邮件服务（可选）

不配也能用：链接会写进日志（`[找回密码] 未配置 SMTP，重置链接只写日志`），你手动把它发给用户即可。

想真发信，就给进程加四个环境变量（以 supervisord 为例）：

```ini
; deploy/supervisord.runtime.conf 的 [program:novels-site] 里 environment 那行追加
environment=ADMIN_PASSWORD="...",SECRET_KEY="...",SMTP_HOST="smtp.example.com",SMTP_PORT="587",SMTP_USER="noreply@example.com",SMTP_PASSWORD="授权码",SMTP_FROM="noreply@example.com"
```

改完 `sudo supervisorctl -c deploy/supervisord.runtime.conf restart novels-site`，然后自己走一次找回流程确认能收到。

> **改 `environment` 那行必须 `reread` + `update`，只 `restart` 不生效**：
> supervisord 在内存里缓存的是它启动时读到的配置，`restart` 只是"停进程 + 起进程"，
> 新环境变量传不进去（现象是"我明明改了口令，旧口令还能登"）。正确顺序：
>
> ```bash
> sudo supervisorctl -c deploy/supervisord.runtime.conf reread   # 重读配置文件，报 novels-site: changed
> sudo supervisorctl -c deploy/supervisord.runtime.conf update   # 应用到该 program
> sudo supervisorctl -c deploy/supervisord.runtime.conf restart novels-site
> ```
>
> 验证别只看"进程 RUNNING"，要看进程真拿到了什么：
> `sudo cat /proc/$(sudo supervisorctl -c deploy/supervisord.runtime.conf pid novels-site)/environ | tr '\0' '\n' | grep ADMIN_PASSWORD`

> 常见坑：企业邮箱（QQ/163）用的是**授权码**不是登录密码；587 端口走 STARTTLS，465 是 SSL，本项目只实现了 587。

### 绝对不要做的事

**不要在生产开 `MINI_RESET_DEBUG=1`。** 它会让找回密码页直接把重置链接显示在页面上，
等于关闭了"必须收到邮件"这一环——谁都能重置任何人的密码。这个开关只给本地/练习环境用。

### 上线验证清单

```bash
# 1) 迁移是否生效
sqlite3 /opt/novels-site/novel.db "PRAGMA table_info(users);" | grep email

# 2) 找回接口是否在工作（不存在的账号也应返回同一句话，且不报错）
curl -s -X POST http://127.0.0.1:8001/forgot -d "username=nobody" | grep -o "如果这个账号存在"

# 3) 限流是否生效（连发 6 次，最后一次应该是 429）
for i in $(seq 1 6); do
  curl -s -o /dev/null -w "%{http_code} " -X POST http://127.0.0.1:8001/forgot -d "username=nobody"
done; echo
```

第 3 步跑完记得清一下计数，否则自己测试时会被锁 15 分钟：

```bash
sqlite3 /opt/novels-site/novel.db "DELETE FROM login_throttles WHERE key LIKE 'reset-ip:%';"
```

---

## 七点五、开启 HTTPS（阶段 14）

### 前提（缺一条就签不下来）

| 条件 | 怎么确认 |
|---|---|
| 有域名 | 买的域名，或免费二级域名 |
| DNS 的 A 记录指向服务器公网 IP | `ping 你的域名` 或 `getent hosts 你的域名` 看到的是服务器 IP |
| 服务器 80 和 443 对公网开放 | 云控制台安全组要放行；本机 `ufw status` 也要放行 |
| 网站已经能用 `http://域名` 打开 | 先跑 `deploy.sh`，别跳过 |

> 第 3 条最常被忽略：Let's Encrypt 签发证书时，会**从公网访问你服务器的 80 端口**做验证（HTTP-01）。
> 80 不通，证书永远签不下来，报错还很难懂。

### 一条命令

```bash
cd /opt/novels-site
sudo DOMAIN=book.example.com EMAIL=me@example.com bash deploy/enable-https.sh
```

脚本会：检查域名解析 → 装 certbot → 申请证书 → 自动改 Nginx（加 ssl 指令 + http→https 301）→ 自检并打印证书到期时间。

### 手动做（想理解每一步）

```bash
# 1) 装 certbot
sudo apt-get install -y certbot python3-certbot-nginx

# 2) 申请证书（--nginx 插件自动改配置）
sudo certbot --nginx -d book.example.com --redirect --agree-tos -m me@example.com

# 3) 验证
curl -I https://book.example.com/          # 200
curl -I http://book.example.com/           # 301 → https
curl -sI https://book.example.com/ | grep -i strict-transport-security

# 4) 确认自动续期（证书 90 天有效）
systemctl list-timers | grep -i certbot
sudo certbot renew --dry-run
```

如果不想让 certbot 改配置，可以自己用 `deploy/nginx-https.conf` 模板（里面有完整 443 配置和安全头），
把 `__DOMAIN__`、`__APP_DIR__` 替换掉即可。

### 上了 HTTPS 之后必须同时做的两件事

这两件漏掉，等于"HTTPS 只上了个壳"：

1. **Cookie 加 `Secure`** —— 浏览器只在加密链路上发送凭证。本项目已在 `main.py` 里做了：
   通过 `_is_https(request)` 判断（先看 `request.url.scheme`，再看 `X-Forwarded-Proto` 头），
   HTTP 下不加、HTTPS 下自动加。**判断不能写死**，写死 True 会让本地 http 调试彻底失效。
2. **uvicorn 信任代理头** —— 启动命令里的 `--proxy-headers --forwarded-allow-ips=127.0.0.1`。
   不加的话，Nginx 终止了 TLS，uvicorn 只看到 http，`request.url.scheme` 永远是 http。

### 验证清单

| 检查 | 命令 | 期望 |
|---|---|---|
| HTTPS 可访问 | `curl -I https://域名/` | 200，且协议 HTTP/2 |
| HTTP 强制跳转 | `curl -I http://域名/` | 301 → `https://域名/...` |
| HSTS 生效 | `curl -sI https://域名/ \| grep -i strict` | `max-age=31536000` |
| 证书有效 | `echo \| openssl s_client -connect 域名:443 -servername 域名 \| openssl x509 -noout -dates` | 到期日在 90 天内、签发者是 Let's Encrypt |
| 凭证带 Secure | `curl -si -X POST https://域名/admin/login -d 'password=口令&next=/admin' \| grep -i set-cookie` | 含 `Secure` |

### HTTPS 常见故障

| 现象 | 原因 | 解决 |
|---|---|---|
| certbot 报 `Timeout during connect` | 80 端口对公网不通（安全组/防火墙） | 放行 80；`curl -I http://域名/` 能在**外网**打开再说 |
| 报 `DNS problem: NXDOMAIN` | 域名没解析 / 还没生效 | 等 DNS 生效（`dig 域名` 有结果） |
| 报 `too many certificates already issued` | Let's Encrypt 频率限制（同域名每周 5 张） | 等一周，或先用 `--staging` 测试 |
| 续期失败 | 80 端口后来被关了，或 acme-challenge 路径被 301 跳走 | 让 `/.well-known/acme-challenge/` 单独 location，且不跳转 |
| 页面能开但登录后立刻掉登录状态 | Cookie 带了 `Secure`，但你还在用 `http://` 访问 | 统一用 `https://` 访问 |
| 本地 `python main.py` 后书架不工作 | 反过来：本地 http 却给 Cookie 加了 Secure，浏览器拒收 | 正常，本地不该加；代码是按协议动态判断的，别写死 |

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

**HTTPS 部分（阶段 14）的实测**：这台练习机没有域名、没有公网 IP，签不了真证书，所以用自签证书把
TLS 链路完整跑了一遍（沙箱同样禁止绑定 443，故用 8443 承载 HTTPS、8444 承载跳转）：

| 检查 | 结果 |
|---|---|
| HTTPS 首页 | 200，协议 **HTTP/2** |
| TLS 版本 / 套件 | **TLSv1.3** / TLS_AES_256_GCM_SHA384 |
| HSTS 与安全头 | `strict-transport-security: max-age=31536000`、`X-Content-Type-Options`、`X-Frame-Options`、`Referrer-Policy` 全部下发 |
| HTTP → HTTPS | 301，`Location: https://127.0.0.1:8443/` |
| 静态文件经 HTTPS | 200 + `Cache-Control: max-age=604800` |
| 后台登录 Cookie | 修复前 **无 Secure**；修复后 HTTPS 下带 `Secure; HttpOnly; SameSite=lax` |

> 「Cookie 无 Secure」就是这轮实测查出来的真问题：HTTP 下和 HTTPS 下返回的 Set-Cookie 一模一样。
> 修法是 `main.py` 加 `_is_https()` + 三处 Cookie 写入带 `secure=` 参数，
> 并给 uvicorn 加 `--proxy-headers --forwarded-allow-ips=127.0.0.1`；新增 6 条用例（`tests/test_https_cookie.py`）覆盖。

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
