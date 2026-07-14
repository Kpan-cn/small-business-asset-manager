#!/usr/bin/env bash
set -eu

DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PID_FILE="$DIR/asset-ledger.pid"

if [ -f "$PID_FILE" ]; then
    pid=$(cat "$PID_FILE" 2>/dev/null || true)
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
        echo "运行中（PID $pid），端口 8090。"
        exit 0
    fi
fi

if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet asset-ledger.service 2>/dev/null; then
    echo "由 systemd 运行中（asset-ledger.service），端口 8090。"
    exit 0
fi

echo "未运行。"
exit 1
