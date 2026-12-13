#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回收设备串码查询与分拣工具 — Python 3 标准库 only + SQLite.
Run: python3 server.py --host 127.0.0.1 --port 18095
Env (all optional):
  RECYCLE_DATA_DIR      data directory (default: ./data next to this file)
  RECYCLE_BASE_PATH     mount prefix, e.g. /recycle (default: served at /)
  RECYCLE_CORS_ORIGINS  comma-separated cross-origin allowlist,
                        e.g. https://example.com,https://www.example.com
                        (default: empty = same-origin only)
  RECYCLE_COOKIE_DOMAIN session cookie Domain, e.g. .example.com
                        (default: empty = host-only cookie)
  RECYCLE_COOKIE_SECURE set to 1 to add "; Secure" (HTTPS deployments)
  RECYCLE_ADMIN_PHONE   phone number of the seeded admin (first run only)
  RECYCLE_ADMIN_PASSWORD password of the seeded admin (first run only)
"""
import os, sys, json, re, hashlib, secrets, sqlite3, argparse, math, struct, zlib, binascii
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

DATA_DIR = os.environ.get("RECYCLE_DATA_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
BASE_PATH = os.environ.get("RECYCLE_BASE_PATH", "").rstrip("/")
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
os.makedirs(DATA_DIR, exist_ok=True)
DB = os.path.join(DATA_DIR, "recycle.db")
COOKIE_NAME = "recycle_sess"
COOKIE_PATH = (BASE_PATH or "") + "/"
if not COOKIE_PATH.startswith("/"):
    COOKIE_PATH = "/" + COOKIE_PATH
# Optional cross-origin allowlist (comma-separated env var). Only needed if
# the frontend page and this API are served from different origins, e.g.
# RECYCLE_CORS_ORIGINS=https://example.com,https://www.example.com
# Default is empty: same-origin only, no CORS headers are emitted.
CORS_ORIGINS = tuple(
    o.strip() for o in os.environ.get("RECYCLE_CORS_ORIGINS", "").split(",") if o.strip()
)
# Optional session-cookie Domain, e.g. RECYCLE_COOKIE_DOMAIN=.example.com
# (needed only when the same session must be shared across subdomains).
# Default empty: host-only cookie.
COOKIE_DOMAIN = os.environ.get("RECYCLE_COOKIE_DOMAIN", "").strip()
COOKIE_SECURE = os.environ.get("RECYCLE_COOKIE_SECURE", "").strip() in ("1", "true", "yes")
# Seeded admin (created on first run only, when the users table is empty).
SEED_ADMIN_PHONE = os.environ.get("RECYCLE_ADMIN_PHONE") or "13800000000"

def hash_pw(pw, salt):
    return hashlib.pbkdf2_hmac('sha256', pw.encode(), salt.encode(), 200000).hex()

def db():
    c = sqlite3.connect(DB, timeout=30, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c

def migrate_per_user_boxes(c):
    """One-time migration (2026-11-24): box_state and box_history become
    per-user (keyed by user_id + group_name), and box_seq is re-numbered per
    (group, box, packed_by) so each account's items in a box are 1..N.
    Idempotent: returns False (does nothing) once the new schema is present.
    Each account's current box becomes the box of its most recent packed item
    in that group; an account with no packed items in a group gets no row
    (its current box defaults to "1" on first scan, as before)."""
    cols_state = {r[1] for r in c.execute("PRAGMA table_info(box_state)")}
    if "user_id" in cols_state:
        return False
    c.execute(
        "CREATE TABLE box_state_new(group_name TEXT, user_id INTEGER, "
        "current_box_no TEXT, updated_by INTEGER, updated_at TEXT, "
        "PRIMARY KEY(group_name, user_id))")
    c.execute(
        "INSERT INTO box_state_new(group_name, user_id, current_box_no, updated_by, updated_at) "
        "SELECT p.group_name, p.packed_by, p.box_no, p.packed_by, p.packed_at "
        "FROM packed_items p "
        "WHERE p.rowid = ("
        "  SELECT p2.rowid FROM packed_items p2 "
        "  WHERE p2.packed_by = p.packed_by AND p2.group_name = p.group_name "
        "  ORDER BY p2.packed_at DESC, p2.rowid DESC LIMIT 1)")
    c.execute("DROP TABLE box_state")
    c.execute("ALTER TABLE box_state_new RENAME TO box_state")
    c.execute(
        "CREATE TABLE box_history_new(user_id INTEGER, group_name TEXT, box_no TEXT, "
        "updated_at TEXT, PRIMARY KEY(user_id, group_name, box_no))")
    c.execute(
        "INSERT INTO box_history_new(user_id, group_name, box_no, updated_at) "
        "SELECT DISTINCT p.packed_by, h.group_name, h.box_no, h.updated_at "
        "FROM box_history h "
        "JOIN packed_items p ON p.group_name = h.group_name AND p.box_no = h.box_no")
    c.execute("DROP TABLE box_history")
    c.execute("ALTER TABLE box_history_new RENAME TO box_history")
    rows = c.execute(
        "SELECT serial, group_name, box_no, packed_by FROM packed_items "
        "ORDER BY group_name, box_no, packed_by, box_seq ASC, serial ASC").fetchall()
    from collections import defaultdict
    groups = defaultdict(list)
    for r in rows:
        groups[(r["group_name"], r["box_no"], r["packed_by"])].append(r["serial"])
    for (g, b, u), serials in groups.items():
        for i, s in enumerate(serials, 1):
            c.execute("UPDATE packed_items SET box_seq=? WHERE serial=?", (i, s))
            rec = c.execute(
                "SELECT id FROM scan_records WHERE serial=? AND result='found' "
                "ORDER BY scanned_at DESC, id DESC LIMIT 1", (s,)).fetchone()
            if rec:
                c.execute("UPDATE scan_records SET box_seq=? WHERE id=?", (i, rec["id"]))
    return True

def init_db():
    c = db()
    c.execute("PRAGMA journal_mode=WAL")
    cur = c.cursor()
    cur.executescript("""
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY AUTOINCREMENT, phone TEXT UNIQUE, name TEXT, pw_hash TEXT, salt TEXT, role TEXT DEFAULT 'user', active INTEGER DEFAULT 1, created_at TEXT);
    CREATE TABLE IF NOT EXISTS devices(serial TEXT PRIMARY KEY, device_type TEXT, device_model TEXT, supplier TEXT, status TEXT, remark TEXT, source_sheet TEXT, source_file TEXT, import_batch_id INTEGER, created_at TEXT, updated_at TEXT);
    CREATE TABLE IF NOT EXISTS import_batches(id INTEGER PRIMARY KEY AUTOINCREMENT, filename TEXT, sheet_name TEXT, imported_by INTEGER, imported_at TEXT, total_rows INTEGER, valid_rows INTEGER, dup_within INTEGER, dup_overwrite INTEGER, skipped_empty INTEGER, skipped_invalid INTEGER);
    CREATE TABLE IF NOT EXISTS scan_records(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, serial TEXT, result TEXT, group_name TEXT, box_no TEXT, box_seq INTEGER, supplier TEXT, remark TEXT, scanned_at TEXT, date TEXT);
    CREATE TABLE IF NOT EXISTS daily_stats(user_id INTEGER, date TEXT, total INTEGER DEFAULT 0, success INTEGER DEFAULT 0, PRIMARY KEY(user_id, date));
    CREATE TABLE IF NOT EXISTS box_state(group_name TEXT, user_id INTEGER, current_box_no TEXT, updated_by INTEGER, updated_at TEXT, PRIMARY KEY(group_name, user_id));
    CREATE TABLE IF NOT EXISTS packed_items(serial TEXT PRIMARY KEY, group_name TEXT, box_no TEXT, box_seq INTEGER, packed_by INTEGER, packed_at TEXT);
    CREATE TABLE IF NOT EXISTS box_history(user_id INTEGER, group_name TEXT, box_no TEXT, updated_at TEXT, PRIMARY KEY(user_id, group_name, box_no));
    CREATE TABLE IF NOT EXISTS persistent_sessions(token_hash TEXT PRIMARY KEY, user_id INTEGER, created_at TEXT, expires_at TEXT);
    CREATE INDEX IF NOT EXISTS idx_scan_user_date ON scan_records(user_id, date);
    CREATE INDEX IF NOT EXISTS idx_scan_date ON scan_records(date);
    CREATE INDEX IF NOT EXISTS idx_packed_group_box ON packed_items(group_name, box_no);
    """)
    c.commit()
    # Per-user boxes (2026-11-24): migrate the old global box_state/box_history
    # to per-user tables on first start after the upgrade. No-op once migrated.
    migrate_per_user_boxes(c)
    c.commit()
    # Migration: keep the original import row (extra Excel columns) on devices, so the
    # Excel export can reproduce the original columns (mirrors the original tool's __raw).
    dcols = {r[1] for r in cur.execute("PRAGMA table_info(devices)")}
    if "raw_json" not in dcols:
        cur.execute("ALTER TABLE devices ADD COLUMN raw_json TEXT")
    c.commit()
    # Migration: extra columns on scan_records for the export / correction features.
    cols = {r[1] for r in cur.execute("PRAGMA table_info(scan_records)")}
    for col, ddl in (
        ("box_label", "TEXT"),
        ("device_type", "TEXT"),
        ("device_model", "TEXT"),
        ("status", "TEXT"),
        ("raw_scan", "TEXT"),
        ("match_type", "TEXT"),
    ):
        if col not in cols:
            cur.execute("ALTER TABLE scan_records ADD COLUMN %s %s" % (col, ddl))
    c.commit()
    # Seed ONE admin only when no users exist yet.
    if not cur.execute("SELECT id FROM users LIMIT 1").fetchone():
        salt = secrets.token_hex(16)
        h = hash_pw(os.environ.get("RECYCLE_ADMIN_PASSWORD") or "Demo@2026", salt)
        cur.execute(
            "INSERT INTO users(phone,name,pw_hash,salt,role,active,created_at) VALUES(?,?,?,?, 'admin',1,?)",
            (SEED_ADMIN_PHONE, "管理员", h, salt, datetime.now().isoformat()))
        c.commit()
        print("Seeded default admin. Change its password immediately.", flush=True)
    c.close()

# ---------------- captcha (pure-Python PNG, no PIL) ----------------
CAPTCHAS = {}
CAPTCHA_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

def captcha_new():
    now = datetime.now()
    for k in list(CAPTCHAS):
        if CAPTCHAS[k][1] < now:
            del CAPTCHAS[k]
    code = "".join(secrets.choice(CAPTCHA_CHARS) for _ in range(5))
    tok = secrets.token_urlsafe(16)
    CAPTCHAS[tok] = (code, now + timedelta(minutes=5))
    return tok, code

def captcha_check(tok, submitted):
    if not tok or tok not in CAPTCHAS:
        return False
    code, exp = CAPTCHAS.pop(tok)
    if datetime.now() > exp:
        return False
    return (submitted or "").strip().upper() == code

CAPTCHA_FONT={
"A":["01110","10001","10001","11111","10001","10001","10001"],
"B":["11110","10001","10001","11110","10001","10001","11110"],
"C":["01110","10001","10000","10000","10000","10001","01110"],
"D":["11110","10001","10001","10001","10001","10001","11110"],
"E":["11111","10000","10000","11110","10000","10000","11111"],
"F":["11111","10000","10000","11110","10000","10000","10000"],
"G":["01110","10001","10000","10111","10001","10001","01111"],
"H":["10001","10001","10001","11111","10001","10001","10001"],
"I":["01110","00100","00100","00100","00100","00100","01110"],
"J":["00111","00010","00010","00010","00010","10010","01100"],
"K":["10001","10010","10100","11000","10100","10010","10001"],
"L":["10000","10000","10000","10000","10000","10000","11111"],
"M":["10001","11011","10101","10101","10001","10001","10001"],
"N":["10001","11001","10101","10011","10001","10001","10001"],
"O":["01110","10001","10001","10001","10001","10001","01110"],
"P":["11110","10001","10001","11110","10000","10000","10000"],
"Q":["01110","10001","10001","10001","10101","10010","01101"],
"R":["11110","10001","10001","11110","10100","10010","10001"],
"S":["01111","10000","10000","01110","00001","00001","11110"],
"T":["11111","00100","00100","00100","00100","00100","00100"],
"U":["10001","10001","10001","10001","10001","10001","01110"],
"V":["10001","10001","10001","10001","10001","01010","00100"],
"W":["10001","10001","10001","10101","10101","10101","01010"],
"X":["10001","10001","01010","00100","01010","10001","10001"],
"Y":["10001","10001","01010","00100","00100","00100","00100"],
"Z":["11111","00001","00010","00100","01000","10000","11111"],
"2":["01110","10001","00001","00110","01000","10000","11111"],
"3":["11110","00001","00001","01110","00001","00001","11110"],
"4":["00010","00110","01010","10010","11111","00010","00010"],
"5":["11111","10000","11110","00001","00001","10001","01110"],
"6":["00110","01000","10000","11110","10001","10001","01110"],
"7":["11111","00001","00010","00100","01000","01000","01000"],
"8":["01110","10001","10001","01110","10001","10001","01110"],
"9":["01110","10001","10001","01111","00001","00010","01100"],
}

def _png_chunk(typ, data):
    return struct.pack(">I", len(data)) + typ + data + struct.pack(">I", binascii.crc32(typ + data) & 0xffffffff)

def captcha_png(code):
    W, H = 170, 60
    BG = (248, 250, 252)
    pix = [[BG for _ in range(W)] for _ in range(H)]
    def setp(x, y, col):
        if 0 <= x < W and 0 <= y < H:
            pix[y][x] = col
    def line(x1, y1, x2, y2, col):
        n = max(abs(x2 - x1), abs(y2 - y1), 1)
        for i in range(n + 1):
            setp(int(x1 + (x2 - x1) * i / n), int(y1 + (y2 - y1) * i / n), col)
    for _ in range(180):
        setp(secrets.randbelow(W), secrets.randbelow(H), (203, 213, 225))
    for _ in range(4):
        line(secrets.randbelow(W), secrets.randbelow(H), secrets.randbelow(W), secrets.randbelow(H), (148, 163, 184))
    dark = [(22, 119, 255), (124, 58, 237), (185, 28, 28), (15, 118, 110), (17, 24, 39)]
    phase = secrets.randbelow(628) / 100.0
    for i, ch in enumerate(code):
        glyph = CAPTCHA_FONT[ch]
        col = dark[secrets.randbelow(len(dark))]
        x0 = 12 + i * 30
        y0 = 12 + secrets.randbelow(9)
        for r in range(7):
            for cc in range(5):
                if glyph[r][cc] == "1":
                    wave = int(1.0 * math.sin((x0 + cc * 3) / 8.0 + phase))
                    for dx in range(3):
                        for dy in range(3):
                            setp(x0 + cc * 3 + dx, y0 + r * 3 + dy + wave, col)
    raw = b"".join(b"\x00" + b"".join(bytes(px) for px in row) for row in pix)
    ihdr = struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", zlib.compress(raw, 9)) + _png_chunk(b"IEND", b"")

# ---------------- sessions ----------------
SESSIONS = {}

def _midnight_today():
    return datetime.combine(date.today() + timedelta(days=1), datetime.min.time())

def _session_cookie(tok, max_age=None):
    c = COOKIE_NAME + "=" + tok + "; HttpOnly; Path=" + COOKIE_PATH
    if COOKIE_DOMAIN:
        c += "; Domain=" + COOKIE_DOMAIN
    c += "; SameSite=Lax"
    if COOKIE_SECURE:
        c += "; Secure"
    if max_age is not None:
        c += "; Max-Age=" + str(max_age)
    return c

def need_login(h):
    # 返回 (会话, 命中的 token)。浏览器里可能同时存在旧的 host-only cookie
    # 和新的 Domain cookie（同名 recycle_sess，两个值），逐个 token 试，
    # 取第一个仍有效的；失效的只跳过，不直接否认。
    # 返回 token 是为了让 api_me 重发时用命中的那个，而不是头里的第一个
    # （否则会把已失效的旧 token 重新写回，覆盖掉有效的 Domain cookie）。
    ck = h.headers.get("Cookie") or ""
    toks = re.findall(re.escape(COOKIE_NAME) + r"=([A-Za-z0-9_-]+)", ck)
    for tok in toks:
        s = SESSIONS.get(tok)
        if s:
            exp = s.get("expires_at")
            if exp and datetime.now() > datetime.fromisoformat(exp):
                SESSIONS.pop(tok, None)
                try:
                    c = db()
                    c.execute("DELETE FROM persistent_sessions WHERE token_hash=?", (hashlib.sha256(tok.encode()).hexdigest(),))
                    c.commit()
                    c.close()
                except Exception:
                    pass
                continue
            return s, tok
        try:
            th = hashlib.sha256(tok.encode()).hexdigest()
            c = db()
            row = c.execute("SELECT * FROM persistent_sessions WHERE token_hash=?", (th,)).fetchone()
            if not row:
                c.close()
                continue
            if datetime.now() > datetime.fromisoformat(row["expires_at"]):
                c.execute("DELETE FROM persistent_sessions WHERE token_hash=?", (th,))
                c.commit()
                c.close()
                continue
            u = c.execute("SELECT * FROM users WHERE id=? AND active=1", (row["user_id"],)).fetchone()
            if not u:
                c.close()
                continue
            s = {"user_id": u["id"], "phone": u["phone"], "name": u["name"], "role": u["role"],
                 "expires_at": row["expires_at"], "persistent": True}
            c.close()
            SESSIONS[tok] = s
            return s, tok
        except Exception:
            try:
                c.close()
            except Exception:
                pass
            continue
    return None, None

def public_user(u):
    return {"id": u["id"], "phone": u["phone"], "name": u["name"], "role": u["role"],
            "active": u["active"], "created_at": u["created_at"]}

# ---------------- helpers ----------------
def normalize_mac(v):
    """MAC normalisation (shared rule with the frontend normalizeMac):
    a value is a MAC only if, after removing ':', '-', '.' and spaces, it is
    exactly 12 hex chars; then return it as AA:BB:CC:DD:EE:FF (uppercase).
    Anything else is returned unchanged (already stripped + uppercased)."""
    h = v.replace(":", "").replace("-", "").replace(".", "").replace(" ", "")
    if len(h) == 12 and all(c in "0123456789ABCDEF" for c in h):
        return ":".join(h[i:i + 2] for i in range(0, 12, 2))
    return v

def norm_serial(s):
    return normalize_mac(str(s if s is not None else "").strip().upper())

def parse_scan_content(raw):
    """Parse QR/barcode scan content (mirrors the original standalone tool).
    Extracts cmei=/sn=/andlinksn= from QR payloads; otherwise the raw serial.
    Returns (raw_input, match_value, match_type)."""
    raw = str(raw or "").strip()
    if not raw:
        return "", "", ""
    text = raw.replace("\r", "").replace("\n", "").strip()

    def try_extract(key):
        m = re.search(r"(?:^|[?&;,\s])" + re.escape(key) + r"=([^&;,\s]+)", text, re.IGNORECASE)
        return m.group(1).strip() if m else ""

    for key in ("cmei", "sn", "andlinksn"):
        v = try_extract(key)
        if v:
            return raw, norm_serial(v), key
    return raw, norm_serial(raw), "raw"

SCAN_TYPE_LABEL = {"cmei": "二维码提取 CMEI", "sn": "二维码提取 SN",
                   "andlinksn": "二维码提取 AndlinkSN", "raw": "直接串码"}

def group_name_for_device(dev):
    """Packing group, mirroring the original tool: derived from remark.
    Empty remark -> '无备注'; remark '2年内' -> '2年内_<supplier>'; else the remark itself."""
    remark = (dev["remark"] or "").strip()
    supplier = (dev["supplier"] or "").strip() or "未分厂家"
    if not remark:
        return "无备注"
    if remark == "2年内":
        return "2年内_" + supplier
    return remark

def box_label_for(group, box_no):
    return group + "-箱号" + box_no

def other_user_display(c, user_id):
    """Display name for a user (name if set, else phone)."""
    r = c.execute("SELECT name, phone FROM users WHERE id=?", (user_id,)).fetchone()
    if not r:
        return ""
    return (r["name"] or "").strip() or r["phone"]

def box_in_use_by_other(c, group, box_no, user_id):
    """Return the display name of another account using this box number for
    the group (as its current box, or with packed items in it), or None.
    Each account owns its own boxes; a box number is 'in use' by another
    account when that account either has it as the current box for the group
    or has packed items in it."""
    r = c.execute(
        "SELECT user_id FROM box_state WHERE group_name=? AND current_box_no=? AND user_id<>? LIMIT 1",
        (group, box_no, user_id)).fetchone()
    if r:
        return other_user_display(c, r["user_id"])
    r = c.execute(
        "SELECT packed_by FROM packed_items WHERE group_name=? AND box_no=? AND packed_by<>? LIMIT 1",
        (group, box_no, user_id)).fetchone()
    if r:
        return other_user_display(c, r["packed_by"])
    return None

def user_owns_box(c, user_id, group, box_no):
    """True when the box number belongs to this user for the group: they have
    packed items in it, or it is their current box for the group."""
    r = c.execute(
        "SELECT 1 FROM packed_items WHERE group_name=? AND box_no=? AND packed_by=? LIMIT 1",
        (group, box_no, user_id)).fetchone()
    if r:
        return True
    r = c.execute(
        "SELECT 1 FROM box_state WHERE group_name=? AND user_id=? AND current_box_no=? LIMIT 1",
        (group, user_id, box_no)).fetchone()
    return bool(r)

def remember_box(c, user_id, group, box_no):
    """Record that a box number became current for a user+group (mirrors the
    original tool's per-group historyBoxNos, most recent first, max 20).
    History is per-user: each account remembers only its own boxes."""
    if not group or not box_no:
        return
    now = datetime.now().isoformat()
    c.execute(
        "INSERT INTO box_history(user_id,group_name,box_no,updated_at) VALUES(?,?,?,?) "
        "ON CONFLICT(user_id,group_name,box_no) DO UPDATE SET updated_at=excluded.updated_at",
        (user_id, group, box_no, now))
    rows = c.execute(
        "SELECT box_no FROM box_history WHERE user_id=? AND group_name=? ORDER BY updated_at DESC, box_no DESC",
        (user_id, group)).fetchall()
    for r in rows[20:]:
        c.execute("DELETE FROM box_history WHERE user_id=? AND group_name=? AND box_no=?", (user_id, group, r["box_no"]))

def get_box_history(c, user_id, group):
    """History box numbers for a user+group, most recent first (max 20).
    Explicitly remembered boxes first, then boxes derived from the user's own
    packed items / scan records (so history survives from before this table
    existed)."""
    boxes = []
    seen = set()
    for row in c.execute(
        "SELECT box_no FROM box_history WHERE user_id=? AND group_name=? ORDER BY updated_at DESC, box_no DESC LIMIT 20",
        (user_id, group)):
        boxes.append(row["box_no"])
        seen.add(row["box_no"])
    if len(boxes) < 20:
        for row in c.execute(
            "SELECT box_no, MAX(packed_at) AS t FROM packed_items WHERE group_name=? AND packed_by=? GROUP BY box_no ORDER BY t DESC LIMIT 20",
            (group, user_id)):
            if row["box_no"] not in seen:
                boxes.append(row["box_no"])
                seen.add(row["box_no"])
            if len(boxes) >= 20:
                break
    if len(boxes) < 20:
        for row in c.execute(
            "SELECT box_no, MAX(scanned_at) AS t FROM scan_records WHERE user_id=? AND group_name=? AND result='found' AND box_no<>'' GROUP BY box_no ORDER BY t DESC LIMIT 20",
            (user_id, group)):
            if row["box_no"] not in seen:
                boxes.append(row["box_no"])
                seen.add(row["box_no"])
            if len(boxes) >= 20:
                break
    return boxes[:20]

def move_latest_record_to_box(c, user_id, group, new_box):
    """Move the user's most recent successful scan in `group` into `new_box`
    as its first item (box_seq=1), mirroring the original tool's
    moveLatestRecordToNewBox (setCurrentBoxNo moves the latest record when the
    box number changes). Returns {"serial","oldBoxNo"} for the moved record
    (oldBoxNo is the box it was in before the move), or None if nothing moved.
    Both boxes are re-numbered so box_seq stays contiguous and unique."""
    rec = c.execute(
        "SELECT * FROM scan_records WHERE user_id=? AND result='found' AND group_name=? "
        "ORDER BY scanned_at DESC, id DESC LIMIT 1",
        (user_id, group)).fetchone()
    if not rec:
        return None
    serial = rec["serial"]
    packed = c.execute("SELECT * FROM packed_items WHERE serial=?", (serial,)).fetchone()
    if not packed or packed["group_name"] != group:
        return None
    new_label = box_label_for(group, new_box)
    old_box = packed["box_no"]
    if old_box == new_box:
        # Already in the new box: make it #1. Re-number the user's other items
        # in this box compactly (starting at 2) so sequences stay unique.
        others = c.execute(
            "SELECT serial FROM packed_items WHERE group_name=? AND box_no=? AND packed_by=? AND serial<>? ORDER BY box_seq ASC, serial ASC",
            (group, new_box, user_id, serial)).fetchall()
        for i, r in enumerate(others, 2):
            c.execute("UPDATE packed_items SET box_seq=? WHERE serial=?", (i, r["serial"]))
            rec_i = c.execute(
                "SELECT id FROM scan_records WHERE serial=? AND result='found' ORDER BY scanned_at DESC, id DESC LIMIT 1",
                (r["serial"],)).fetchone()
            if rec_i:
                c.execute("UPDATE scan_records SET box_seq=? WHERE id=?", (i, rec_i["id"]))
        c.execute("UPDATE packed_items SET box_seq=1 WHERE serial=?", (serial,))
        c.execute("UPDATE scan_records SET box_seq=1, box_label=? WHERE id=?", (new_label, rec["id"]))
        return {"serial": serial, "oldBoxNo": old_box}
    else:
        # Shift the new box's existing items down by 1 to make room for #1.
        # Only the current user's items in that box move (each account's box
        # has its own independent sequence).
        others = c.execute(
            "SELECT serial, box_seq FROM packed_items WHERE group_name=? AND box_no=? AND packed_by=? ORDER BY box_seq DESC, serial DESC",
            (group, new_box, user_id)).fetchall()
        for r in others:
            c.execute("UPDATE packed_items SET box_seq=? WHERE serial=?", (r["box_seq"] + 1, r["serial"]))
            rec_i = c.execute(
                "SELECT id FROM scan_records WHERE serial=? AND result='found' ORDER BY scanned_at DESC, id DESC LIMIT 1",
                (r["serial"],)).fetchone()
            if rec_i:
                c.execute("UPDATE scan_records SET box_seq=? WHERE id=?", (r["box_seq"] + 1, rec_i["id"]))
        # Move the item into the new box as #1.
        c.execute("UPDATE packed_items SET box_no=?, box_seq=1 WHERE serial=?", (new_box, serial))
        c.execute("UPDATE scan_records SET box_no=?, box_seq=1, box_label=? WHERE id=?",
                  (new_box, new_label, rec["id"]))
        # Re-number the old box (compact 1..N) after the removal.
        rows = c.execute(
            "SELECT serial FROM packed_items WHERE group_name=? AND box_no=? AND packed_by=? ORDER BY box_seq ASC, serial ASC",
            (group, old_box, user_id)).fetchall()
        for i, r in enumerate(rows, 1):
            c.execute("UPDATE packed_items SET box_seq=? WHERE serial=?", (i, r["serial"]))
            rec_i = c.execute(
                "SELECT id FROM scan_records WHERE serial=? AND result='found' ORDER BY scanned_at DESC, id DESC LIMIT 1",
                (r["serial"],)).fetchone()
            if rec_i:
                c.execute("UPDATE scan_records SET box_seq=? WHERE id=?", (i, rec_i["id"]))
    return {"serial": serial, "oldBoxNo": old_box}

def valid_password(pw):
    """Password rule: >=6 chars AND at least one uppercase, one lowercase, one digit."""
    if not pw or len(pw) < 6:
        return False
    has_upper = any(c.isupper() for c in pw)
    has_lower = any(c.islower() for c in pw)
    has_digit = any(c.isdigit() for c in pw)
    return has_upper and has_lower and has_digit

PW_RULE_MSG = "密码须同时包含大写字母、小写字母和数字，至少 6 位"

def today_str():
    return date.today().isoformat()

def week_start_str():
    return (date.today() - timedelta(days=date.today().weekday())).isoformat()

def month_start_str():
    return date.today().replace(day=1).isoformat()

def bump_daily(c, user_id, d, success):
    inc = 1 if success else 0
    c.execute(
        "INSERT INTO daily_stats(user_id,date,total,success) VALUES(?,?,1,?) "
        "ON CONFLICT(user_id,date) DO UPDATE SET total=daily_stats.total+1, success=daily_stats.success+?",
        (user_id, d, inc, inc))

LAST_PRUNE = [0.0]

def maybe_prune():
    import time
    now = time.time()
    if now - LAST_PRUNE[0] < 3600:
        return
    LAST_PRUNE[0] = now
    try:
        cutoff = (datetime.now() - timedelta(days=30)).isoformat()
        c = db()
        c.execute("DELETE FROM scan_records WHERE scanned_at < ?", (cutoff,))
        c.commit()
        c.close()
    except Exception:
        pass

def send(h, code, body, ctype="text/html; charset=utf-8", extra_headers=None):
    b = body.encode() if isinstance(body, str) else body
    h.send_response(code)
    h.send_header("Content-Type", ctype)
    h.send_header("Content-Length", str(len(b)))
    origin = h.headers.get("Origin")
    if origin in CORS_ORIGINS:
        h.send_header("Access-Control-Allow-Origin", origin)
        h.send_header("Access-Control-Allow-Credentials", "true")
        h.send_header("Vary", "Origin")
    if extra_headers:
        for k, v in extra_headers:
            h.send_header(k, v)
    h.end_headers()
    h.wfile.write(b)

def send_json(h, code, obj, extra_headers=None):
    send(h, code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8", extra_headers)

def read_json(h):
    try:
        ln = int(h.headers.get("Content-Length") or 0)
    except Exception:
        ln = 0
    raw = h.rfile.read(ln) if ln else b""
    if not raw:
        return {}
    try:
        v = json.loads(raw.decode("utf-8", errors="ignore"))
        return v if isinstance(v, dict) else {}
    except Exception:
        return {}

def esc(s):
    return str(s if s is not None else "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")

STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}

def serve_static_file(h, rel):
    # Only plain filenames inside STATIC_DIR (no traversal).
    if not rel or "/" in rel or "\\" in rel or rel.startswith("."):
        send_json(h, 404, {"ok": False, "error": "not_found"})
        return
    p = os.path.join(STATIC_DIR, rel)
    if not os.path.isfile(p):
        send_json(h, 404, {"ok": False, "error": "not_found"})
        return
    ext = os.path.splitext(rel)[1].lower()
    ctype = STATIC_TYPES.get(ext, "application/octet-stream")
    try:
        with open(p, "rb") as f:
            data = f.read()
    except Exception:
        send_json(h, 404, {"ok": False, "error": "not_found"})
        return
    send(h, 200, data, ctype, [("Cache-Control", "no-store")])

# ---------------- API handlers ----------------
def api_login(h):
    f = read_json(h)
    ck = h.headers.get("Cookie") or ""
    m = re.search(r'captcha_id=([A-Za-z0-9_-]+)', ck)
    if not captcha_check(m.group(1) if m else None, f.get("captcha", "")):
        send_json(h, 401, {"ok": False, "error": "验证码错误，请重新输入"})
        return
    phone = str(f.get("phone", "")).strip()
    pw = str(f.get("password", ""))
    c = db()
    r = c.execute("SELECT * FROM users WHERE phone=? AND active=1", (phone,)).fetchone()
    if not r or not hmac_compare(hash_pw(pw, r["salt"]), r["pw_hash"]):
        c.close()
        send_json(h, 401, {"ok": False, "error": "手机号或密码错误"})
        return
    tok = secrets.token_urlsafe(32)
    remember = f.get("remember") in (True, "on", "1", "true", 1)
    expires_at = None
    max_age = None
    if remember:
        midnight = _midnight_today()
        expires_at = midnight.isoformat()
        max_age = max(60, int((midnight - datetime.now()).total_seconds()))
        try:
            c.execute("DELETE FROM persistent_sessions WHERE expires_at<?", (datetime.now().isoformat(),))
            c.execute("INSERT INTO persistent_sessions VALUES(?,?,?,?)",
                      (hashlib.sha256(tok.encode()).hexdigest(), r["id"], datetime.now().isoformat(), expires_at))
            c.commit()
        except Exception:
            pass
    c.close()
    SESSIONS[tok] = {"user_id": r["id"], "phone": r["phone"], "name": r["name"], "role": r["role"],
                     "expires_at": expires_at, "persistent": remember}
    send_json(h, 200, {"ok": True, "user": {"phone": r["phone"], "name": r["name"], "role": r["role"]}},
              [("Set-Cookie", _session_cookie(tok, max_age))])

def hmac_compare(a, b):
    import hmac as _hmac
    return _hmac.compare_digest(a, b)

def api_logout(h):
    ck = h.headers.get("Cookie") or ""
    # 头里可能有多个同名 token（旧 host-only + 新 Domain），全部注销，
    # 否则只清第一个会漏掉有效的那个，会话在服务端残留。
    for tok in re.findall(re.escape(COOKIE_NAME) + r"=([A-Za-z0-9_-]+)", ck):
        SESSIONS.pop(tok, None)
        try:
            c = db()
            c.execute("DELETE FROM persistent_sessions WHERE token_hash=?", (hashlib.sha256(tok.encode()).hexdigest(),))
            c.commit()
            c.close()
        except Exception:
            pass
    send_json(h, 200, {"ok": True}, [("Set-Cookie", _session_cookie("", 0))])

def api_me(h, sess, tok=None):
    if not sess:
        send_json(h, 200, {"ok": False, "user": None})
        return
    # 每次调用都重发会话 cookie：已登录用户刷新页面即可拿到当前配置
    # （Domain/Secure）下的新 cookie，不用重新登录。
    # 必须重发 need_login 命中的那个 token（由调用方传入），而不是 Cookie 头里
    # 的第一个——头里可能有已失效的旧 token，取第一个会把它写回，覆盖有效 cookie。
    hdrs = []
    if tok:
        if sess.get("persistent"):
            try:
                exp = datetime.fromisoformat(sess["expires_at"])
                max_age = max(0, int((exp - datetime.now()).total_seconds()))
            except Exception:
                max_age = None
        else:
            max_age = None
        hdrs = [("Set-Cookie", _session_cookie(tok, max_age))]
    send_json(h, 200, {"ok": True, "user": {"id": sess["user_id"], "phone": sess["phone"], "name": sess["name"], "role": sess["role"]}}, hdrs)

def api_import(h, sess):
    """Chunked import: the frontend splits a file into chunks of 2000 rows and
    sends them sequentially. The first chunk (no batchId) creates ONE batch row;
    later chunks carry batchId and append to it. A single-chunk import behaves
    exactly as before (same response fields)."""
    f = read_json(h)
    filename = str(f.get("filename", "") or "")[:200]
    sheet = str(f.get("sheetName", "") or "")[:100]
    rows = f.get("rows") or []
    if not isinstance(rows, list):
        rows = []
    try:
        batch_id = int(f.get("batchId") or 0)
    except Exception:
        batch_id = 0
    try:
        chunk_index = int(f.get("chunkIndex") or 0)
    except Exception:
        chunk_index = 0
    try:
        chunk_count = int(f.get("chunkCount") or 0)
    except Exception:
        chunk_count = 0
    total = len(rows)
    skipped_empty = 0
    skipped_invalid = 0
    # Within-chunk dedup keeping the LAST row for each serial (safety net;
    # the frontend already dedups the whole file the same way).
    by_serial = {}
    order = []
    for row in rows:
        if not isinstance(row, dict):
            skipped_invalid += 1
            continue
        s = norm_serial(row.get("serial"))
        if not s:
            # Entirely empty row (all fields blank) counts as empty; otherwise invalid.
            vals = [str(row.get(k, "") or "").strip() for k in ("device_type", "device_model", "supplier", "status", "remark")]
            if all(v == "" for v in vals):
                skipped_empty += 1
            else:
                skipped_invalid += 1
            continue
        if s not in by_serial:
            order.append(s)
        by_serial[s] = row
    chunk_dup_within = total - skipped_empty - skipped_invalid - len(by_serial)
    if chunk_dup_within < 0:
        chunk_dup_within = 0
    now = datetime.now().isoformat()
    c = db()
    if batch_id > 0:
        brow = c.execute("SELECT * FROM import_batches WHERE id=?", (batch_id,)).fetchone()
        if not brow:
            c.close()
            send_json(h, 400, {"ok": False, "error": "导入批次不存在（batchId=%d），请重新导入" % batch_id})
            return
        filename = brow["filename"] or filename
        sheet = brow["sheet_name"] or sheet
    else:
        # First chunk: create the batch row. Prefer the frontend's whole-file
        # total / dupWithin (it deduped the full file); fall back to this chunk.
        total_rows = total
        dup_within = chunk_dup_within
        if isinstance(f.get("total"), int) and f["total"] > 0:
            total_rows = f["total"]
        if isinstance(f.get("dupWithin"), int) and f["dupWithin"] >= 0:
            dup_within = f["dupWithin"]
        # The frontend dedups blank-serial rows out of the chunks, so it also
        # sends its precomputed skipped counts; use them as the batch starting
        # values (chunk-level skipped counts are then added on top, and are 0
        # for chunks built by the frontend). Direct single-POST callers send
        # no such fields, so the batch starts at 0 and the chunk counts apply.
        skipped_empty_init = 0
        skipped_invalid_init = 0
        if isinstance(f.get("skippedEmpty"), int) and f["skippedEmpty"] >= 0:
            skipped_empty_init = f["skippedEmpty"]
        if isinstance(f.get("skippedInvalid"), int) and f["skippedInvalid"] >= 0:
            skipped_invalid_init = f["skippedInvalid"]
        cur = c.execute(
            "INSERT INTO import_batches(filename,sheet_name,imported_by,imported_at,total_rows,valid_rows,dup_within,dup_overwrite,skipped_empty,skipped_invalid) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (filename, sheet, sess["user_id"], now, total_rows, 0, dup_within, 0, skipped_empty_init, skipped_invalid_init))
        batch_id = cur.lastrowid
    dup_overwrite = 0
    overwritten_samples = []
    valid = 0
    if order:
        # ONE bulk existence check for the whole chunk (fast path), then a
        # single executemany UPSERT - instead of 2 queries per row.
        existing = set()
        for i in range(0, len(order), 900):
            part = order[i:i + 900]
            q = "SELECT serial FROM devices WHERE serial IN (%s)" % ",".join("?" * len(part))
            for r in c.execute(q, part):
                existing.add(r["serial"])
        params = []
        for s in order:
            row = by_serial[s]
            if s in existing:
                dup_overwrite += 1
                if len(overwritten_samples) < 5:
                    overwritten_samples.append(s)
            raw_json = json.dumps(row.get("raw") or {}, ensure_ascii=False)
            params.append((s, str(row.get("device_type", "") or "")[:100],
                           str(row.get("device_model", "") or "")[:100],
                           str(row.get("supplier", "") or "")[:100],
                           str(row.get("status", "") or "")[:100],
                           str(row.get("remark", "") or "")[:500],
                           sheet, filename, batch_id, now, now, raw_json))
            valid += 1
        c.executemany(
            "INSERT INTO devices(serial,device_type,device_model,supplier,status,remark,source_sheet,source_file,import_batch_id,created_at,updated_at,raw_json) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(serial) DO UPDATE SET device_type=excluded.device_type, device_model=excluded.device_model, "
            "supplier=excluded.supplier, status=excluded.status, remark=excluded.remark, "
            "source_sheet=excluded.source_sheet, source_file=excluded.source_file, "
            "import_batch_id=excluded.import_batch_id, updated_at=excluded.updated_at, raw_json=excluded.raw_json",
            params)
    # Add this chunk's counts to the batch row's running totals.
    c.execute("UPDATE import_batches SET valid_rows=valid_rows+?, dup_overwrite=dup_overwrite+?, "
              "skipped_empty=skipped_empty+?, skipped_invalid=skipped_invalid+? WHERE id=?",
              (valid, dup_overwrite, skipped_empty, skipped_invalid, batch_id))
    c.commit()
    brow = c.execute("SELECT * FROM import_batches WHERE id=?", (batch_id,)).fetchone()
    c.close()
    tot_valid = brow["valid_rows"]
    tot_dup_overwrite = brow["dup_overwrite"]
    tot_skipped_empty = brow["skipped_empty"]
    tot_skipped_invalid = brow["skipped_invalid"]
    tot_dup_within = brow["dup_within"]
    tot_total = brow["total_rows"]
    warnings = []
    if tot_dup_overwrite:
        warnings.append("本次导入覆盖了 %d 条已存在记录的串码，以最新导入的内容为准。" % tot_dup_overwrite)
        if overwritten_samples:
            warnings.append("被覆盖串码示例：" + "、".join(overwritten_samples) + (" 等" if tot_dup_overwrite > len(overwritten_samples) else ""))
    if tot_dup_within:
        warnings.append("文件内有 %d 条重复串码，已保留最后一条对应的行资料。" % tot_dup_within)
    send_json(h, 200, {"ok": True, "total": tot_total, "valid": tot_valid, "dupWithin": tot_dup_within,
                       "dupOverwrite": tot_dup_overwrite, "skippedEmpty": tot_skipped_empty,
                       "skippedInvalid": tot_skipped_invalid, "batchId": batch_id, "warnings": warnings,
                       "chunkValid": valid, "chunkDupOverwrite": dup_overwrite,
                       "chunkSkippedEmpty": skipped_empty, "chunkSkippedInvalid": skipped_invalid,
                       "chunkIndex": chunk_index, "chunkCount": chunk_count})

def api_import_batches(h, sess):
    c = db()
    rows = c.execute(
        "SELECT b.*, u.name AS by_name, u.phone AS by_phone FROM import_batches b "
        "LEFT JOIN users u ON u.id=b.imported_by ORDER BY b.id DESC LIMIT 20").fetchall()
    c.close()
    out = []
    for r in rows:
        out.append({"id": r["id"], "filename": r["filename"], "sheet_name": r["sheet_name"],
                    "imported_by": r["by_name"] or r["by_phone"] or "", "imported_at": r["imported_at"],
                    "total": r["total_rows"], "valid": r["valid_rows"], "dupWithin": r["dup_within"],
                    "dupOverwrite": r["dup_overwrite"], "skippedEmpty": r["skipped_empty"],
                    "skippedInvalid": r["skipped_invalid"]})
    send_json(h, 200, {"ok": True, "batches": out})

def _import_clear_counts(c):
    return {
        "devices": c.execute("SELECT COUNT(*) AS n FROM devices").fetchone()["n"],
        "batches": c.execute("SELECT COUNT(*) AS n FROM import_batches").fetchone()["n"],
        "scanRecords": c.execute("SELECT COUNT(*) AS n FROM scan_records").fetchone()["n"],
        "packedItems": c.execute("SELECT COUNT(*) AS n FROM packed_items").fetchone()["n"],
        "dailyStatsDays": c.execute("SELECT COUNT(*) AS n FROM daily_stats").fetchone()["n"],
        "boxGroups": c.execute("SELECT COUNT(*) AS n FROM box_state").fetchone()["n"],
        "boxHistory": c.execute("SELECT COUNT(*) AS n FROM box_history").fetchone()["n"],
    }

def api_import_clear_counts(h, sess):
    if sess["role"] != "admin":
        send_json(h, 403, {"ok": False, "error": "仅管理员可操作"})
        return
    c = db()
    counts = _import_clear_counts(c)
    c.close()
    send_json(h, 200, {"ok": True, "counts": counts})

def api_import_clear(h, sess):
    if sess["role"] != "admin":
        send_json(h, 403, {"ok": False, "error": "仅管理员可操作"})
        return
    f = read_json(h)
    if not f.get("confirm"):
        send_json(h, 400, {"ok": False, "error": "请确认清空操作"})
        return
    c = db()
    deleted = {}
    for table, key in (("devices", "devices"), ("import_batches", "batches"),
                       ("scan_records", "scanRecords"), ("packed_items", "packedItems"),
                       ("daily_stats", "dailyStatsDays"), ("box_state", "boxGroups"),
                       ("box_history", "boxHistory")):
        cur = c.execute("DELETE FROM " + table)
        deleted[key] = cur.rowcount
    c.commit()
    print("IMPORT-CLEAR by user %d (%s) at %s: %s" % (
        sess["user_id"], sess["phone"], datetime.now().isoformat(), deleted), file=sys.stderr)
    c.close()
    send_json(h, 200, {"ok": True, "deleted": deleted})

def api_devices(h, sess, q):
    serial = norm_serial((q.get("serial") or [""])[0])
    if not serial:
        send_json(h, 400, {"ok": False, "error": "请提供串码"})
        return
    c = db()
    r = c.execute("SELECT * FROM devices WHERE serial=?", (serial,)).fetchone()
    c.close()
    if not r:
        send_json(h, 200, {"ok": False, "error": "not_found", "serial": serial})
        return
    send_json(h, 200, {"ok": True, "device": {"serial": r["serial"], "device_type": r["device_type"],
        "device_model": r["device_model"], "supplier": r["supplier"], "status": r["status"],
        "remark": r["remark"], "source_sheet": r["source_sheet"], "source_file": r["source_file"],
        "updated_at": r["updated_at"]}})

def api_scan(h, sess):
    f = read_json(h)
    raw_scan, serial, match_type = parse_scan_content(f.get("serial"))
    if not serial:
        send_json(h, 400, {"ok": False, "error": "请扫描或输入串码"})
        return
    now = datetime.now()
    today = today_str()
    c = db()
    dev = c.execute("SELECT * FROM devices WHERE serial=?", (serial,)).fetchone()
    if not dev:
        c.execute(
            "INSERT INTO scan_records(user_id,serial,result,group_name,box_no,box_seq,supplier,remark,scanned_at,date,box_label,device_type,device_model,status,raw_scan,match_type) "
            "VALUES(?,?, 'not_found', '', '', NULL, '', '', ?, ?, '', '', '', '', ?, ?)",
            (sess["user_id"], serial, now.isoformat(), today, raw_scan, match_type))
        bump_daily(c, sess["user_id"], today, False)
        c.commit()
        c.close()
        send_json(h, 200, {"ok": False, "reason": "not_found", "serial": serial,
                           "rawScan": raw_scan, "matchType": match_type,
                           "matchTypeLabel": SCAN_TYPE_LABEL.get(match_type, "直接串码")})
        return
    # Packing group is derived from remark (mirrors the original standalone tool).
    group = group_name_for_device(dev)
    manual_box = str(f.get("boxNo", "") or "").strip().upper()
    current_group = str(f.get("currentGroup", "") or "").strip()
    # The input box number belongs to the group currently on display. If the
    # scanned item is from a different group, ignore it so the scan packs into
    # that group's own current box instead of overwriting it with the old
    # group's box number.
    if current_group and current_group != group:
        manual_box = ""
    moved = None
    box_conflict = None
    if manual_box:
        # A box number already used by another account for this group is not
        # taken silently: pack into the user's own current box instead and
        # warn them, so each account keeps its own independent boxes.
        other = box_in_use_by_other(c, group, manual_box, sess["user_id"])
        if other:
            box_conflict = {"boxNo": manual_box, "otherName": other}
            manual_box = ""
    if manual_box:
        # A manual box value sets the group's current box (mirrors the original:
        # the input value takes priority when scanning). It applies even if the
        # scanned device turns out to be a duplicate (which stays in its own box).
        # Switching to a different box moves the most recent successful record
        # into the new box as its first item (mirrors the original tool, which
        # calls setCurrentBoxNo from the scan flow before packing).
        old_row = c.execute("SELECT current_box_no FROM box_state WHERE group_name=? AND user_id=?", (group, sess["user_id"])).fetchone()
        old_box = old_row["current_box_no"] if old_row else ""
        if old_box and old_box != manual_box:
            mv = move_latest_record_to_box(c, sess["user_id"], group, manual_box)
            if mv:
                moved = {"serial": mv["serial"], "boxNo": manual_box, "boxSeq": 1,
                         "boxLabel": box_label_for(group, manual_box), "oldBoxNo": mv["oldBoxNo"]}
        c.execute(
            "INSERT INTO box_state(group_name,user_id,current_box_no,updated_by,updated_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(group_name,user_id) DO UPDATE SET current_box_no=excluded.current_box_no, updated_by=excluded.updated_by, updated_at=excluded.updated_at",
            (group, sess["user_id"], manual_box, sess["user_id"], now.isoformat()))
        remember_box(c, sess["user_id"], group, manual_box)
    already = c.execute("SELECT * FROM packed_items WHERE serial=?", (serial,)).fetchone()
    if already:
        box_no = already["box_no"]
        box_seq = already["box_seq"]
        already_packed = True
    else:
        if manual_box:
            box_no = manual_box
        else:
            row = c.execute("SELECT current_box_no FROM box_state WHERE group_name=? AND user_id=?", (group, sess["user_id"])).fetchone()
            if row and row["current_box_no"]:
                box_no = row["current_box_no"]
            else:
                # The original tool's default box number is "1".
                box_no = "1"
                c.execute(
                    "INSERT INTO box_state(group_name,user_id,current_box_no,updated_by,updated_at) VALUES(?,?,?,?,?) "
                    "ON CONFLICT(group_name,user_id) DO NOTHING",
                    (group, sess["user_id"], box_no, sess["user_id"], now.isoformat()))
        remember_box(c, sess["user_id"], group, box_no)
        # Atomic: box_seq = MAX(box_seq)+1 computed inside the same INSERT statement,
        # scoped to this account, so concurrent scans cannot collide on the
        # sequence number and each account numbers its own box 1, 2, 3, ...
        try:
            c.execute(
                "INSERT INTO packed_items(serial,group_name,box_no,box_seq,packed_by,packed_at) "
                "SELECT ?,?,?,COALESCE(MAX(box_seq),0)+1,?,? FROM packed_items WHERE group_name=? AND box_no=? AND packed_by=?",
                (serial, group, box_no, sess["user_id"], now.isoformat(), group, box_no, sess["user_id"]))
            _row = c.execute("SELECT box_seq, box_no FROM packed_items WHERE serial=?", (serial,)).fetchone()
            box_seq = _row["box_seq"]
            box_no = _row["box_no"]
            already_packed = False
        except sqlite3.IntegrityError:
            # A concurrent scan of the same serial packed it first; keep the original box/seq.
            _row = c.execute("SELECT * FROM packed_items WHERE serial=?", (serial,)).fetchone()
            if _row:
                box_no = _row["box_no"]
                box_seq = _row["box_seq"]
                already_packed = True
            else:
                raise
    box_label = box_label_for(group, box_no)
    box_count = c.execute("SELECT COUNT(*) AS n FROM packed_items WHERE group_name=? AND box_no=? AND packed_by=?", (group, box_no, sess["user_id"])).fetchone()["n"]
    # A duplicate scan is display-only in the original tool: it records no new
    # history row and changes no count. Only a first-time pack is recorded.
    pack_time = None
    if already_packed:
        _p = c.execute("SELECT packed_at FROM packed_items WHERE serial=?", (serial,)).fetchone()
        pack_time = _p["packed_at"] if _p else None
    else:
        c.execute(
            "INSERT INTO scan_records(user_id,serial,result,group_name,box_no,box_seq,supplier,remark,scanned_at,date,box_label,device_type,device_model,status,raw_scan,match_type) "
            "VALUES(?,?, 'found', ?,?,?, ?,?, ?,?, ?,?,?, ?,?,?)",
            (sess["user_id"], serial, group, box_no, box_seq, dev["supplier"] or "", dev["remark"] or "",
             now.isoformat(), today, box_label, dev["device_type"] or "", dev["device_model"] or "",
             dev["status"] or "", raw_scan, match_type))
        bump_daily(c, sess["user_id"], today, True)
        pack_time = now.isoformat()
    c.commit()
    c.close()
    send_json(h, 200, {"ok": True,
        "device": {"serial": dev["serial"], "device_type": dev["device_type"], "device_model": dev["device_model"],
                   "supplier": dev["supplier"], "status": dev["status"], "remark": dev["remark"]},
        "group": group, "boxNo": box_no, "boxSeq": box_seq, "boxLabel": box_label, "boxCount": box_count,
        "alreadyPacked": already_packed, "packTime": pack_time, "moved": moved,
        "boxConflict": box_conflict,
        "rawScan": raw_scan, "matchType": match_type,
        "matchTypeLabel": SCAN_TYPE_LABEL.get(match_type, "直接串码")})

def api_overview(h, sess):
    today = today_str()
    c = db()
    r = c.execute("SELECT total, success FROM daily_stats WHERE user_id=? AND date=?", (sess["user_id"], today)).fetchone()
    boxes = {row["group_name"]: row["current_box_no"] for row in c.execute("SELECT group_name, current_box_no FROM box_state WHERE user_id=? ORDER BY group_name", (sess["user_id"],))}
    total_devices = c.execute("SELECT COUNT(*) AS n FROM devices").fetchone()["n"]
    inv = [{"device_type": (row["device_type"] or "未分类"), "count": row["n"]}
           for row in c.execute("SELECT COALESCE(device_type,'') AS device_type, COUNT(*) AS n FROM devices GROUP BY device_type ORDER BY n DESC")]
    my_scan_count = c.execute("SELECT COUNT(*) AS n FROM scan_records WHERE user_id=?", (sess["user_id"],)).fetchone()["n"]
    last = c.execute("SELECT serial, result, scanned_at FROM scan_records WHERE user_id=? ORDER BY scanned_at DESC, id DESC LIMIT 1", (sess["user_id"],)).fetchone()
    last_scan = {"serial": last["serial"], "result": last["result"], "scanned_at": last["scanned_at"]} if last else None
    c.close()
    t = r["total"] if r else 0
    s = r["success"] if r else 0
    send_json(h, 200, {"ok": True, "today": {"total": t, "success": s, "notFound": t - s},
                       "boxes": boxes, "totalDevices": total_devices, "inventory": inv,
                       "myScanCount": my_scan_count, "lastScan": last_scan})

def api_history(h, sess, q):
    # Target user: userId (admin only; a non-admin asking for another user gets 403),
    # mine=0 (admin => all users), otherwise the caller's own records.
    uid_param = (q.get("userId") or [""])[0].strip()
    target_uid = None
    include_user = False
    if uid_param:
        try:
            target_uid = int(uid_param)
        except Exception:
            send_json(h, 400, {"ok": False, "error": "用户参数不正确"})
            return
        if sess["role"] != "admin" and target_uid != sess["user_id"]:
            send_json(h, 403, {"ok": False, "error": "仅管理员可查看他人记录"})
            return
        include_user = True
    else:
        mine = (q.get("mine") or ["1"])[0] != "0"
        if mine:
            target_uid = sess["user_id"]
        elif sess["role"] != "admin":
            target_uid = sess["user_id"]
        else:
            include_user = True
    serial_f = norm_serial((q.get("serial") or [""])[0])
    result_f = (q.get("result") or [""])[0].strip()
    date_f = (q.get("date") or [""])[0].strip()
    try:
        page = max(1, int((q.get("page") or ["1"])[0]))
    except Exception:
        page = 1
    try:
        per = int((q.get("per") or ["50"])[0])
    except Exception:
        per = 50
    per = max(1, min(200, per))
    cutoff = (datetime.now() - timedelta(days=30)).date().isoformat()
    where = ["r.date>=?"]
    args = [cutoff]
    if target_uid is not None:
        where.append("r.user_id=?")
        args.append(target_uid)
    if serial_f:
        where.append("r.serial LIKE ?")
        args.append("%" + serial_f + "%")
    if result_f in ("found", "not_found"):
        where.append("r.result=?")
        args.append(result_f)
    if date_f:
        where.append("r.date=?")
        args.append(date_f)
    cond = " AND ".join(where)
    c = db()
    total = c.execute("SELECT COUNT(*) AS n FROM scan_records r WHERE " + cond, args).fetchone()["n"]
    rows = c.execute(
        "SELECT r.*, u.name AS user_name, u.phone AS user_phone FROM scan_records r "
        "LEFT JOIN users u ON u.id=r.user_id WHERE " + cond +
        " ORDER BY r.scanned_at DESC, r.id DESC LIMIT ? OFFSET ?",
        args + [per, (page - 1) * per]).fetchall()
    c.close()
    out = []
    for r in rows:
        d = {"id": r["id"], "user_id": r["user_id"], "serial": r["serial"], "result": r["result"],
             "group_name": r["group_name"], "box_no": r["box_no"], "box_seq": r["box_seq"],
             "supplier": r["supplier"], "remark": r["remark"], "scanned_at": r["scanned_at"], "date": r["date"],
             "box_label": r["box_label"] or "", "device_type": r["device_type"] or "",
             "device_model": r["device_model"] or "", "status": r["status"] or "",
             "raw_scan": r["raw_scan"] or r["serial"], "match_type": r["match_type"] or "raw"}
        if include_user or "user_name" in r.keys():
            d["user_name"] = r["user_name"]
            d["user_phone"] = r["user_phone"]
        out.append(d)
    send_json(h, 200, {"ok": True, "rows": out, "total": total, "page": page, "per": per})

def api_history_export(h, sess, q):
    # CSV export of scan history (same permission/filter rules as api_history).
    uid_param = (q.get("userId") or [""])[0].strip()
    target_uid = None
    if uid_param:
        try:
            target_uid = int(uid_param)
        except Exception:
            send_json(h, 400, {"ok": False, "error": "用户参数不正确"})
            return
        if sess["role"] != "admin" and target_uid != sess["user_id"]:
            send_json(h, 403, {"ok": False, "error": "仅管理员可查看他人记录"})
            return
    else:
        mine = (q.get("mine") or ["1"])[0] != "0"
        if mine:
            target_uid = sess["user_id"]
        elif sess["role"] != "admin":
            target_uid = sess["user_id"]
    serial_f = norm_serial((q.get("serial") or [""])[0])
    result_f = (q.get("result") or [""])[0].strip()
    date_f = (q.get("date") or [""])[0].strip()
    cutoff = (datetime.now() - timedelta(days=30)).date().isoformat()
    where = ["r.date>=?"]
    args = [cutoff]
    if target_uid is not None:
        where.append("r.user_id=?")
        args.append(target_uid)
    if serial_f:
        where.append("r.serial LIKE ?")
        args.append("%" + serial_f + "%")
    if result_f in ("found", "not_found"):
        where.append("r.result=?")
        args.append(result_f)
    if date_f:
        where.append("r.date=?")
        args.append(date_f)
    cond = " AND ".join(where)
    c = db()
    rows = c.execute(
        "SELECT r.*, u.name AS user_name, u.phone AS user_phone FROM scan_records r "
        "LEFT JOIN users u ON u.id=r.user_id WHERE " + cond +
        " ORDER BY r.scanned_at DESC, r.id DESC LIMIT 10000", args).fetchall()
    c.close()
    # Dedup (newest first): keep the first occurrence of each serial, i.e. the latest scan.
    if (q.get("dedup") or [""])[0] == "1":
        seen = set()
        kept = []
        for r in rows:
            s = r["serial"] or ""
            if s in seen:
                continue
            seen.add(s)
            kept.append(r)
        rows = kept
    import csv as _csv
    import io as _io
    buf = _io.StringIO()
    w = _csv.writer(buf)
    w.writerow(["时间", "用户", "手机号", "串码", "结果", "分组", "箱号", "箱标识", "箱内序号", "供应商", "备注"])
    for r in rows:
        w.writerow([(r["scanned_at"] or "")[:19].replace("T", " "), r["user_name"] or "",
                    r["user_phone"] or "", r["serial"], "成功" if r["result"] == "found" else "未找到",
                    r["group_name"] or "", r["box_no"] or "", r["box_label"] or "",
                    r["box_seq"] if r["box_seq"] is not None else "",
                    r["supplier"] or "", r["remark"] or ""])
    data = "\ufeff" + buf.getvalue()
    send(h, 200, data, "text/csv; charset=utf-8",
         [("Content-Disposition", 'attachment; filename="scan-history.csv"')])

def api_packed_item(h, sess, q):
    """One packed device's current box info (for the correction modal)."""
    serial = norm_serial((q.get("serial") or [""])[0])
    if not serial:
        send_json(h, 400, {"ok": False, "error": "请提供串码"})
        return
    c = db()
    r = c.execute("SELECT * FROM packed_items WHERE serial=?", (serial,)).fetchone()
    if not r:
        c.close()
        send_json(h, 200, {"ok": False, "error": "not_packed", "serial": serial})
        return
    boxes = [x["box_no"] for x in c.execute(
        "SELECT DISTINCT box_no FROM packed_items WHERE group_name=? AND packed_by=? ORDER BY box_no", (r["group_name"], sess["user_id"]))]
    cur = c.execute("SELECT current_box_no FROM box_state WHERE group_name=? AND user_id=?", (r["group_name"], sess["user_id"])).fetchone()
    if cur and cur["current_box_no"] and cur["current_box_no"] not in boxes:
        boxes.append(cur["current_box_no"])
        boxes.sort()
    c.close()
    send_json(h, 200, {"ok": True, "serial": r["serial"], "group": r["group_name"], "boxNo": r["box_no"],
                       "boxSeq": r["box_seq"], "boxLabel": box_label_for(r["group_name"], r["box_no"]),
                       "boxes": boxes})

def api_box_items(h, sess, q):
    group = (q.get("group") or [""])[0].strip()
    box = (q.get("box") or [""])[0].strip().upper()
    if not group or not box:
        send_json(h, 400, {"ok": False, "error": "请提供分组与箱号"})
        return
    c = db()
    rows = c.execute(
        "SELECT p.*, d.device_model, d.supplier, d.status, u.name AS packed_by_name "
        "FROM packed_items p LEFT JOIN devices d ON d.serial=p.serial "
        "LEFT JOIN users u ON u.id=p.packed_by "
        "WHERE p.group_name=? AND p.box_no=? AND p.packed_by=? ORDER BY p.box_seq ASC, p.serial ASC",
        (group, box, sess["user_id"])).fetchall()
    c.close()
    out = []
    for r in rows:
        out.append({"serial": r["serial"], "group_name": r["group_name"], "box_no": r["box_no"],
                    "box_seq": r["box_seq"], "device_model": r["device_model"], "supplier": r["supplier"],
                    "status": r["status"], "packed_by": r["packed_by_name"] or "",
                    "packed_at": r["packed_at"]})
    send_json(h, 200, {"ok": True, "group": group, "box": box, "count": len(out), "items": out})

def api_box_state_all(h, sess):
    """The current user's groups' box info for the '查看全部分类箱号' panel:
    their own current box, label, current-box item count, and history box
    numbers (most recent first). Other accounts' current boxes for the same
    group are listed with the owner's name so box numbers can be coordinated."""
    c = db()
    groups = []
    for row in c.execute("SELECT group_name, current_box_no FROM box_state WHERE user_id=? ORDER BY group_name", (sess["user_id"],)):
        g = row["group_name"]
        cur = row["current_box_no"]
        cnt = c.execute("SELECT COUNT(*) AS n FROM packed_items WHERE group_name=? AND box_no=? AND packed_by=?", (g, cur, sess["user_id"])).fetchone()["n"]
        hist = get_box_history(c, sess["user_id"], g)
        others = []
        for o in c.execute(
            "SELECT bs.current_box_no AS box_no, u.name AS name, u.phone AS phone "
            "FROM box_state bs LEFT JOIN users u ON u.id=bs.user_id "
            "WHERE bs.group_name=? AND bs.user_id<>? ORDER BY bs.current_box_no",
            (g, sess["user_id"])):
            others.append({"boxNo": o["box_no"], "ownerName": (o["name"] or "").strip() or o["phone"]})
        groups.append({"group": g, "currentBoxNo": cur, "boxLabel": box_label_for(g, cur),
                       "count": cnt, "history": hist, "others": others})
    c.close()
    send_json(h, 200, {"ok": True, "groups": groups})

def api_box_history(h, sess, q):
    """History box numbers for a group, most recently used first.
    box_state only stores the current box; history comes from packed_items,
    supplemented by scan_records when packed_items has too few."""
    group = (q.get("group") or [""])[0].strip()
    if not group:
        send_json(h, 400, {"ok": False, "error": "请提供分类组"})
        return
    c = db()
    boxes = get_box_history(c, sess["user_id"], group)
    cur = c.execute("SELECT current_box_no FROM box_state WHERE group_name=? AND user_id=?", (group, sess["user_id"])).fetchone()
    c.close()
    send_json(h, 200, {"ok": True, "group": group,
                       "currentBoxNo": cur["current_box_no"] if cur else "", "boxes": boxes})

def api_box_state_reset(h, sess):
    """Reset one group's current box number to the default (1, the original tool's default). Packed records stay."""
    f = read_json(h)
    group = str(f.get("group", "") or "").strip()
    if not group:
        send_json(h, 400, {"ok": False, "error": "请提供分类组"})
        return
    c = db()
    c.execute(
        "INSERT INTO box_state(group_name,user_id,current_box_no,updated_by,updated_at) VALUES(?,?,?,?,?) "
        "ON CONFLICT(group_name,user_id) DO UPDATE SET current_box_no=excluded.current_box_no, updated_by=excluded.updated_by, updated_at=excluded.updated_at",
        (group, sess["user_id"], "1", sess["user_id"], datetime.now().isoformat()))
    remember_box(c, sess["user_id"], group, "1")
    c.commit()
    c.close()
    send_json(h, 200, {"ok": True, "group": group, "boxNo": "1"})

def api_box_state_reset_all(h, sess):
    """Reset the CURRENT USER's boxes only: clear their current box numbers and
    un-pack their items. Other accounts' boxes and packed items are untouched.
    Scan history (scan_records) and daily aggregates (daily_stats) are kept."""
    c = db()
    c.execute("DELETE FROM box_state WHERE user_id=?", (sess["user_id"],))
    c.execute("DELETE FROM packed_items WHERE packed_by=?", (sess["user_id"],))
    c.execute("DELETE FROM box_history WHERE user_id=?", (sess["user_id"],))
    c.commit()
    c.close()
    send_json(h, 200, {"ok": True})

def api_move_packed(h, sess):
    """Move one wrongly-packed device to another EXISTING box in the same group (correction).
    The target box must be one of the current user's own boxes in the group
    (each account corrects its own packing). Re-sequences both boxes per-user;
    syncs the device's most recent scan record."""
    f = read_json(h)
    serial = norm_serial(f.get("serial"))
    target = str(f.get("targetBoxNo", "") or "").strip().upper()
    if not serial or not target:
        send_json(h, 400, {"ok": False, "error": "请提供串码与目标箱号"})
        return
    c = db()
    cur = c.execute("SELECT * FROM packed_items WHERE serial=?", (serial,)).fetchone()
    if not cur:
        c.close()
        send_json(h, 400, {"ok": False, "error": "该串码尚未装箱，无法更换箱号"})
        return
    group = cur["group_name"]
    old_box = cur["box_no"]
    old_owner = cur["packed_by"]
    if old_box == target:
        c.close()
        send_json(h, 400, {"ok": False, "error": "目标箱号与当前箱号相同，无需更换"})
        return
    if not user_owns_box(c, sess["user_id"], group, target):
        other = box_in_use_by_other(c, group, target, sess["user_id"])
        c.close()
        if other:
            send_json(h, 400, {"ok": False, "error": "目标箱号 %s 已被 %s 使用，请选择自己的箱号" % (target, other),
                               "boxConflict": {"boxNo": target, "otherName": other}})
        else:
            send_json(h, 400, {"ok": False, "error": "目标箱号不存在：%s / %s" % (group, target)})
        return
    # Append the item at the end of the target box (the mover's own sequence).
    # The device now belongs to the mover's box, so its owner becomes the mover.
    max_seq = c.execute("SELECT COALESCE(MAX(box_seq),0) AS m FROM packed_items WHERE group_name=? AND box_no=? AND packed_by=?", (group, target, sess["user_id"])).fetchone()["m"]
    new_seq = int(max_seq) + 1
    c.execute("UPDATE packed_items SET box_no=?, box_seq=?, packed_by=? WHERE serial=?", (target, new_seq, sess["user_id"], serial))
    # Re-sequence the old box (compact 1..N after the removal), scoped to the
    # box's owner, ordered by the current sequence (mirrors the original's
    # rebuildBoxIndexes). Sync each re-sequenced item's most recent scan record
    # so the export/records show the new sequence instead of a stale one.
    rows = c.execute("SELECT serial FROM packed_items WHERE group_name=? AND box_no=? AND packed_by=? ORDER BY box_seq ASC, serial ASC", (group, old_box, old_owner)).fetchall()
    for i, r in enumerate(rows, 1):
        c.execute("UPDATE packed_items SET box_seq=? WHERE serial=?", (i, r["serial"]))
        rec_i = c.execute("SELECT id FROM scan_records WHERE serial=? AND result='found' ORDER BY scanned_at DESC, id DESC LIMIT 1", (r["serial"],)).fetchone()
        if rec_i:
            c.execute("UPDATE scan_records SET box_seq=? WHERE id=?", (i, rec_i["id"]))
    box_label = box_label_for(group, target)
    rec = c.execute("SELECT id FROM scan_records WHERE serial=? AND result='found' ORDER BY scanned_at DESC, id DESC LIMIT 1", (serial,)).fetchone()
    if rec:
        c.execute("UPDATE scan_records SET box_no=?, box_seq=?, box_label=? WHERE id=?", (target, new_seq, box_label, rec["id"]))
    c.commit()
    c.close()
    send_json(h, 200, {"ok": True, "serial": serial, "group": group, "oldBoxNo": old_box,
                       "boxNo": target, "boxSeq": new_seq, "boxLabel": box_label})

def _history_filter(sess, q):
    """Shared filter/permission logic for history exports. Returns (cond, args, include_user) or (None, (code, msg))."""
    uid_param = (q.get("userId") or [""])[0].strip()
    target_uid = None
    include_user = False
    if uid_param:
        try:
            target_uid = int(uid_param)
        except Exception:
            return None, (400, "用户参数不正确")
        if sess["role"] != "admin" and target_uid != sess["user_id"]:
            return None, (403, "仅管理员可查看他人记录")
        include_user = True
    else:
        mine = (q.get("mine") or ["1"])[0] != "0"
        if mine:
            target_uid = sess["user_id"]
        elif sess["role"] != "admin":
            target_uid = sess["user_id"]
        else:
            include_user = True
    serial_f = norm_serial((q.get("serial") or [""])[0])
    result_f = (q.get("result") or [""])[0].strip()
    date_f = (q.get("date") or [""])[0].strip()
    cutoff = (datetime.now() - timedelta(days=30)).date().isoformat()
    where = ["r.date>=?"]
    args = [cutoff]
    if target_uid is not None:
        where.append("r.user_id=?")
        args.append(target_uid)
    if serial_f:
        where.append("r.serial LIKE ?")
        args.append("%" + serial_f + "%")
    if result_f in ("found", "not_found"):
        where.append("r.result=?")
        args.append(result_f)
    if date_f:
        where.append("r.date=?")
        args.append(date_f)
    return (" AND ".join(where), args, include_user), None

def api_history_export_data(h, sess, q):
    """JSON rows for the SheetJS multi-sheet Excel export (same filters/permissions as history)."""
    built, err = _history_filter(sess, q)
    if err:
        send_json(h, err[0], {"ok": False, "error": err[1]})
        return
    cond, args, include_user = built
    c = db()
    rows = c.execute(
        "SELECT r.*, u.name AS user_name, u.phone AS user_phone, "
        "d.device_type AS dev_type, d.device_model AS dev_model, d.status AS dev_status, d.raw_json AS dev_raw "
        "FROM scan_records r LEFT JOIN users u ON u.id=r.user_id "
        "LEFT JOIN devices d ON d.serial=r.serial "
        "WHERE " + cond + " ORDER BY r.scanned_at DESC, r.id DESC LIMIT 10000", args).fetchall()
    c.close()
    out = []
    for r in rows:
        try:
            raw_obj = json.loads(r["dev_raw"]) if r["dev_raw"] else {}
        except Exception:
            raw_obj = {}
        if not isinstance(raw_obj, dict):
            raw_obj = {}
        out.append({
            "scanned_at": r["scanned_at"], "serial": r["serial"], "result": r["result"],
            "group_name": r["group_name"] or "", "box_no": r["box_no"] or "",
            "box_label": r["box_label"] or "", "box_seq": r["box_seq"],
            "supplier": r["supplier"] or "", "remark": r["remark"] or "",
            "device_type": r["device_type"] or r["dev_type"] or "",
            "device_model": r["device_model"] or r["dev_model"] or "",
            "status": r["status"] or r["dev_status"] or "",
            "raw_scan": r["raw_scan"] or r["serial"],
            "match_type": r["match_type"] or "raw",
            "raw": raw_obj,
            "user_name": r["user_name"] or "", "user_phone": r["user_phone"] or "",
        })
    send_json(h, 200, {"ok": True, "rows": out, "total": len(out)})

def api_history_delete(h, sess):
    f = read_json(h)
    ids = f.get("ids") or []
    if not isinstance(ids, list) or not ids:
        send_json(h, 400, {"ok": False, "error": "请提供要删除的记录"})
        return
    clean = []
    for v in ids[:500]:
        try:
            clean.append(int(v))
        except Exception:
            continue
    if not clean:
        send_json(h, 400, {"ok": False, "error": "记录编号不正确"})
        return
    c = db()
    ph = ",".join("?" * len(clean))
    rows = c.execute(
        "SELECT id, user_id, date, result FROM scan_records WHERE id IN (" + ph + ")",
        clean).fetchall()
    is_admin = sess["role"] == "admin"
    deletable = []
    skipped = len(clean) - len(rows)
    for r in rows:
        if is_admin or r["user_id"] == sess["user_id"]:
            deletable.append(r)
        else:
            skipped += 1
    deleted = 0
    if deletable:
        del_ids = [r["id"] for r in deletable]
        ph2 = ",".join("?" * len(del_ids))
        c.execute("DELETE FROM scan_records WHERE id IN (" + ph2 + ")", del_ids)
        deleted = len(del_ids)
        groups = {}
        for r in deletable:
            g = groups.setdefault((r["user_id"], r["date"]), [0, 0])
            g[0] += 1
            if r["result"] == "found":
                g[1] += 1
        for (uid, d), (tot, suc) in groups.items():
            c.execute(
                "UPDATE daily_stats SET total=MAX(0,total-?), success=MAX(0,success-?) "
                "WHERE user_id=? AND date=?", (tot, suc, uid, d))
    c.commit()
    c.close()
    send_json(h, 200, {"ok": True, "deleted": deleted, "skipped": skipped})

def _range_sums(c, user_id, start, end):
    r = c.execute(
        "SELECT COALESCE(SUM(total),0) AS t, COALESCE(SUM(success),0) AS s FROM daily_stats "
        "WHERE user_id=? AND date>=? AND date<=?", (user_id, start, end)).fetchone()
    return {"total": int(r["t"]), "success": int(r["s"]), "notFound": int(r["t"]) - int(r["s"])}

def api_stats_mine(h, sess):
    today = today_str()
    ws = week_start_str()
    ms = month_start_str()
    c = db()
    t = _range_sums(c, sess["user_id"], today, today)
    w = _range_sums(c, sess["user_id"], ws, today)
    m = _range_sums(c, sess["user_id"], ms, today)
    days = []
    base = date.today()
    wanted = [(base - timedelta(days=i)).isoformat() for i in range(29, -1, -1)]
    got = {r["date"]: {"total": r["total"], "success": r["success"]}
           for r in c.execute("SELECT date,total,success FROM daily_stats WHERE user_id=? AND date>=? AND date<=?",
                              (sess["user_id"], wanted[0], today))}
    for d in wanted:
        v = got.get(d, {"total": 0, "success": 0})
        days.append({"date": d, "total": v["total"], "success": v["success"]})
    c.close()
    send_json(h, 200, {"ok": True, "today": t, "week": w, "month": m, "daily": days})

def _daily_list(c, user_id, start, end):
    """Daily breakdown for [start, end] (inclusive), zero-filled, from daily_stats."""
    d0 = date.fromisoformat(start)
    d1 = date.fromisoformat(end)
    got = {r["date"]: (r["total"], r["success"]) for r in c.execute(
        "SELECT date,total,success FROM daily_stats WHERE user_id=? AND date>=? AND date<=?",
        (user_id, start, end))}
    out = []
    d = d0
    while d <= d1:
        ds = d.isoformat()
        t, s = got.get(ds, (0, 0))
        out.append({"date": ds, "total": t, "success": s, "notFound": t - s})
        d += timedelta(days=1)
    return out

def _total_sums(c, user_id):
    r = c.execute("SELECT COALESCE(SUM(total),0) AS t, COALESCE(SUM(success),0) AS s FROM daily_stats WHERE user_id=?", (user_id,)).fetchone()
    return {"total": int(r["t"]), "success": int(r["s"]), "notFound": int(r["t"]) - int(r["s"])}

def api_stats_range(h, sess, q):
    """One dimension at a time: scope=week|month|all. Lazy-loaded by the frontend on click."""
    scope = (q.get("scope") or [""])[0].strip()
    if scope not in ("week", "month", "all"):
        send_json(h, 400, {"ok": False, "error": "参数不正确"})
        return
    uid_param = (q.get("userId") or [""])[0].strip()
    target_uid = sess["user_id"]
    if uid_param:
        try:
            target_uid = int(uid_param)
        except Exception:
            send_json(h, 400, {"ok": False, "error": "用户参数不正确"})
            return
        if sess["role"] != "admin" and target_uid != sess["user_id"]:
            send_json(h, 403, {"ok": False, "error": "仅管理员可查看他人记录"})
            return
    today = today_str()
    c = db()
    if scope == "week":
        ws = week_start_str()
        days = _daily_list(c, target_uid, ws, today)
        totals = _range_sums(c, target_uid, ws, today)
        c.close()
        send_json(h, 200, {"ok": True, "scope": "week", "start": ws, "end": today, "totals": totals, "daily": days})
        return
    if scope == "month":
        ms = month_start_str()
        days = _daily_list(c, target_uid, ms, today)
        totals = _range_sums(c, target_uid, ms, today)
        c.close()
        send_json(h, 200, {"ok": True, "scope": "month", "start": ms, "end": today, "totals": totals, "daily": days})
        return
    totals = _total_sums(c, target_uid)
    first = c.execute("SELECT MIN(date) AS d FROM daily_stats WHERE user_id=?", (target_uid,)).fetchone()["d"]
    out = {"ok": True, "scope": "all", "totals": totals, "firstDate": first}
    if sess["role"] == "admin":
        users = c.execute("SELECT id, phone, name, role, active FROM users ORDER BY role DESC, id").fetchall()
        per_user = []
        for u in users:
            t = _total_sums(c, u["id"])
            fd = c.execute("SELECT MIN(date) AS d FROM daily_stats WHERE user_id=?", (u["id"],)).fetchone()["d"]
            per_user.append({"user_id": u["id"], "phone": u["phone"], "name": u["name"], "role": u["role"],
                             "active": u["active"], "total": t["total"], "success": t["success"],
                             "notFound": t["notFound"], "firstDate": fd})
        out["users"] = per_user
    c.close()
    send_json(h, 200, out)

def api_import_template(h, sess):
    """CSV import template with the correct column headers."""
    import csv as _csv
    import io as _io
    buf = _io.StringIO()
    w = _csv.writer(buf)
    w.writerow(["串码", "设备类型", "设备型号", "供应商", "状态", "备注"])
    w.writerow(["SN20260001", "手机", "iPhone 13", "供应商A", "待分拣", "示例行，请删除后填写真实数据"])
    w.writerow(["SN20260002", "电脑", "ThinkPad T14", "供应商B", "待分拣", ""])
    data = "\ufeff" + buf.getvalue()
    send(h, 200, data, "text/csv; charset=utf-8",
         [("Content-Disposition", 'attachment; filename="import-template.csv"')])

def api_stats_all(h, sess):
    if sess["role"] != "admin":
        send_json(h, 403, {"ok": False, "error": "仅管理员可查看"})
        return
    today = today_str()
    ws = week_start_str()
    ms = month_start_str()
    c = db()
    users = c.execute("SELECT id, phone, name, role, active FROM users ORDER BY role DESC, id").fetchall()
    out = []
    for u in users:
        out.append({"user_id": u["id"], "phone": u["phone"], "name": u["name"], "role": u["role"],
                    "active": u["active"],
                    "today": _range_sums(c, u["id"], today, today),
                    "week": _range_sums(c, u["id"], ws, today),
                    "month": _range_sums(c, u["id"], ms, today)})
    c.close()
    send_json(h, 200, {"ok": True, "users": out})

def api_box_state_get(h, sess):
    c = db()
    boxes = {row["group_name"]: row["current_box_no"] for row in c.execute("SELECT group_name, current_box_no FROM box_state WHERE user_id=? ORDER BY group_name", (sess["user_id"],))}
    c.close()
    send_json(h, 200, {"ok": True, "boxes": boxes})

def api_box_state_post(h, sess):
    f = read_json(h)
    group = str(f.get("group", "") or "").strip()
    box_no = str(f.get("boxNo", "") or "").strip().upper()
    force = bool(f.get("force"))
    if not group or not box_no:
        send_json(h, 400, {"ok": False, "error": "请提供分组与箱号"})
        return
    c = db()
    # A box number already used by another account for this group is not
    # taken silently: report the conflict and let the user confirm. With
    # force=true the user has confirmed and the switch proceeds.
    if not force:
        other = box_in_use_by_other(c, group, box_no, sess["user_id"])
        if other:
            c.close()
            send_json(h, 400, {"ok": False, "error": "box_conflict",
                               "boxConflict": {"boxNo": box_no, "otherName": other}})
            return
    # Switching to a different box moves the current user's most recent
    # successful scan in this group into the new box as its first item
    # (mirrors the original tool's moveLatestRecordToNewBox). Reset endpoints
    # do not go through here, so a reset never moves a record.
    old_row = c.execute("SELECT current_box_no FROM box_state WHERE group_name=? AND user_id=?", (group, sess["user_id"])).fetchone()
    old_box = old_row["current_box_no"] if old_row else ""
    moved = None
    if old_box and old_box != box_no:
        mv = move_latest_record_to_box(c, sess["user_id"], group, box_no)
        if mv:
            moved = {"serial": mv["serial"], "boxNo": box_no, "boxSeq": 1,
                     "boxLabel": box_label_for(group, box_no), "oldBoxNo": mv["oldBoxNo"]}
    c.execute(
        "INSERT INTO box_state(group_name,user_id,current_box_no,updated_by,updated_at) VALUES(?,?,?,?,?) "
        "ON CONFLICT(group_name,user_id) DO UPDATE SET current_box_no=excluded.current_box_no, updated_by=excluded.updated_by, updated_at=excluded.updated_at",
        (group, sess["user_id"], box_no, sess["user_id"], datetime.now().isoformat()))
    remember_box(c, sess["user_id"], group, box_no)
    c.commit()
    c.close()
    send_json(h, 200, {"ok": True, "group": group, "boxNo": box_no, "moved": moved})

def api_admin_users(h, sess):
    if sess["role"] != "admin":
        send_json(h, 403, {"ok": False, "error": "仅管理员可查看"})
        return
    c = db()
    rows = c.execute("SELECT * FROM users ORDER BY role DESC, id").fetchall()
    c.close()
    send_json(h, 200, {"ok": True, "users": [public_user(r) for r in rows]})

def api_admin_create_user(h, sess):
    if sess["role"] != "admin":
        send_json(h, 403, {"ok": False, "error": "仅管理员可操作"})
        return
    f = read_json(h)
    phone = str(f.get("phone", "") or "").strip()
    name = str(f.get("name", "") or "").strip()
    pw = str(f.get("password", "") or "")
    role = str(f.get("role", "user") or "user")
    if role not in ("admin", "user"):
        role = "user"
    if not re.fullmatch(r"1\d{10}", phone):
        send_json(h, 400, {"ok": False, "error": "手机号格式不正确（11 位，以 1 开头）"})
        return
    if not name:
        send_json(h, 400, {"ok": False, "error": "请填写姓名"})
        return
    if not valid_password(pw):
        send_json(h, 400, {"ok": False, "error": PW_RULE_MSG})
        return
    salt = secrets.token_hex(16)
    hsh = hash_pw(pw, salt)
    c = db()
    try:
        cur = c.execute(
            "INSERT INTO users(phone,name,pw_hash,salt,role,active,created_at) VALUES(?,?,?,?,?,1,?)",
            (phone, name, hsh, salt, role, datetime.now().isoformat()))
        c.commit()
        uid = cur.lastrowid
    except sqlite3.IntegrityError:
        c.close()
        send_json(h, 400, {"ok": False, "error": "该手机号已存在"})
        return
    r = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    c.close()
    send_json(h, 200, {"ok": True, "user": public_user(r)})

def api_admin_reset_pw(h, sess, uid):
    if sess["role"] != "admin":
        send_json(h, 403, {"ok": False, "error": "仅管理员可操作"})
        return
    f = read_json(h)
    pw = str(f.get("password", "") or "")
    if not valid_password(pw):
        send_json(h, 400, {"ok": False, "error": PW_RULE_MSG})
        return
    c = db()
    r = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if not r:
        c.close()
        send_json(h, 404, {"ok": False, "error": "用户不存在"})
        return
    salt = secrets.token_hex(16)
    c.execute("UPDATE users SET pw_hash=?, salt=? WHERE id=?", (hash_pw(pw, salt), salt, uid))
    c.commit()
    c.close()
    send_json(h, 200, {"ok": True})

def api_admin_set_active(h, sess, uid):
    if sess["role"] != "admin":
        send_json(h, 403, {"ok": False, "error": "仅管理员可操作"})
        return
    f = read_json(h)
    active = 1 if f.get("active") in (1, True, "1", "true") else 0
    c = db()
    r = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if not r:
        c.close()
        send_json(h, 404, {"ok": False, "error": "用户不存在"})
        return
    if r["phone"] == SEED_ADMIN_PHONE and active == 0:
        c.close()
        send_json(h, 400, {"ok": False, "error": "不能停用初始管理员账号"})
        return
    c.execute("UPDATE users SET active=? WHERE id=?", (active, uid))
    c.commit()
    c.close()
    send_json(h, 200, {"ok": True})

def api_me_password(h, sess):
    f = read_json(h)
    old = str(f.get("oldPassword", "") or "")
    new = str(f.get("newPassword", "") or "")
    if not valid_password(new):
        send_json(h, 400, {"ok": False, "error": PW_RULE_MSG})
        return
    c = db()
    r = c.execute("SELECT * FROM users WHERE id=?", (sess["user_id"],)).fetchone()
    if not r or not hmac_compare(hash_pw(old, r["salt"]), r["pw_hash"]):
        c.close()
        send_json(h, 400, {"ok": False, "error": "原密码不正确"})
        return
    salt = secrets.token_hex(16)
    c.execute("UPDATE users SET pw_hash=?, salt=? WHERE id=?", (hash_pw(new, salt), salt, sess["user_id"]))
    c.commit()
    c.close()
    send_json(h, 200, {"ok": True})

# ---------------- HTTP handler ----------------
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def do_GET(self):
        self.route()

    def do_POST(self):
        self.route()

    def do_OPTIONS(self):
        # 跨域预检（仅当配置了 RECYCLE_CORS_ORIGINS 时才回 CORS 头）：
        # JSON POST 会先发 OPTIONS，须回 204 + CORS 头。
        origin = self.headers.get("Origin")
        self.send_response(204)
        if origin in CORS_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Credentials", "true")
            self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Vary", "Origin")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def route(self):
        maybe_prune()
        try:
            parsed = urlparse(self.path)
            path = parsed.path or "/"
            q = parse_qs(parsed.query)
            # Be robust to being mounted with or without the RECYCLE_BASE_PATH prefix.
            if BASE_PATH and (path == BASE_PATH or path.startswith(BASE_PATH + "/")):
                path = path[len(BASE_PATH):] or "/"
            if len(path) > 1 and path.endswith("/"):
                path = path.rstrip("/")
            if path == "":
                path = "/"

            if self.command == "GET" and path == "/":
                serve_static_file(self, "index.html")
                return
            if self.command == "GET" and path.startswith("/static/"):
                serve_static_file(self, path[len("/static/"):])
                return
            if self.command == "GET" and path == "/captcha.png":
                tok, code = captcha_new()
                extra = [("Set-Cookie", "captcha_id=" + tok + "; HttpOnly; Path=" + COOKIE_PATH + "; Max-Age=300")]
                send(self, 200, captcha_png(code), "image/png", extra)
                return
            if self.command == "POST" and path == "/api/login":
                api_login(self)
                return
            if self.command == "POST" and path == "/api/logout":
                api_logout(self)
                return
            if self.command == "GET" and path == "/api/me":
                sess, tok = need_login(self)
                api_me(self, sess, tok)
                return

            # All other /api/* require a session.
            if not path.startswith("/api/"):
                send_json(self, 404, {"ok": False, "error": "not_found"})
                return
            sess, _tok = need_login(self)
            if not sess:
                send_json(self, 401, {"ok": False, "error": "请先登录"})
                return

            if self.command == "POST" and path == "/api/import":
                api_import(self, sess)
                return
            if self.command == "GET" and path == "/api/import/batches":
                api_import_batches(self, sess)
                return
            if self.command == "GET" and path == "/api/import/template":
                api_import_template(self, sess)
                return
            if self.command == "GET" and path == "/api/import/clear":
                api_import_clear_counts(self, sess)
                return
            if self.command == "POST" and path == "/api/import/clear":
                api_import_clear(self, sess)
                return
            if self.command == "GET" and path == "/api/devices":
                api_devices(self, sess, q)
                return
            if self.command == "POST" and path == "/api/scan":
                api_scan(self, sess)
                return
            if self.command == "GET" and path == "/api/overview":
                api_overview(self, sess)
                return
            if self.command == "GET" and path == "/api/history":
                api_history(self, sess, q)
                return
            if self.command == "GET" and path == "/api/history/export":
                api_history_export(self, sess, q)
                return
            if self.command == "GET" and path == "/api/history/export-data":
                api_history_export_data(self, sess, q)
                return
            if self.command == "POST" and path == "/api/history/delete":
                api_history_delete(self, sess)
                return
            if self.command == "GET" and path == "/api/box-history":
                api_box_history(self, sess, q)
                return
            if self.command == "GET" and path == "/api/box-state/all":
                api_box_state_all(self, sess)
                return
            if self.command == "GET" and path == "/api/box-items":
                api_box_items(self, sess, q)
                return
            if self.command == "GET" and path == "/api/packed":
                api_packed_item(self, sess, q)
                return
            if self.command == "GET" and path == "/api/stats/mine":
                api_stats_mine(self, sess)
                return
            if self.command == "GET" and path == "/api/stats/range":
                api_stats_range(self, sess, q)
                return
            if self.command == "GET" and path == "/api/stats/all":
                api_stats_all(self, sess)
                return
            if self.command == "GET" and path == "/api/box-state":
                api_box_state_get(self, sess)
                return
            if self.command == "POST" and path == "/api/box-state":
                api_box_state_post(self, sess)
                return
            if self.command == "POST" and path == "/api/box-state/reset":
                api_box_state_reset(self, sess)
                return
            if self.command == "POST" and path == "/api/box-state/reset-all":
                api_box_state_reset_all(self, sess)
                return
            if self.command == "POST" and path == "/api/move-packed":
                api_move_packed(self, sess)
                return
            if self.command == "GET" and path == "/api/admin/users":
                api_admin_users(self, sess)
                return
            if self.command == "POST" and path == "/api/admin/users":
                api_admin_create_user(self, sess)
                return
            m = re.fullmatch(r"/api/admin/users/(\d+)/password", path)
            if self.command == "POST" and m:
                api_admin_reset_pw(self, sess, int(m.group(1)))
                return
            m = re.fullmatch(r"/api/admin/users/(\d+)/active", path)
            if self.command == "POST" and m:
                api_admin_set_active(self, sess, int(m.group(1)))
                return
            if self.command == "POST" and path == "/api/me/password":
                api_me_password(self, sess)
                return
            send_json(self, 404, {"ok": False, "error": "not_found"})
        except BrokenPipeError:
            pass
        except Exception as e:
            import traceback
            traceback.print_exc()
            try:
                send_json(self, 500, {"ok": False, "error": "server_error: " + str(e)[:200]})
            except Exception:
                pass

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=18095)
    a = ap.parse_args()
    init_db()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print("Listening on http://%s:%d  data=%s base=%s" % (a.host, a.port, DATA_DIR, BASE_PATH or "/"), flush=True)
    srv.serve_forever()

if __name__ == "__main__":
    main()
