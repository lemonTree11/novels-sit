#!/usr/bin/env bash
# ============================================================
# mini读书 —— 一键开启 HTTPS（Let's Encrypt 免费证书）
#
# 前置条件（缺一不可，脚本会逐条检查并告诉你差什么）：
#   1. 已经跑过 deploy/deploy.sh，网站通过 http://域名 能正常打开
#   2. 有一个域名，且 DNS 的 A 记录已经指向这台服务器的公网 IP
#   3. 服务器安全组 / 防火墙放行 80 和 443
#      （签发证书时 Let's Encrypt 要从公网访问 80 做验证）
#
# 用法：
#   sudo DOMAIN=你的域名 EMAIL=你的邮箱 bash deploy/enable-https.sh
#   例：sudo DOMAIN=book.example.com EMAIL=me@example.com bash deploy/enable-https.sh
#
# 它做了什么：
#   装 certbot → 校验域名解析 → 申请证书并自动改 Nginx 配置
#   → 配好 HTTP 自动跳 HTTPS → 自检 → 告诉你续期怎么确认
# ============================================================
set -euo pipefail
export TERM="${TERM:-dumb}"

DOMAIN="${DOMAIN:-}"
EMAIL="${EMAIL:-}"
APP_DIR="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
WEBROOT="${WEBROOT:-/var/www/certbot}"

die() { echo "!! $*"; exit 1; }

# ---------- 1. 参数检查 ----------
[ -n "$DOMAIN" ] || die "缺少域名。用法：sudo DOMAIN=book.example.com EMAIL=me@example.com bash deploy/enable-https.sh"
[ "$(id -u)" -eq 0 ] || die "请用 sudo 运行"

echo "=============================================="
echo " 域名     : $DOMAIN"
echo " 目录     : $APP_DIR"
echo " 联系邮箱 : ${EMAIL:-（未填，将使用 --register-unsafely-without-email）}"
echo "=============================================="

# ---------- 2. 域名解析检查 ----------
echo "[1/5] 检查域名解析 ..."
SERVER_IP="$(curl -s --max-time 8 https://api.ipify.org || curl -s --max-time 8 https://ifconfig.me || true)"
DOMAIN_IP="$(getent hosts "$DOMAIN" | awk '{print $1}' | head -1 || true)"

echo "  服务器公网 IP : ${SERVER_IP:-（取不到，可能是内网机器）}"
echo "  域名解析到    : ${DOMAIN_IP:-（解析失败）}"

if [ -z "$DOMAIN_IP" ]; then
    die "域名 $DOMAIN 解析不到任何 IP。先去域名服务商加一条 A 记录指向服务器 IP，等生效后再跑。"
fi
if [ -n "$SERVER_IP" ] && [ "$DOMAIN_IP" != "$SERVER_IP" ]; then
    echo "  !! 警告：域名解析到 $DOMAIN_IP，本机公网 IP 是 $SERVER_IP，两者不一致。"
    echo "     如果中间有 CDN/负载均衡，可以忽略；否则证书验证会失败。"
fi

# ---------- 3. 安装 certbot ----------
echo "[2/5] 检查 certbot ..."
if ! command -v certbot > /dev/null; then
    echo "  安装 certbot ..."
    if ! apt-get update -qq || ! apt-get install -y -qq certbot python3-certbot-nginx > /dev/null; then
        echo "  apt 安装失败，改用 snap 方式 ..."
        if command -v snap > /dev/null; then
            snap install --classic certbot
            ln -sf /snap/bin/certbot /usr/bin/certbot
        else
            die "certbot 装不上。请手动安装（apt install certbot python3-certbot-nginx 或 snap install --classic certbot）"
        fi
    fi
fi
certbot --version 2>&1 | sed 's/^/  /'

# ---------- 4. 申请证书（certbot 自己改 Nginx 配置） ----------
echo "[3/5] 申请证书并自动配置 Nginx ..."
# certbot 的 --nginx 插件会：
#   自己找到 server_name 匹配的 server 块 → 插入 ssl_certificate 等指令
#   --redirect 顺带加一条 http → https 的 301
#   --non-interactive 表示不交互，适合脚本
mkdir -p "$WEBROOT"
CERTBOT_ARGS=(--nginx -d "$DOMAIN" --redirect --non-interactive --agree-tos
              --keep-until-expiring --hsts)
if [ -n "$EMAIL" ]; then
    CERTBOT_ARGS+=(-m "$EMAIL")
else
    CERTBOT_ARGS+=(--register-unsafely-without-email)
fi

if ! certbot "${CERTBOT_ARGS[@]}"; then
    echo
    die "证书申请失败。常见原因：
     1) 80 端口没对公网开放（安全组/防火墙）—— 这是最常见的一条
     2) 域名没解析到本机，或 DNS 还没生效
     3) 该域名本月申请次数已达上限（Let's Encrypt 有频率限制）
     4) 同一 IP 上已有另一个站点占了 80 端口的默认 server"
fi

# ---------- 5. Nginx 复检 + 自检 ----------
echo "[4/5] 复检 Nginx 配置 ..."
nginx -t
systemctl reload nginx 2>/dev/null || nginx -s reload

echo "[5/5] 验证 ..."
sleep 2
echo "  HTTPS 首页      : $(curl -s -o /dev/null -w '%{http_code}' "https://$DOMAIN/" || echo 000)  (期望 200)"
echo "  HTTP 跳转       : $(curl -s -o /dev/null -w '%{http_code}' "http://$DOMAIN/" || echo 000)  (期望 301)"
echo "  HSTS 头         : $(curl -sI "https://$DOMAIN/" | grep -ci 'strict-transport-security' || true)  (期望 ≥1)"
echo "  证书到期时间     : $(echo | openssl s_client -connect "$DOMAIN:443" -servername "$DOMAIN" 2>/dev/null | openssl x509 -noout -enddate 2>/dev/null || echo '取不到')"
echo
echo "  后台登录 Cookie 是否带 Secure："
echo "    curl -si -X POST https://$DOMAIN/admin/login -d 'password=你的口令&next=/admin' | grep -i set-cookie"
echo "    ← 输出里应该有 Secure（这次改动才加的，之前的版本没有）"
echo
echo "=============================================="
echo " 续期：certbot 会自动续（systemd timer 或 cron）"
echo "   查看定时器：systemctl list-timers | grep -i certbot"
echo "   试跑一次  ：certbot renew --dry-run"
echo "=============================================="
