#!/usr/bin/env bash
set -eu

DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PID_FILE="$DIR/asset-ledger.pid"

if [ ! -f "$PID_FILE" ]; then
    echo "未找到 PID 文件，程序可能未通过 start.sh 启动。"
    exit 0
fi

pid=$(cat "$PID_FILE" 2>/dev/null || true)
if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then
    rm -f "$PID_FILE"
    echo "程序当前未运行。"
    exit 0
fi

kill "$pid"
i=0
while kill -0 "$pid" 2>/dev/null && [ "$i" -lt 10 ]; do
    sleep 1
    i=$((i + 1))
done

if kill -0 "$pid" 2>/dev/null; then
    echo "程序未能在 10 秒内停止，请检查 PID $pid。"
    exit 1
fi

rm -f "$PID_FILE"
echo "固定资产台账已停止。"
