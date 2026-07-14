#!/usr/bin/env bash
set -eu

DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$DIR"
PYTHON=${PYTHON:-python3}
PID_FILE="$DIR/asset-ledger.pid"
LOG_FILE="$DIR/server.log"

if ! command -v "$PYTHON" >/dev/null 2>&1; then
    echo "未找到 Python 3，请先安装 Python 3.8 或更高版本。"
    exit 1
fi

if [ -f "$PID_FILE" ]; then
    old_pid=$(cat "$PID_FILE" 2>/dev/null || true)
    if [ -n "$old_pid" ] && kill -0 "$old_pid" 2>/dev/null; then
        echo "固定资产台账已在运行（PID $old_pid）。"
        echo "访问：http://本机IP:8090/"
        exit 0
    fi
    rm -f "$PID_FILE"
fi

nohup "$PYTHON" "$DIR/app.py" >>"$LOG_FILE" 2>&1 &
pid=$!
echo "$pid" >"$PID_FILE"

sleep 2
if kill -0 "$pid" 2>/dev/null; then
    echo "固定资产台账已启动（PID $pid）。"
    echo "本机访问：http://127.0.0.1:8090/"
    echo "局域网访问：http://本机IP:8090/"
    echo "日志：$LOG_FILE"
else
    rm -f "$PID_FILE"
    echo "启动失败，通常是 8090 端口已被占用。日志如下："
    tail -n 30 "$LOG_FILE" 2>/dev/null || true
    exit 1
fi
