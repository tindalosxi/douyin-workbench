"""宿主模式：内置登录、会话与角色（管理员 / 编辑 / 只读）。

启用方式：启动时设置环境变量 LCT_HOST_MODE=1。
首次启动前先建管理员：

    python tools/host_admin.py create-admin admin

所有登录用户共享同一个团队工作区（当前绑定的抖音账号），
区别在角色：admin 可进系统设置/采集/账号，editor 可做业务写操作，viewer 只读。
"""
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from . import db

COOKIE_NAME = "lct_session"
SESSION_DAYS = 7
PBKDF2_ITERATIONS = 240_000
ROLES = ("admin", "editor", "viewer")
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")

_TABLE = """
CREATE TABLE IF NOT EXISTS host_users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT NOT NULL UNIQUE,
  display_name TEXT NOT NULL DEFAULT '',
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'editor',
  disabled INTEGER NOT NULL DEFAULT 0,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS host_sessions (
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL,
  created_at TEXT,
  expires_at TEXT,
  last_seen TEXT
);
CREATE INDEX IF NOT EXISTS idx_host_sessions_user ON host_sessions(user_id);
"""


def enabled():
    return os.environ.get("LCT_HOST_MODE") == "1"


def ensure_tables():
    connection = db.conn()
    connection.executescript(_TABLE)
    connection.commit()


def _hash(password):
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return "pbkdf2_sha256$%d$%s$%s" % (PBKDF2_ITERATIONS, salt.hex(), digest.hex())


def verify_password(password, stored):
    try:
        algorithm, iterations, salt, digest = str(stored or "").split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt),
                                     int(iterations))
        return hmac.compare_digest(actual.hex(), digest)
    except (ValueError, TypeError):
        return False


def _clean_user(row):
    return {"id": row["id"], "username": row["username"], "display_name": row["display_name"],
            "role": row["role"], "disabled": bool(row["disabled"]),
            "created_at": row["created_at"]}


def _validate(username, password, role):
    username = (username or "").strip()
    if not USERNAME_RE.match(username):
        raise ValueError("用户名需为 3-32 位字母、数字、点、下划线或短横线。")
    if len(str(password or "")) < 8:
        raise ValueError("密码至少 8 位。")
    if role not in ROLES:
        raise ValueError("角色只能是 admin / editor / viewer。")


def create_user(username, password, role="editor", display_name=""):
    ensure_tables()
    _validate(username, password, role)
    if db.one("SELECT id FROM host_users WHERE username=?", (username,)):
        raise ValueError("用户名已存在。")
    timestamp = db.now()
    db.execute(
        "INSERT INTO host_users(username,display_name,password_hash,role,disabled,created_at,updated_at) "
        "VALUES(?,?,?,?,0,?,?)",
        (username, (display_name or username).strip(), _hash(password), role, timestamp, timestamp))
    return dict(db.one("SELECT * FROM host_users WHERE username=?", (username,)))


def list_users():
    ensure_tables()
    return [_clean_user(row) for row in db.query(
        "SELECT * FROM host_users ORDER BY id")]


def users_count():
    ensure_tables()
    return db.one("SELECT COUNT(*) AS n FROM host_users")["n"]


def authenticate(username, password):
    ensure_tables()
    row = db.one("SELECT * FROM host_users WHERE username=?", ((username or "").strip(),))
    if not row or row["disabled"] or not verify_password(password, row["password_hash"]):
        return None
    return _clean_user(row)


def _token_hash(token):
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def issue_session(user_id):
    ensure_tables()
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    db.execute(
        "INSERT INTO host_sessions(token_hash,user_id,created_at,expires_at,last_seen) VALUES(?,?,?,?,?)",
        (_token_hash(token), user_id, now.isoformat(timespec="seconds"),
         (now + timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds"),
         now.isoformat(timespec="seconds")))
    return token


def session_user(token):
    if not token:
        return None
    ensure_tables()
    row = db.one(
        "SELECT u.* FROM host_sessions s JOIN host_users u ON u.id=s.user_id "
        "WHERE s.token_hash=? AND s.expires_at>? AND u.disabled=0",
        (_token_hash(token), datetime.now(timezone.utc).isoformat(timespec="seconds")))
    if not row:
        return None
    db.execute("UPDATE host_sessions SET last_seen=? WHERE token_hash=?",
               (db.now(), _token_hash(token)))
    return _clean_user(row)


def revoke_session(token):
    if token:
        ensure_tables()
        db.execute("DELETE FROM host_sessions WHERE token_hash=?", (_token_hash(token),))


def purge_expired_sessions():
    ensure_tables()
    db.execute("DELETE FROM host_sessions WHERE expires_at<=?",
               (datetime.now(timezone.utc).isoformat(timespec="seconds"),))


def cookie_token(header):
    for part in str(header or "").split(";"):
        name, _, value = part.strip().partition("=")
        if name == COOKIE_NAME:
            return value.strip()
    return None


def set_password(username, password):
    if len(str(password or "")) < 8:
        raise ValueError("密码至少 8 位。")
    ensure_tables()
    row = db.one("SELECT id FROM host_users WHERE username=?", (username,))
    if not row:
        raise ValueError("用户不存在。")
    db.execute("UPDATE host_users SET password_hash=?,updated_at=? WHERE id=?",
               (_hash(password), db.now(), row["id"]))
    db.execute("DELETE FROM host_sessions WHERE user_id=?", (row["id"],))


def set_disabled(username, disabled):
    ensure_tables()
    row = db.one("SELECT id,role FROM host_users WHERE username=?", (username,))
    if not row:
        raise ValueError("用户不存在。")
    if disabled and row["role"] == "admin":
        admins = db.one("SELECT COUNT(*) AS n FROM host_users WHERE role='admin' AND disabled=0")
        if admins["n"] <= 1:
            raise ValueError("不能停用最后一个管理员。")
    db.execute("UPDATE host_users SET disabled=?,updated_at=? WHERE id=?",
               (1 if disabled else 0, db.now(), row["id"]))
    if disabled:
        db.execute("DELETE FROM host_sessions WHERE user_id=?", (row["id"],))


def bootstrap_from_env():
    """没有用户时用环境变量建首个管理员；否则返回 False 由调用方提示。"""
    if not enabled():
        return True
    ensure_tables()
    if users_count():
        return True
    username = (os.environ.get("LCT_ADMIN_USER") or "admin").strip()
    password = os.environ.get("LCT_ADMIN_PASSWORD") or ""
    if not password:
        return False
    create_user(username, password, "admin", "管理员")
    return True


def resolve(handler):
    """server.Handler.workspace_resolver：返回 (workspace_id, role) 或 None。"""
    token = cookie_token(handler.headers.get("Cookie"))
    user = session_user(token)
    if not user:
        return None
    handler.host_user = user
    workspace = int(db.get_setting("self_account_id", "1") or 1)
    role = "admin" if user["role"] == "admin" else "user"
    return workspace, role


def public_path(path, method):
    if method == "GET" and (path in ("/", "/index.html", "/admin", "/admin/", "/favicon.ico")
                            or path.startswith("/web/")):
        return True
    return path in ("/api/auth/login", "/api/auth/me", "/api/auth/logout")


def login(username, password, client_ip):
    user = authenticate(username, password)
    if not user:
        return None
    token = issue_session(user["id"])
    return user, token
