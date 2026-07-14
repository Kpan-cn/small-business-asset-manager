#!/usr/bin/env bash
set -eu

DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PYTHON=${PYTHON:-python3}
STAMP=$(date +%Y%m%d-%H%M%S)
DEST="$DIR/backups/assets-$STAMP-manual.db"
mkdir -p "$DIR/backups"

"$PYTHON" - "$DIR/assets.db" "$DEST" <<'PY'
import sqlite3
import sys

source_path, destination_path = sys.argv[1], sys.argv[2]
source = sqlite3.connect(source_path, timeout=30)
destination = sqlite3.connect(destination_path)
try:
    source.backup(destination)
finally:
    destination.close()
    source.close()

check = sqlite3.connect(destination_path)
try:
    result = check.execute("PRAGMA integrity_check").fetchone()[0]
finally:
    check.close()
if result != "ok":
    raise SystemExit("备份完整性检查失败：" + result)
PY

chmod 600 "$DEST" 2>/dev/null || true
echo "备份完成：$DEST"
