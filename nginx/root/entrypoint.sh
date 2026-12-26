#!/bin/sh
set -e

# ============================================================
# 基础变量定义
# ============================================================
DOMAIN="xn.madliar.com"

CERT_DIR="/cer_ref/cer"
ACME_REAL_HOME="/cer_ref/acme_data"

ACME_LINK_HOME="/root/.acme.sh"
ACME_SH="$ACME_LINK_HOME/acme.sh"

SITE_CERT_DIR="/etc/nginx/site-certs"
CERT_KEY="$CERT_DIR/$DOMAIN.key"
CERT_BUNDLE="$CERT_DIR/${DOMAIN}_bundle.crt"

# ============================================================
# 初始化 ACME 环境（防止宿主机空目录覆盖镜像内容）
# ============================================================
echo "==> Initializing ACME environment..."

mkdir -p "$ACME_REAL_HOME"

# 如果挂载目录为空，说明是首次启动，从镜像中复制初始数据
if [ -z "$(ls -A "$ACME_REAL_HOME" 2>/dev/null)" ]; then
    echo "    ACME data directory is empty, initializing from image..."
    cp -a "$ACME_LINK_HOME"/. "$ACME_REAL_HOME"/
fi

# 将 /root/.acme.sh 指向持久化目录
rm -rf "$ACME_LINK_HOME"
ln -sf "$ACME_REAL_HOME" "$ACME_LINK_HOME"

# ============================================================
# 启动 Nginx（必须先启动，否则证书安装会失败）
# ============================================================
echo "==> Starting nginx..."

mkdir -p "$CERT_DIR"
mkdir -p "$SITE_CERT_DIR"
mkdir -p /usr/local/nginx/logs

# 如果证书目录中缺少证书，动态生成自签占位证书
if [ ! -f "$CERT_KEY" ] || [ ! -f "$CERT_BUNDLE" ]; then
    echo "    Certificate not found in $CERT_DIR, generating self-signed placeholder..."
    openssl req -x509 -nodes -newkey rsa:2048 -days 1 \
        -subj "/CN=$DOMAIN" \
        -keyout "$CERT_KEY" \
        -out "$CERT_BUNDLE" \
        >/dev/null 2>&1
fi

# nginx.conf 使用固定路径，这里指向当前域名对应的实际证书文件
ln -sfn "$CERT_KEY" "$SITE_CERT_DIR/site.key"
ln -sfn "$CERT_BUNDLE" "$SITE_CERT_DIR/site_bundle.crt"

nginx -c /usr/local/nginx/conf/nginx.conf
echo "    Nginx started."

# ============================================================
# 首次启动：为域名签发证书
# ============================================================
DOMAIN_CONF="$ACME_LINK_HOME/${DOMAIN}_ecc/${DOMAIN}.conf"

if [ ! -f "$DOMAIN_CONF" ]; then
    echo "==> First run: issuing certificate for $DOMAIN..."
    "$ACME_SH" --issue \
        --dns dns_ali \
        -d "$DOMAIN" \
        --ecc \
        --force
    echo "    Certificate issued successfully."
fi

# ============================================================
# 安装证书并注册 reload 钩子
# 说明：每次启动都强制安装，保证 /cer 目录中的证书始终一致
# ============================================================
echo "==> Installing certificate and registering reload hook..."
"$ACME_SH" --install-cert \
    -d "$DOMAIN" \
    --ecc \
    --key-file "$CERT_KEY" \
    --fullchain-file "$CERT_BUNDLE" \
    --reloadcmd "nginx -c /usr/local/nginx/conf/nginx.conf -s reload"

echo "    Certificate installed, reload hook registered."

# ============================================================
# ACME 自动续期循环
# ============================================================
echo "==> Starting ACME auto-renew loop..."
while true; do
    echo "[$(date)] Checking SSL certificates..."
    "$ACME_SH" --cron --home "$ACME_LINK_HOME" --ecc
    echo "[$(date)] Next check in 24h"
    sleep 86400
done