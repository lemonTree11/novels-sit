#!/usr/bin/env bash
# ============================================================
# mini读书 —— 一键部署脚本（Ubuntu 20.04+ / Debian 11+）
#
# 它做了 5 件事（每一件都能单独看懂，见 DEPLOY.md 的手动分步版）：
#   1. 装系统依赖：python3-venv、nginx、git
#   2. 建虚拟环境并装 Python 依赖（requirements.txt）
#   3. 初始化 SQLite 数据库（只在库不存在时初始化，不会覆盖线上数据）
#   4. 装进程守护：有 systemd 用 systemd，没有就用 supervisord
#   5. 配 Nginx 反向代理并验证
#
# 用法：
#   sudo bash deploy/deploy.sh
#   sudo ADMIN_PASSWORD='你的强口令' bash deploy/deploy.sh
#   sudo APP_DIR=/opt/novels-site NGINX_PORT=80 bash deploy/deploy.sh
#
# 可覆盖的变量（都有默认值）：
#   APP_DIR         项目目录（默认：本脚本的上一级目录）
#   ADMIN_PASSWORD  后台口令（默认：MiniReader@2026 —— 上线务必改掉）
#   SECRET_KEY      读者会话 Cookie 的签名密钥（默认：自动生成并存到 deploy/.secret_key，
#                   之后每次部署复用同一把，不会把已登录用户踢下线）
#   NGINX_PORT      Nginx 监听端口（默认 80；沙箱环境禁绑 80 时改 8001）
#   APP_PORT        应用监听端口（默认 8000，只监听 127.0.0.1）
#   REPO_URL        代码仓库地址（当前目录没有 main.py 时才 clone）
#   PYTHON_BIN      Python 解释器绝对路径（默认自动探测；探测不到时手动指定）
# ============================================================
set -euo pipefail   # 任一命令失败就停；用到未定义变量就报错；管道错误也传出来

# sudo 下 TERM 可能是 unknown，个别子命令会刷 "No entry for terminal type" 噪音
export TERM="${TERM:-dumb}"

# ---------- 1. 参数与前置检查 ----------
APP_DIR="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
ADMIN_PASSWORD="${ADMIN_PASSWORD:-MiniReader@2026}"
NGINX_PORT="${NGINX_PORT:-80}"
APP_PORT="${APP_PORT:-8000}"
REPO_URL="${REPO_URL:-https://github.com/lemonTree11/novels-sit.git}"
# 用 sudo 运行时，服务应该归发起 sudo 的那个用户，而不是 root
APP_USER="${APP_USER:-${SUDO_USER:-$(id -un)}}"

# ---------- SECRET_KEY：必须稳定，不能每次部署都换 ----------
# 为什么单独处理？
#   SECRET_KEY 是会话 Cookie 的签名密钥，一换所有已登录用户立刻掉线。
#   如果每次部署都随机生成，用户会发现"一上线就集体被登出"，
#   排查半天还以为是登录功能坏了。
# 策略：优先用外部传入的；其次读上次生成的；都没有才生成并存盘（600 权限）。
SECRET_KEY_FILE="$APP_DIR/deploy/.secret_key"
if [ -n "${SECRET_KEY:-}" ]; then
    :   # 外部显式传入，直接用
elif [ -f "$SECRET_KEY_FILE" ]; then
    SECRET_KEY="$(cat "$SECRET_KEY_FILE")"
else
    # 只用字母数字，避免 sed 替换时被 & / # 等特殊字符搞乱
    SECRET_KEY="$(head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 48)"
    umask 077
    printf '%s' "$SECRET_KEY" > "$SECRET_KEY_FILE"
    chmod 600 "$SECRET_KEY_FILE"
fi

if [ "$(id -u)" -ne 0 ]; then
    echo "请用 sudo 运行：sudo bash deploy/deploy.sh"
    exit 1
fi

echo "=============================================="
echo " 部署目录 : $APP_DIR"
echo " 运行用户 : $APP_USER"
echo " 应用端口 : 127.0.0.1:$APP_PORT"
echo " Nginx端口: $NGINX_PORT"
echo "=============================================="

# ---------- 2. 系统依赖 ----------
echo "[1/6] 检查系统依赖 ..."
export DEBIAN_FRONTEND=noninteractive   # 避免 apt 弹交互问询卡住脚本

# 先查现有环境缺什么，缺什么才装什么。
# 为什么不无脑 apt-get install：
#   有些环境 apt 源根本不可达（内网、沙箱、没配镜像），但依赖其实早就装好了，
#   无脑装会让脚本第一行就失败退出 —— 明明能部署的环境被硬拦住。
need_pkgs=()
command -v nginx > /dev/null || need_pkgs+=(nginx)
command -v git   > /dev/null || need_pkgs+=(git)
command -v curl  > /dev/null || need_pkgs+=(curl)

# ---- 挑一个"能建虚拟环境"的 Python ----
# 大坑：sudo 会重置 PATH。你在自己终端里 python3 是 3.12，
# 脚本里 sudo 之后就变成系统的 /usr/bin/python3（可能 3.10 且没装 python3-venv），
# 于是"明明能建 venv 的机器"却报 Package 'python3-venv' has no installation candidate。
# 所以这里不裸用 python3，而是按绝对路径逐个探测，找一个真的能 import ensurepip 的。
pick_python() {
    local cand
    for cand in ${PYTHON_BIN:-} \
                "$(command -v python3 2>/dev/null || true)" \
                /usr/bin/python3 /usr/local/bin/python3 \
                /opt/python3.13/bin/python3 /opt/python3.12/bin/python3 /opt/python3.11/bin/python3; do
        [ -n "$cand" ] && [ -x "$cand" ] || continue
        if "$cand" -c "import ensurepip" > /dev/null 2>&1; then
            echo "$cand"
            return 0
        fi
    done
    return 1
}

if ! PYTHON_BIN="$(pick_python)"; then
    echo "  没找到能建虚拟环境的 Python，尝试安装 python3-venv ..."
    need_pkgs+=(python3-venv)
else
    echo "  Python: $PYTHON_BIN ($("$PYTHON_BIN" -V 2>&1))"
fi

# 装缺的包；依赖都齐全就完全跳过 apt（apt 源不可达的环境也能部署）
if [ ${#need_pkgs[@]} -gt 0 ]; then
    echo "  缺少并准备安装：${need_pkgs[*]}"
    apt-get update -qq || echo "  警告：apt 源部分不可达，尝试继续（已装的包不受影响）"
    if ! apt-get install -y -qq "${need_pkgs[@]}" > /dev/null; then
        echo "  !! 依赖安装失败，请先手动装好后再跑：apt-get install -y ${need_pkgs[*]}"
        echo "     或用 PYTHON_BIN=/绝对路径/python3 指定解释器"
        exit 1
    fi
    # 装完再探一次
    if ! PYTHON_BIN="$(pick_python)"; then
        echo "  !! 仍然没有可用的 Python（需要带 ensurepip）"
        echo "     请手动安装 python3-venv，或 sudo PYTHON_BIN=/usr/bin/python3.12 bash deploy/deploy.sh"
        exit 1
    fi
    echo "  使用 Python: $PYTHON_BIN ($("$PYTHON_BIN" -V 2>&1))"
else
    echo "  nginx / git / curl / Python 均已具备，跳过 apt"
fi

# ---------- 3. 代码 ----------
echo "[2/6] 准备代码 ..."
if [ ! -f "$APP_DIR/main.py" ]; then
    echo "  当前目录没有 main.py，从仓库克隆到 $APP_DIR"
    mkdir -p "$APP_DIR"
    git clone --depth 1 "$REPO_URL" "$APP_DIR"
else
    echo "  检测到 $APP_DIR/main.py，就地部署，不重新克隆"
fi
cd "$APP_DIR"

# ---------- 4. Python 依赖 ----------
echo "[3/6] 创建虚拟环境并安装依赖 ..."
if [ ! -x "$APP_DIR/.venv/bin/python" ]; then
    # 用前面探测到的解释器，而不是裸 python3（sudo 下会指向别的版本）
    "$PYTHON_BIN" -m venv .venv
fi
"$APP_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$APP_DIR/.venv/bin/pip" install --quiet -r requirements.txt
echo "  已装：$("$APP_DIR/.venv/bin/python" -c 'import fastapi,uvicorn,sqlalchemy,jinja2;print(f"fastapi {fastapi.__version__}, uvicorn {uvicorn.__version__}")')"

# ---------- 5. 数据库 ----------
echo "[4/6] 检查数据库 ..."
if [ ! -f "$APP_DIR/novel.db" ]; then
    echo "  数据库不存在，执行初始化（插入示例书籍）"
    "$APP_DIR/.venv/bin/python" init_data.py
else
    echo "  数据库已存在，跳过初始化（不会覆盖线上数据）"
fi
# 数据库和上传目录必须可写，否则后台新增/上传会 500
touch "$APP_DIR/novel.db"
mkdir -p "$APP_DIR/static/covers" "$APP_DIR/logs"
chown -R "$APP_USER":"$APP_USER" "$APP_DIR/novel.db" "$APP_DIR/static/covers" "$APP_DIR/logs" 2>/dev/null || true

# ---------- 6. 进程守护 ----------
echo "[5/6] 配置进程守护 ..."
mkdir -p "$APP_DIR/logs" "$APP_DIR/deploy"

# 判断依据：PID 1 到底是不是 systemd。
# 容器里 PID 1 往往是 dumb-init / tini，systemctl 命令存在但用不了。
if [ "$(ps -p 1 -o comm= 2>/dev/null | tr -d ' ')" = "systemd" ]; then
    echo "  检测到 systemd，用 systemd 守护"
    sed -e "s#__APP_DIR__#$APP_DIR#g" \
        -e "s#User=www-data#User=$APP_USER#" \
        -e "s#Group=www-data#Group=$(id -gn "$APP_USER")#" \
        -e "s#ADMIN_PASSWORD=MiniReader@2026#ADMIN_PASSWORD=$ADMIN_PASSWORD#" \
        -e "s#SECRET_KEY=__SECRET_KEY__#SECRET_KEY=$SECRET_KEY#" \
        deploy/novels-site.service > /etc/systemd/system/novels-site.service
    systemctl daemon-reload
    systemctl enable novels-site > /dev/null 2>&1 || true
    systemctl restart novels-site
    sleep 3
    systemctl --no-pager --lines=5 status novels-site || true
else
    echo "  没有 systemd（容器环境），用 supervisord 守护"
    if ! command -v supervisord > /dev/null; then
        echo "  安装 supervisord ..."
        if ! apt-get install -y -qq supervisor > /dev/null; then
            echo "  !! supervisord 安装失败。可改用 systemd，或手动 pip install supervisor"
            exit 1
        fi
    fi
    sed -e "s#__APP_DIR__#$APP_DIR#g" \
        -e "s#MiniReader@2026#$ADMIN_PASSWORD#" \
        -e "s#__SECRET_KEY__#$SECRET_KEY#" \
        deploy/supervisord.conf > deploy/supervisord.runtime.conf
    # 已有实例则重载，没有则启动
    if [ -S "$APP_DIR/deploy/supervisor.sock" ] && supervisorctl -c deploy/supervisord.runtime.conf status > /dev/null 2>&1; then
        supervisorctl -c deploy/supervisord.runtime.conf reread
        supervisorctl -c deploy/supervisord.runtime.conf update
    else
        supervisord -c deploy/supervisord.runtime.conf
        sleep 5
    fi
    supervisorctl -c deploy/supervisord.runtime.conf status || true
fi

# ---------- 7. Nginx ----------
echo "[6/6] 配置 Nginx 反向代理 ..."
sed -e "s#__APP_DIR__#$APP_DIR#g" \
    -e "s#listen 80 default_server#listen $NGINX_PORT default_server#" \
    -e "s#listen \[::\]:80 default_server#listen [::]:$NGINX_PORT default_server#" \
    deploy/nginx.conf > /etc/nginx/sites-available/novels-site
ln -sf /etc/nginx/sites-available/novels-site /etc/nginx/sites-enabled/novels-site
# 默认站点也 listen 80 default_server，会冲突，必须停用
rm -f /etc/nginx/sites-enabled/default
nginx -t
service nginx restart > /dev/null 2>&1 || nginx -s reload

# ---------- 8. 验证 ----------
echo
echo "=============================================="
echo " 验证结果"
echo "=============================================="
sleep 2
CODE=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$NGINX_PORT/" || echo "000")
echo " 首页           : HTTP $CODE   (期望 200)"
CODE=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$NGINX_PORT/static/style.css" || echo "000")
echo " 静态文件        : HTTP $CODE   (期望 200，由 Nginx 直接返回)"
CODE=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$NGINX_PORT/admin" || echo "000")
echo " 未登录访问后台   : HTTP $CODE   (期望 303，跳转登录页)"
CODE=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$NGINX_PORT/book/1" || echo "000")
echo " 书籍详情页      : HTTP $CODE   (期望 200)"
echo
echo " 访问地址：http://<服务器公网IP>:$NGINX_PORT/"
echo " 后台地址：http://<服务器公网IP>:$NGINX_PORT/admin"
if [ "$ADMIN_PASSWORD" = "MiniReader@2026" ]; then
    echo
    echo " !! 提醒：后台口令还是默认值，上线前务必改："
    echo "    ADMIN_PASSWORD='你的强口令' bash deploy/deploy.sh"
fi
echo
echo " 会话密钥：已写入 $SECRET_KEY_FILE（600 权限，不进 git）"
echo "           想换密钥：删掉该文件再重跑本脚本，或直接传 SECRET_KEY=... （会让所有人重新登录）"
echo "=============================================="
