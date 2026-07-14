#!/usr/bin/env python3
"""企业固定资产台账 — 零依赖单文件服务(Python 标准库 + SQLite)。

启动:  python3 app.py            (默认监听 0.0.0.0:8090)
数据:  DATA_DIR/assets.db (默认 DATA_DIR 为程序目录,SQLite WAL)
备份:  使用在线备份接口生成一致性快照
"""
import csv
import datetime
import glob
import hashlib
import hmac
import io
import json
import math
import os
import re
import secrets
import signal
import sqlite3
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

os.umask(0o077)

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DATA_DIR", BASE)
DB_PATH = os.path.join(DATA_DIR, "assets.db")
INDEX_PATH = os.path.join(BASE, "index.html")
LOGIN_PATH = os.path.join(BASE, "login.html")
BAK_DIR = os.path.join(DATA_DIR, "backups")
BAK_KEEP = max(1, int(os.environ.get("BACKUP_KEEP", "30")))
HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8090"))
STATUS_SET = ("在用", "闲置", "维修中", "已报废")

# ---- 登录认证 ----
ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
INITIAL_ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
COOKIE_NAME = "alsess"
SESSION_DAYS = 30
PW_ITER = 210000                    # PBKDF2-HMAC-SHA256 迭代次数
MAX_BODY_BYTES = 5 * 1024 * 1024
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "").lower() in ("1", "true", "yes")
LOGIN_FAILS = {}                    # ip -> (连续失败次数, 锁定到的时间戳)
LOGIN_LOCK = threading.Lock()

FIELDS = ["name", "category", "brand_model", "serial_no", "purchase_date",
          "price", "location", "user", "status", "note"]
CSV_HEADERS = ["资产编号", "名称", "类别", "品牌型号", "序列号", "购置日期",
               "原值(元)", "存放位置", "使用人", "状态", "备注", "登记时间", "更新时间"]
TEXT_LIMITS = {"name": 200, "category": 100, "brand_model": 200, "serial_no": 200,
               "purchase_date": 10, "location": 200, "user": 100, "status": 20,
               "note": 2000}


def db():
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS assets(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT '其他',
            brand_model TEXT DEFAULT '',
            serial_no TEXT DEFAULT '',
            purchase_date TEXT DEFAULT '',
            price REAL DEFAULT 0,
            location TEXT DEFAULT '',
            user TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT '在用',
            note TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS logs(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            asset_id INTEGER,
            asset_code TEXT,
            asset_name TEXT,
            action TEXT,
            detail TEXT,
            ts TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS config(
            k TEXT PRIMARY KEY,
            v TEXT
        );
        CREATE TABLE IF NOT EXISTS sessions(
            token_hash TEXT PRIMARY KEY,
            created_at TEXT NOT NULL,
            expires_at REAL NOT NULL
        );
        """)
        columns = {r["name"] for r in c.execute("PRAGMA table_info(logs)")}
        if "asset_id" not in columns:
            c.execute("ALTER TABLE logs ADD COLUMN asset_id INTEGER")
        c.execute("CREATE INDEX IF NOT EXISTS idx_logs_asset_id ON logs(asset_id, id DESC)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_logs_asset_code ON logs(asset_code, id DESC)")


def hash_pw(pw, salt_hex, iters=PW_ITER):
    return hashlib.pbkdf2_hmac("sha256", str(pw).encode("utf-8"),
                               bytes.fromhex(salt_hex), iters).hex()


def set_password(pw):
    """设置/修改密码;同时清空全部会话(改密码=所有已登录端下线)。"""
    salt = secrets.token_hex(16)
    with db() as c:
        c.execute("INSERT OR REPLACE INTO config(k,v) VALUES('pw_salt',?)", (salt,))
        c.execute("INSERT OR REPLACE INTO config(k,v) VALUES('pw_hash',?)", (hash_pw(pw, salt),))
        c.execute("DELETE FROM sessions")


def ensure_password():
    with db() as c:
        has = c.execute("SELECT 1 FROM config WHERE k='pw_hash'").fetchone()
    if not has:
        password = INITIAL_ADMIN_PASSWORD or secrets.token_urlsafe(15)
        if len(password) < 8:
            raise RuntimeError("ADMIN_PASSWORD 至少需要 8 位")
        set_password(password)
        print("已初始化管理员账号。用户名: %s" % ADMIN_USER)
        if not INITIAL_ADMIN_PASSWORD:
            print("一次性初始密码: %s" % password)
        print("请登录后立即修改密码。")


def verify_password(pw):
    with db() as c:
        rows = c.execute("SELECT k,v FROM config WHERE k IN ('pw_salt','pw_hash')").fetchall()
    cfg = {r["k"]: r["v"] for r in rows}
    if "pw_salt" not in cfg or "pw_hash" not in cfg:
        return False
    return hmac.compare_digest(hash_pw(pw, cfg["pw_salt"]), cfg["pw_hash"])


def create_session():
    token = secrets.token_hex(32)
    th = hashlib.sha256(token.encode()).hexdigest()
    with db() as c:
        c.execute("DELETE FROM sessions WHERE expires_at < ?", (time.time(),))
        c.execute("INSERT INTO sessions(token_hash,created_at,expires_at) VALUES(?,?,?)",
                  (th, now(), time.time() + SESSION_DAYS * 86400))
    return token


def session_valid(token):
    if not token:
        return False
    th = hashlib.sha256(token.encode()).hexdigest()
    with db() as c:
        r = c.execute("SELECT expires_at FROM sessions WHERE token_hash=?", (th,)).fetchone()
    return bool(r and r["expires_at"] > time.time())


def drop_session(token):
    if token:
        th = hashlib.sha256(token.encode()).hexdigest()
        with db() as c:
            c.execute("DELETE FROM sessions WHERE token_hash=?", (th,))


def now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def gen_code(c):
    """资产编号 ZC<年>-<4位流水>,按年独立递增。"""
    prefix = "ZC%d-" % datetime.date.today().year
    rows = c.execute("SELECT code FROM assets WHERE code LIKE ?", (prefix + "%",)).fetchall()
    numbers = []
    pattern = re.compile(r"^%s(\d+)$" % re.escape(prefix))
    for row in rows:
        match = pattern.match(row["code"])
        if match:
            numbers.append(int(match.group(1)))
    n = max(numbers, default=0) + 1
    return "%s%04d" % (prefix, n)


def add_log(c, code, name, action, detail="", asset_id=None):
    c.execute("INSERT INTO logs(asset_id,asset_code,asset_name,action,detail,ts) VALUES(?,?,?,?,?,?)",
              (asset_id, code, name, action, detail, now()))


def clean_payload(data):
    out = {}
    for f in FIELDS:
        v = data.get(f, "")
        if f == "price":
            try:
                out[f] = round(float(v or 0), 2)
            except (TypeError, ValueError):
                raise ValueError("原值必须是数字")
        else:
            out[f] = str(v or "").strip()
            if len(out[f]) > TEXT_LIMITS[f]:
                raise ValueError("%s 内容过长" % f)
    if not out["name"]:
        raise ValueError("资产名称不能为空")
    if not out["category"]:
        out["category"] = "其他"
    if not out["status"]:
        out["status"] = "在用"
    if out["status"] not in STATUS_SET:
        raise ValueError("资产状态不合法")
    if out["purchase_date"]:
        try:
            datetime.date.fromisoformat(out["purchase_date"])
        except ValueError:
            raise ValueError("购置日期必须是有效的 YYYY-MM-DD 日期")
    if not math.isfinite(out["price"]) or out["price"] < 0:
        raise ValueError("原值必须是大于或等于 0 的数字")
    return out


def clean_code(value):
    code = str(value or "").strip()
    if len(code) > 120 or any(ord(ch) < 32 for ch in code):
        raise ValueError("资产编号不合法")
    return code


def insert_asset(c, code, data, t):
    cursor = c.execute("""INSERT INTO assets(code,name,category,brand_model,serial_no,
                           purchase_date,price,location,user,status,note,created_at,updated_at)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (code, data["name"], data["category"], data["brand_model"],
                        data["serial_no"], data["purchase_date"], data["price"],
                        data["location"], data["user"], data["status"], data["note"], t, t))
    return cursor.lastrowid


def csv_safe(value):
    """避免 CSV 在 Excel 中打开时把用户输入当成公式执行。"""
    text = str(value if value is not None else "")
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


def norm_date(s):
    """把 2024/3/15、2024.3.15、2024年3月15日、20240315 之类归一成 2024-03-15。"""
    s = str(s or "").strip().replace("/", "-").replace(".", "-") \
        .replace("年", "-").replace("月", "-").replace("日", "")
    m = re.match(r"^(\d{4})-?(\d{1,2})-?(\d{1,2})$", s)
    return "%04d-%02d-%02d" % (int(m[1]), int(m[2]), int(m[3])) if m else s


def clean_price(s):
    return re.sub(r"[^\d.\-]", "", str(s or ""))


# 导入表头 → 字段(先去括号精确匹配,再按包含关键词匹配)
H_MAP = {"资产编号": "code", "编号": "code", "条码": "code",
         "资产名称": "name", "名称": "name",
         "类别": "category", "分类": "category",
         "品牌型号": "brand_model", "型号": "brand_model", "品牌": "brand_model",
         "序列号": "serial_no", "SN": "serial_no", "sn": "serial_no",
         "购置日期": "purchase_date", "购买日期": "purchase_date", "日期": "purchase_date",
         "原值": "price", "价格": "price", "金额": "price", "单价": "price",
         "存放位置": "location", "位置": "location", "地点": "location",
         "使用人": "user", "责任人": "user", "领用人": "user",
         "状态": "status", "备注": "note", "说明": "note"}


def match_header(h):
    h2 = re.sub(r"[((].*", "", str(h)).strip()
    if h2 in H_MAP:
        return H_MAP[h2]
    for k, f in H_MAP.items():
        if k in h:
            return f
    return None


def backup_db(reason="daily"):
    """SQLite 在线备份到 backups/,保留最近 BAK_KEEP 份。"""
    os.makedirs(BAK_DIR, exist_ok=True)
    dst = os.path.join(BAK_DIR, "assets-%s-%s.db" %
                       (datetime.datetime.now().strftime("%Y%m%d-%H%M%S"), reason))
    src, d = sqlite3.connect(DB_PATH), sqlite3.connect(dst)
    try:
        src.backup(d)
    finally:
        src.close(); d.close()
    try:
        os.chmod(dst, 0o600)
    except OSError:
        pass
    for f in sorted(glob.glob(os.path.join(BAK_DIR, "assets-*.db")))[:-BAK_KEEP]:
        os.remove(f)
    return dst


def backup_loop():
    while True:
        time.sleep(86400)
        try:
            backup_db()
        except Exception as exc:
            print("每日备份失败:", exc, flush=True)


def diff_detail(old, new):
    labels = dict(zip(FIELDS, ["名称", "类别", "品牌型号", "序列号", "购置日期",
                               "原值", "存放位置", "使用人", "状态", "备注"]))
    parts = []
    for f in FIELDS:
        ov, nv = old[f], new[f]
        if f == "price":
            ov, nv = float(ov or 0), float(nv or 0)
        if ov != nv:
            parts.append("%s: %s → %s" % (labels[f], ov if ov != "" else "(空)",
                                          nv if nv != "" else "(空)"))
    return "; ".join(parts)


class Handler(BaseHTTPRequestHandler):
    server_version = "AssetLedger/1.0"

    def log_message(self, fmt, *args):
        pass  # 静默访问日志

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        super().end_headers()

    # ---- 响应辅助 ----
    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_err(self, msg, status=400):
        self.send_json({"error": msg}, status)

    def read_json(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            raise ValueError("Content-Length 不合法")
        if length < 0 or length > MAX_BODY_BYTES:
            raise ValueError("请求内容过大")
        return json.loads(self.rfile.read(length).decode("utf-8")) if length else {}

    def send_html(self, path):
        try:
            with open(path, "rb") as f:
                body = f.read()
        except OSError:
            return self.send_err(os.path.basename(path) + " 缺失", 500)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def redirect(self, to):
        self.send_response(302)
        self.send_header("Location", to)
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ---- 认证 ----
    def get_token(self):
        try:
            ck = SimpleCookie(self.headers.get("Cookie", ""))
            return ck[COOKIE_NAME].value if COOKIE_NAME in ck else None
        except Exception:
            return None

    def authed(self):
        return session_valid(self.get_token())

    def guard_page(self):
        """页面请求:未登录 → 302 /login。返回 True 表示已拦截。"""
        if self.authed():
            return False
        self.redirect("/login")
        return True

    def guard_api(self):
        """API 请求:未登录 → 401。返回 True 表示已拦截。"""
        if self.authed():
            return False
        self.send_json({"error": "未登录或登录已过期"}, 401)
        return True

    # ---- 路由 ----
    def do_GET(self):
        p = urlparse(self.path)
        if p.path == "/login":
            if self.authed():
                return self.redirect("/")
            return self.send_html(LOGIN_PATH)
        if p.path in ("/", "/index.html"):
            if self.guard_page():
                return
            return self.send_html(INDEX_PATH)
        if self.guard_api():
            return
        if p.path == "/api/assets":
            with db() as c:
                rows = [dict(r) for r in c.execute(
                    "SELECT * FROM assets ORDER BY code DESC").fetchall()]
            self.send_json(rows)
        elif p.path == "/api/logs":
            q = parse_qs(p.query)
            try:
                limit = max(1, min(int(q.get("limit", ["30"])[0]), 500))
            except ValueError:
                return self.send_err("limit 参数不合法")
            code = q.get("code", [None])[0]
            try:
                asset_id = int(q.get("id", ["0"])[0]) or None
            except ValueError:
                return self.send_err("id 参数不合法")
            with db() as c:
                if asset_id:
                    rows = [dict(r) for r in c.execute(
                        "SELECT * FROM logs WHERE asset_id=? ORDER BY id DESC LIMIT ?",
                        (asset_id, limit)).fetchall()]
                elif code:
                    rows = [dict(r) for r in c.execute(
                        "SELECT * FROM logs WHERE asset_code=? ORDER BY id DESC LIMIT ?",
                        (code, limit)).fetchall()]
                else:
                    rows = [dict(r) for r in c.execute(
                        "SELECT * FROM logs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
            self.send_json(rows)
        elif p.path == "/api/export.csv":
            with db() as c:
                rows = c.execute("SELECT * FROM assets ORDER BY code").fetchall()
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(CSV_HEADERS)
            for r in rows:
                w.writerow([csv_safe(r[k]) for k in
                            ("code", "name", "category", "brand_model", "serial_no",
                             "purchase_date", "price", "location", "user", "status",
                             "note", "created_at", "updated_at")])
            body = ("﻿" + buf.getvalue()).encode("utf-8")  # BOM 让 Excel 识别 UTF-8
            fname = "assets_%s.csv" % datetime.date.today().strftime("%Y%m%d")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % fname)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif p.path == "/api/template.csv":
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["编号(有条码填条码,留空自动生成)", "名称(必填)", "类别", "品牌型号",
                        "序列号", "购置日期", "原值(元)", "存放位置", "使用人", "状态", "备注"])
            w.writerow(["", "示例-联想台式电脑(此行导入时自动跳过)", "台式电脑",
                        "ThinkCentre M760t", "PC123ABC", "2026-01-15", "4599",
                        "办公室201", "张三", "在用", "只有名称必填,其他都可以空着"])
            body = ("﻿" + buf.getvalue()).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="import_template.csv"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_err("not found", 404)

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/login":
            return self.post_login()
        if self.guard_api():
            return
        if path == "/api/logout":
            return self.post_logout()
        if path == "/api/password":
            return self.post_password()
        if path == "/api/assets":
            return self.post_asset()
        if path == "/api/import":
            return self.post_import()
        self.send_err("not found", 404)

    def post_login(self):
        ip = self.client_address[0]
        t = time.time()
        with LOGIN_LOCK:
            cnt, until = LOGIN_FAILS.get(ip, (0, 0))
            if t < until:
                return self.send_err("试错次数太多,请 %d 秒后再试" % int(until - t + 1), 429)
        try:
            raw = self.read_json()
            user = str(raw.get("username", "")).strip()
            pw = str(raw.get("password", ""))
        except Exception:
            return self.send_err("请求不合法")
        if user == ADMIN_USER and verify_password(pw):
            with LOGIN_LOCK:
                LOGIN_FAILS.pop(ip, None)
            token = create_session()
            with db() as c:
                add_log(c, "", "", "登录", "来自 %s" % ip)
            body = json.dumps({"ok": True}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            secure = "; Secure" if COOKIE_SECURE else ""
            self.send_header("Set-Cookie", "%s=%s; Path=/; Max-Age=%d; HttpOnly; SameSite=Lax%s"
                             % (COOKIE_NAME, token, SESSION_DAYS * 86400, secure))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            with LOGIN_LOCK:
                cnt += 1
                if cnt >= 5:
                    LOGIN_FAILS[ip] = (0, t + 60)
                else:
                    LOGIN_FAILS[ip] = (cnt, 0)
            left = max(5 - cnt, 0)
            msg = "用户名或密码不对"
            if cnt >= 5:
                msg += ",已锁定 1 分钟"
            elif cnt >= 3:
                msg += "(再错 %d 次将锁定 1 分钟)" % left
            self.send_err(msg, 401)

    def post_logout(self):
        drop_session(self.get_token())
        body = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        secure = "; Secure" if COOKIE_SECURE else ""
        self.send_header("Set-Cookie", "%s=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax%s"
                         % (COOKIE_NAME, secure))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def post_password(self):
        try:
            raw = self.read_json()
            old, new = str(raw.get("old", "")), str(raw.get("new", ""))
        except Exception:
            return self.send_err("请求不合法")
        if not verify_password(old):
            return self.send_err("旧密码不对")
        if len(new) < 6:
            return self.send_err("新密码至少 6 位")
        set_password(new)   # 内部会清空全部会话
        with db() as c:
            add_log(c, "", "", "改密码", "来自 %s" % self.client_address[0])
        self.send_json({"ok": True, "relogin": True})

    def post_asset(self):
        try:
            raw = self.read_json()
            data = clean_payload(raw)
        except ValueError as e:
            return self.send_err(str(e))
        except Exception:
            return self.send_err("请求体不是合法 JSON")
        try:
            custom_code = clean_code(raw.get("code", ""))
        except ValueError as e:
            return self.send_err(str(e))
        try:
            qty = max(1, min(int(raw.get("qty") or 1), 99))
        except (TypeError, ValueError):
            qty = 1
        if custom_code:
            qty = 1  # 条码唯一,不能连号
        codes = []
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            if custom_code and c.execute("SELECT 1 FROM assets WHERE code=?",
                                         (custom_code,)).fetchone():
                return self.send_err("编号 %s 已存在(该条码已登记过)" % custom_code)
            t = now()
            for _ in range(qty):
                code = custom_code or gen_code(c)
                asset_id = insert_asset(c, code, data, t)
                add_log(c, code, data["name"], "新增", asset_id=asset_id)
                codes.append(code)
        self.send_json({"count": len(codes), "codes": codes}, 201)

    def post_import(self):
        try:
            text = str(self.read_json().get("csv", ""))
        except Exception:
            return self.send_err("请求不合法")
        rows = [r for r in csv.reader(io.StringIO(text)) if any(x.strip() for x in r)]
        if len(rows) < 2:
            return self.send_err("文件里没有数据行(第一行应是表头,从第二行开始是资产)")
        if len(rows) > 2001:
            return self.send_err("单次最多导入 2000 行,请分批")
        header = [h.strip().lstrip("﻿") for h in rows[0]]
        colmap = {}
        for i, h in enumerate(header):
            f = match_header(h)
            if f and f not in colmap:
                colmap[f] = i
        if "name" not in colmap:
            return self.send_err("表头里找不到「名称」列——请先下载模板,按模板的表头填写")
        ok, skipped, fails = 0, 0, []
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            t = now()
            for ln, r in enumerate(rows[1:], start=2):
                if len(r) != len(header):
                    fails.append({"line": ln, "reason":
                                  "这行有 %d 列,和表头 %d 列对不上(多半是某格里有英文逗号,"
                                  "在 Excel 里检查后重导)" % (len(r), len(header))})
                    continue
                def get(f):
                    i = colmap.get(f, -1)
                    return r[i].strip() if 0 <= i < len(r) else ""
                name = get("name")
                if not name:
                    fails.append({"line": ln, "reason": "名称为空"})
                    continue
                if name.startswith("示例") or "(示例" in name or "(示例" in name:
                    skipped += 1
                    continue
                raw = {f: get(f) for f in FIELDS}
                raw["purchase_date"] = norm_date(raw["purchase_date"])
                raw["price"] = clean_price(raw["price"])
                if raw["status"] not in STATUS_SET:
                    raw["status"] = "在用"
                try:
                    data = clean_payload(raw)
                except ValueError as e:
                    fails.append({"line": ln, "reason": str(e)})
                    continue
                try:
                    code = clean_code(get("code"))
                except ValueError as e:
                    fails.append({"line": ln, "reason": str(e)})
                    continue
                if code and c.execute("SELECT 1 FROM assets WHERE code=?", (code,)).fetchone():
                    fails.append({"line": ln, "reason": "编号 %s 已存在" % code})
                    continue
                if not code:
                    code = gen_code(c)
                asset_id = insert_asset(c, code, data, t)
                add_log(c, code, name, "导入", asset_id=asset_id)
                ok += 1
        self.send_json({"ok": ok, "skipped": skipped, "fail": fails})

    def do_PUT(self):
        if self.guard_api():
            return
        p = urlparse(self.path).path
        if not p.startswith("/api/assets/"):
            return self.send_err("not found", 404)
        try:
            aid = int(p.rsplit("/", 1)[1])
            raw = self.read_json()
            data = clean_payload(raw)
        except ValueError as e:
            return self.send_err(str(e))
        except Exception:
            return self.send_err("请求不合法")
        with db() as c:
            old = c.execute("SELECT * FROM assets WHERE id=?", (aid,)).fetchone()
            if not old:
                return self.send_err("资产不存在", 404)
            try:
                new_code = clean_code(raw.get("code", "")) or old["code"]
            except ValueError as e:
                return self.send_err(str(e))
            if new_code != old["code"] and c.execute(
                    "SELECT 1 FROM assets WHERE code=? AND id<>?", (new_code, aid)).fetchone():
                return self.send_err("编号 %s 已存在(该条码已登记过)" % new_code)
            detail = diff_detail(old, data)
            if new_code != old["code"]:
                detail = ("编号: %s → %s" % (old["code"], new_code)) + ("; " + detail if detail else "")
            c.execute("""UPDATE assets SET code=?,name=?,category=?,brand_model=?,serial_no=?,
                         purchase_date=?,price=?,location=?,user=?,status=?,note=?,updated_at=?
                         WHERE id=?""",
                      (new_code, data["name"], data["category"], data["brand_model"], data["serial_no"],
                       data["purchase_date"], data["price"], data["location"], data["user"],
                       data["status"], data["note"], now(), aid))
            if detail:
                add_log(c, new_code, data["name"], "修改", detail, aid)
            row = dict(c.execute("SELECT * FROM assets WHERE id=?", (aid,)).fetchone())
        self.send_json(row)

    def do_DELETE(self):
        if self.guard_api():
            return
        p = urlparse(self.path).path
        if not p.startswith("/api/assets/"):
            return self.send_err("not found", 404)
        try:
            aid = int(p.rsplit("/", 1)[1])
        except ValueError:
            return self.send_err("id 不合法")
        with db() as c:
            old = c.execute("SELECT * FROM assets WHERE id=?", (aid,)).fetchone()
            if not old:
                return self.send_err("资产不存在", 404)
            c.execute("DELETE FROM assets WHERE id=?", (aid,))
            add_log(c, old["code"], old["name"], "删除", asset_id=aid)
        self.send_json({"ok": True})


if __name__ == "__main__":
    init_db()
    ensure_password()
    try:
        backup_db("startup")
    except Exception as e:
        print("启动备份失败(不影响运行):", e)
    threading.Thread(target=backup_loop, daemon=True).start()
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=srv.shutdown).start())
    signal.signal(signal.SIGINT, lambda *_: threading.Thread(target=srv.shutdown).start())
    print("固定资产台账已启动: http://%s:%d/  (数据库: %s)" % (HOST, PORT, DB_PATH))
    try:
        srv.serve_forever()
    finally:
        srv.server_close()
