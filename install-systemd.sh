#!/usr/bin/env bash
set -eu

DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PYTHON=$(command -v python3 || true)
SERVICE_USER=${SUDO_USER:-$(id -un)}
UNIT=/etc/systemd/system/asset-ledger.service
TMP=$(mktemp)
trap 'rm -f "$TMP"' EXIT

if [ -z "$PYTHON" ]; then
    echo "未找到 Python 3。"
    exit 1
fi
if ! command -v systemctl >/dev/null 2>&1; then
    echo "当前系统没有 systemd，请使用 ./start.sh。"
    exit 1
fi

cat >"$TMP" <<EOF
[Unit]
Description=Fixed Asset Ledger
After=network.target

[Service]
Type=simple
User=$SERVICE_USER
WorkingDirectory=$DIR
ExecStart=$PYTHON $DIR/app.py
Restart=always
RestartSec=3
StandardOutput=append:$DIR/server.log
StandardError=append:$DIR/server.log

[Install]
WantedBy=multi-user.target
EOF

if [ "$(id -u)" -eq 0 ]; then
    SUDO=""
else
    SUDO=sudo
fi

$SUDO cp "$TMP" "$UNIT"
$SUDO systemctl daemon-reload
$SUDO systemctl enable --now asset-ledger.service
echo "已安装并启动开机自启服务：asset-ledger.service"
echo "访问：http://本机IP:8090/"
