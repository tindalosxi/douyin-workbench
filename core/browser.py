"""Local browser collector bridge (CDP). Python side: launch, configure, parse."""
import ctypes
import hashlib
import json
import logging
import os
import random
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import threading

from . import addresspool, db, trace

try:
    import psutil
except Exception:  # 沙箱/精简环境没有 psutil 时退回 PowerShell
    psutil = None

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CDP_SCRIPT = os.path.join(BASE, "collector", "cdp.mjs")
DEFAULT_PROFILE = os.path.join(db.DATA_DIR, "browser-profile")
# 地址池里每个出口地址单独一份 profile（只复制登录 Cookie，不复制缓存）
ADDR_PROFILE_ROOT = os.path.join(db.DATA_DIR, "browser-profiles")
# 关键词搜索专用的后台 profile：采集一律无头跑在这里，绝不在用户窗口里开标签页
BG_PROFILE = os.path.join(db.DATA_DIR, "browser-profile-bg")
# 所有辅助子进程一律不弹控制台窗口（Windows 下 powershell/python 会闪黑框）
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/microsoft-edge",
]
DEFAULT_PORT = 9224
_PORT_CACHE = {"value": 0}
_LOGIN_WINDOW = {"pid": 0}
LOGIN_MARKER = os.path.join(db.DATA_DIR, "login-window.json")
_log = logging.getLogger(__name__)


def _configured_port():
    try:
        value = int(db.get_setting("cdp_port", str(DEFAULT_PORT)) or DEFAULT_PORT)
    except ValueError:
        value = DEFAULT_PORT
    # 9222 是老默认端口，常被其他抖音/TikTok 脚本占用；工作台固定让到 9224。
    return DEFAULT_PORT if value == 9222 else value


def find_browser():
    configured = db.get_setting("browser_path", "").strip()
    if configured and os.path.isfile(configured):
        return configured
    for p in CANDIDATES:
        if os.path.isfile(p):
            return p
    return ""


def profile_dir():
    return db.get_setting("cdp_profile", "").strip() or DEFAULT_PROFILE


def port():
    """工作台自己的 CDP 端口。

    9222 经常被别的抖音/TikTok 采集脚本占用；如果占用者的 profile 不是本工作台，
    继续复用会读到别人的登录态和页面。这里自动让到下一个空闲端口，并缓存结果。
    """
    if _PORT_CACHE["value"]:
        return _PORT_CACHE["value"]
    if os.environ.get("LCT_TEST_MODE") == "1":
        _PORT_CACHE["value"] = _configured_port()
        return _PORT_CACHE["value"]
    base = _configured_port()
    if _collector_browser_pid(base) or not _cdp_alive(base):
        _PORT_CACHE["value"] = base
        return base
    for candidate in range(base + 1, base + 5):
        if _port_is_free(candidate):
            _PORT_CACHE["value"] = candidate
            return candidate
    _PORT_CACHE["value"] = base
    return base


def _port_is_free(value):
    try:
        with socket.create_connection(("127.0.0.1", value), timeout=0.3):
            return False
    except OSError:
        return True


def _copy_shared(src, dst):
    """Copy a file even while Chromium holds it open.

    Chromium opens its cookie jar without FILE_SHARE flags Python's normal open
    respects, so shutil.copy2 raises WinError 32. Ask Win32 for a shared read.
    """
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                wintypes.HANDLE]
    handle = k32.CreateFileW(
        src, 0x80000000,  # GENERIC_READ
        0x1 | 0x2 | 0x4,  # FILE_SHARE_READ | WRITE | DELETE
        None, 3, 0x80, None)  # OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL
    if handle == wintypes.HANDLE(-1).value or handle is None:
        raise OSError(ctypes.get_last_error(), "CreateFileW failed")
    try:
        chunk = ctypes.create_string_buffer(1 << 20)
        read = wintypes.DWORD(0)
        data = bytearray()
        while k32.ReadFile(handle, chunk, len(chunk), ctypes.byref(read), None):
            if read.value == 0:
                break
            data.extend(chunk.raw[:read.value])
        with open(dst, "wb") as f:
            f.write(data)
    finally:
        k32.CloseHandle(handle)


# ---------------------------------------------------------------- 地址池 profile

def _master_jar():
    """主 profile 里的 Cookie 文件（登录态就存在这里）。"""
    prof = profile_dir()
    for rel in ("Default/Network/Cookies", "Default/Cookies"):
        cand = os.path.join(prof, *rel.split("/"))
        if os.path.isfile(cand):
            return cand
    return ""


def _shared_copy(src, dst):
    """复制被浏览器占着的文件；普通复制失败就返回 False（不抛）。"""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        _copy_shared(src, dst)
        return True
    except Exception:
        try:
            shutil.copy2(src, dst)
            return True
        except OSError:
            return False


def export_cookies(path):
    """问正在运行的登录浏览器要抖音 Cookie 明文，写进 path。

    比复制 Cookie 文件可靠：Chromium 运行时锁着那个 SQLite，新版还有 App-Bound 加密，
    复制过去未必解不开。CDP 直接返回明文，正好用来灌给地址池的临时 profile。
    """
    if not _cdp_alive():
        return {"ok": False, "error": "BROWSER_NOT_RUNNING"}
    script = os.path.join(os.path.dirname(CDP_SCRIPT), "cookie_export.mjs")
    if not os.path.isfile(script):
        return {"ok": False, "error": "NO_SCRIPT"}
    try:
        proc = subprocess.run([_node_bin() or "node", script, str(port()), path],
                              capture_output=True, timeout=25, cwd=BASE)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, str(exc)[:120])}
    text = proc.stdout.decode("utf-8", "replace")
    marker = "__COOKIES__"
    if marker not in text:
        return {"ok": False, "error": "NO_RESULT",
                "detail": proc.stderr.decode("utf-8", "replace")[-200:]}
    try:
        return json.loads(text.split(marker)[-1].strip().splitlines()[0])
    except (ValueError, IndexError):
        return {"ok": False, "error": "BAD_RESULT"}


def address_profile(address):
    """给一个出口地址准备独立 profile，并把登录态带过去。

    Chromium 的 user-data-dir 是排他的，所以并发采集必须每个地址一份目录。
    登录态有两条路：
      1. 登录浏览器开着 -> 走 CDP 导出 Cookie 明文（cookies.json），采集器启动后灌进去；
         这是主路径，因为运行中的 Chromium 会锁住 Cookie 库，复制不可靠。
      2. 登录浏览器没开 -> 退回复制 `Local State` + Cookie 库（几十 KB，不复制缓存）。
    """
    if not address:
        return {"path": "", "primed": False, "reason": "NO_ADDRESS"}
    ident = "%s|%s|%d|%s" % (address.get("protocol") or "http", address.get("host") or "",
                             int(address.get("port") or 0), address.get("username") or "")
    key = hashlib.sha1(ident.encode("utf-8")).hexdigest()[:8]
    path = os.path.join(ADDR_PROFILE_ROOT, "addr-%s-%s" % (address.get("id"), key))
    os.makedirs(path, exist_ok=True)
    # 上一轮留下的明文 Cookie 先清掉：每次采集都重新导，过期的不该继续用
    cookies_file = os.path.join(path, "lct-cookies.json")
    for stale in (cookies_file, os.path.join(path, "lct-primed.json")):
        try:
            os.remove(stale)
        except OSError:
            pass
    exported = export_cookies(cookies_file)
    if exported.get("ok"):
        return {"path": path, "primed": True, "via": "cdp", "cookies_file": cookies_file,
                "cookie_count": int(exported.get("count") or 0), "reason": ""}
    jar = _master_jar()
    if not jar:
        return {"path": path, "primed": False, "via": "none", "reason": "NO_MASTER_SESSION",
                "export_error": exported.get("error") or ""}
    source = profile_dir()
    copied = []
    for rel in ("Local State", "Default/Preferences", "Default/Network/Cookies", "Default/Cookies"):
        src = os.path.join(source, *rel.split("/"))
        if not os.path.isfile(src):
            continue
        if rel == "Default/Cookies" and os.path.isfile(os.path.join(path, "Default", "Network", "Cookies")):
            continue
        if _shared_copy(src, os.path.join(path, *rel.split("/"))):
            copied.append(rel)
    if not any(rel.endswith("Cookies") for rel in copied):
        return {"path": path, "primed": False, "via": "copy", "reason": "COOKIE_COPY_FAILED",
                "export_error": exported.get("error") or ""}
    return {"path": path, "primed": True, "via": "copy", "cookie_count": 0,
            "jar": jar, "copied": copied, "reason": ""}


def _free_port(low=9400, high=9899):
    """找一个本机空闲端口给这台采集浏览器用，避免和登录浏览器抢 9222。"""
    for _ in range(80):
        candidate = random.randint(low, high)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", candidate))
                return candidate
            except OSError:
                continue
    return 0


# ---------------------------------------------------------------- 采集

def background_profile():
    """关键词搜索专用的后台 profile：无头、独立目录，不在用户窗口里开标签页。

    登录态来源按可靠性排序：
      1. 登录浏览器开着 -> CDP 导 Cookie 明文，采集器启动时灌进去；
      2. 关着 -> 这个后台 profile 自己在上一轮已经存过 Cookie，直接用；
      3. 都不行 -> 复制主 profile 的 Cookie 库（文件没被占用时可用）。
    """
    os.makedirs(BG_PROFILE, exist_ok=True)
    cookies_file = os.path.join(BG_PROFILE, "lct-cookies.json")
    try:
        if os.path.isfile(cookies_file):
            os.remove(cookies_file)
    except OSError:
        pass
    exported = export_cookies(cookies_file)
    if exported.get("ok"):
        return {"path": BG_PROFILE, "primed": True, "via": "cdp",
                "cookies_file": cookies_file, "cookie_count": int(exported.get("count") or 0)}
    jar = os.path.join(BG_PROFILE, "Default", "Network", "Cookies")
    if os.path.isfile(jar) and os.path.getsize(jar) > 0:
        return {"path": BG_PROFILE, "primed": True, "via": "own-profile", "cookies_file": ""}
    master = _master_jar()
    if master and _shared_copy(master, jar) and _shared_copy(
            os.path.join(profile_dir(), "Local State"), os.path.join(BG_PROFILE, "Local State")):
        return {"path": BG_PROFILE, "primed": True, "via": "copy", "cookies_file": ""}
    return {"path": BG_PROFILE, "primed": False, "via": "none",
            "reason": "NO_MASTER_SESSION", "export_error": exported.get("error") or ""}


def prune_profiles(dry_run=False):
    """清理已经不在地址池里的 addr-* 浏览器目录（多用户部署时磁盘会越堆越多）。

    只删 `addr-<id>-<hash>` 且该 id 已不在 addresses 表里的目录；
    `browser-profile-bg` 和主 profile 不动。
    """
    import re as _re
    import shutil as _shutil
    if not os.path.isdir(ADDR_PROFILE_ROOT):
        return {"removed": 0, "freed_mb": 0, "kept": 0, "dry_run": dry_run}
    keep = {int(row["id"]) for row in db.query("SELECT id FROM addresses")}
    removed = freed = kept = 0
    for name in os.listdir(ADDR_PROFILE_ROOT):
        match = _re.match(r"addr-(\d+)-", name)
        if not match:
            continue
        path = os.path.join(ADDR_PROFILE_ROOT, name)
        if int(match.group(1)) in keep:
            kept += 1
            continue
        size = 0
        for root, _dirs, files in os.walk(path):
            for item in files:
                try:
                    size += os.path.getsize(os.path.join(root, item))
                except OSError:
                    pass
        if not dry_run:
            _shutil.rmtree(path, ignore_errors=True)
        removed += 1
        freed += size
    return {"removed": removed, "freed_mb": round(freed / 1024.0 / 1024.0, 1),
            "kept": kept, "dry_run": dry_run}


def _login_via_cdp():
    """Ask a running browser for its cookie jar (the on-disk file is locked)."""
    script = os.path.join(os.path.dirname(CDP_SCRIPT), "cookie_check.mjs")
    if not os.path.isfile(script):
        return {"ok": False, "error": "NO_SCRIPT"}
    try:
        p = subprocess.run([_node_bin() or "node", script, str(port())],
                           capture_output=True, timeout=15, cwd=BASE)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"ok": False, "error": str(e)}
    text = p.stdout.decode("utf-8", "replace")
    marker = "__AUTH__"
    if marker not in text:
        return {"ok": False, "error": "NO_RESULT"}
    try:
        return json.loads(text.split(marker)[-1].strip().splitlines()[0])
    except (ValueError, IndexError):
        return {"ok": False, "error": "BAD_RESULT"}


def login_state():
    """Tell whether the persistent profile actually holds a 抖音 login.

    `sessionid` is HttpOnly, so the page cannot read it from JS. Two paths:
      - browser running  -> ask it over CDP (authoritative; the file is locked)
      - browser closed   -> read the on-disk cookie jar (we never decrypt it,
                            only check a non-empty, unexpired row exists)
    """
    import sqlite3
    import tempfile
    if _cdp_alive():
        live = _login_via_cdp()
        if live.get("ok"):
            return {"known": True, "logged_in": bool(live.get("logged_in")),
                    "reason": live.get("reason", ""), "via": "cdp",
                    "cookie_count": live.get("cookie_count", 0)}
    prof = profile_dir()
    jar = ""
    for rel in ("Default/Network/Cookies", "Network/Cookies"):
        cand = os.path.join(prof, *rel.split("/"))
        if os.path.isfile(cand):
            jar = cand
            break
    if not jar:
        return {"known": False, "logged_in": False, "reason": "NO_COOKIE_JAR",
                "hint": "还没打开过登录浏览器"}
    try:
        # 首页轮询与后台同步可能同时探测登录态，每次使用独立副本。
        with tempfile.TemporaryDirectory(prefix="lct-cookies-") as folder:
            tmp = os.path.join(folder, "Cookies")
            _copy_shared(jar, tmp)
            if os.path.isfile(jar + "-wal"):
                _copy_shared(jar + "-wal", tmp + "-wal")
            con = sqlite3.connect(tmp)
            try:
                # Chromium 加密后 value 可能为空。
                row = con.execute(
                    "SELECT length(COALESCE(value,'')) + length(COALESCE(encrypted_value,'')), "
                    "expires_utc FROM cookies WHERE name='sessionid' "
                    "AND (host_key IN ('douyin.com','.douyin.com') OR host_key LIKE '%.douyin.com') "
                    "ORDER BY expires_utc DESC LIMIT 1").fetchone()
            finally:
                con.close()
    except (OSError, sqlite3.Error):
        return {"known": False, "logged_in": False, "reason": "JAR_UNREADABLE"}
    if not row or not row[0]:
        return {"known": True, "logged_in": False, "reason": "NO_SESSION_COOKIE"}
    expires = int(row[1] or 0)
    if expires:
        # Chromium stores expiry as Windows FILETIME (µs since 1601-01-01)
        unix = expires / 1e6 - 11644473600
        if unix < time.time():
            return {"known": True, "logged_in": False, "reason": "SESSION_EXPIRED"}
    return {"known": True, "logged_in": True, "reason": "OK"}


def status():
    b = find_browser()
    lg = login_state()
    try:
        pool = addresspool.runtime()
    except Exception:  # 地址池只是采集加速手段，读不出来不能把整个状态页拖垮
        pool = {"counts": {}, "config": {}}
    return {
        "browser": b, "browser_found": bool(b),
        "port": port(), "profile": profile_dir(),
        "node_available": _node_ok(),
        "cdp_running": _cdp_alive(),
        "headless": db.get_setting("cdp_headless", "1") == "1",
        "mode": db.get_setting("collector_mode", "cdp"),
        "logged_in": lg["logged_in"], "login": lg,
        "pool": pool,
    }


def _node_bin():
    """找 Node：先看设置，再看 PATH，最后看常见安装位置。

    后台自动同步不是从终端启动的，PATH 可能比用户 shell 短，
    所以不能只依赖 which('node')。
    """
    configured = (db.get_setting("node_path", "") or "").strip()
    if configured and os.path.isfile(configured):
        return configured
    import glob
    import shutil
    found = shutil.which("node")
    if found:
        return found
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    cands = [
        os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "nodejs", "node.exe"),
        os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "nodejs", "node.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "nodejs", "node.exe"),
        os.path.join(os.environ.get("APPDATA", ""), "npm", "node.exe"),
    ]
    cands += sorted(glob.glob(os.path.join(home, ".workbuddy", "binaries", "node",
                                           "versions", "*", "node.exe")), reverse=True)
    cands += sorted(glob.glob(os.path.join(home, ".dsh", "dsh-runtimes", "*", "dependencies",
                                           "node", "bin", "node.exe")), reverse=True)
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return ""


def _node_ok():
    try:
        p = subprocess.run([_node_bin() or "node", "--version"], capture_output=True, timeout=8)
        return p.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _cdp_alive(port_num=None):
    import urllib.request
    try:
        with urllib.request.urlopen(
                "http://127.0.0.1:%d/json/version" % (port_num or port()), timeout=1.2) as r:
            return r.status == 200
    except Exception:
        return False


def _version(port_num=None):
    import urllib.request
    try:
        with urllib.request.urlopen(
                "http://127.0.0.1:%d/json/version" % (port_num or port()), timeout=1.5) as r:
            return json.load(r)
    except Exception:
        return {}


def collecting():
    return _COLLECT_LOCK.locked() or _ACTIVE_COLLECTS["n"] > 0


def _collector_browser_pid(port_num=None):
    """只认带本项目 profile 和调试端口的 msedge，避免误杀用户自己的浏览器。"""
    script = (
        "$p = Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | "
        "Where-Object { $_.CommandLine -like '*--remote-debugging-port=%d*' -and "
        "$_.CommandLine.Contains('%s') } | Select-Object -First 1 -ExpandProperty ProcessId; $p"
        % (port_num or port(), profile_dir().replace("'", "''")))
    try:
        done = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                              capture_output=True, text=True, timeout=15,
                              encoding="utf-8", errors="replace",
                              creationflags=NO_WINDOW)
        text = (done.stdout or "").strip()
        return int(text) if text.isdigit() else 0
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return 0


def _browser_command(pid):
    if psutil is not None:
        try:
            return " ".join(psutil.Process(int(pid)).cmdline())
        except Exception:
            pass
    script = ("(Get-CimInstance Win32_Process -Filter \"ProcessId=%d\").CommandLine" % int(pid))
    try:
        done = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                              capture_output=True, text=True, timeout=8,
                              encoding="utf-8", errors="replace",
                              creationflags=NO_WINDOW)
        return (done.stdout or "").strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _hide_pid(pid):
    script = os.path.join(BASE, "tools", "hide_window.py")
    if not (pid and os.path.isfile(script)):
        return
    try:
        subprocess.Popen([sys.executable, script, str(pid)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    except OSError:
        pass


def ensure_headed():
    """保证账号同步用一个「有头但隐藏」的浏览器。

    抖音对 headless 更容易弹验证；这里启动有头 Edge，马上用 Win32 隐藏窗口，
    任务栏/Alt-Tab 都不出现，同时页面仍按有头环境运行。浏览器会常驻复用，
    避免每次同步都闪一下窗口。
    """
    if os.environ.get("LCT_TEST_MODE") == "1":
        return {"ok": True, "changed": False}
    if collecting():
        return {"ok": True, "changed": False, "busy": True}
    cdp_port = port()
    pid = _collector_browser_pid(cdp_port)
    if pid:
        version = _version(cdp_port)
        if "Headless" in (version.get("User-Agent") or ""):
            if not close_browser(cdp_port):
                return {"ok": False, "error": "BROWSER_CLOSE_FAILED"}
        else:
            if "--window-position=-32000" in _browser_command(pid):
                _hide_pid(pid)
            return {"ok": True, "changed": False, "headed": True}
    if _cdp_alive(cdp_port):
        return {"ok": False, "error": "CDP_PORT_FOREIGN"}
    browser_path = find_browser()
    if not browser_path:
        return {"ok": False, "error": "BROWSER_NOT_FOUND"}
    os.makedirs(profile_dir(), exist_ok=True)
    args = [browser_path, "--remote-debugging-port=%d" % cdp_port,
            "--user-data-dir=%s" % profile_dir(),
            "--no-first-run", "--no-default-browser-check", "--disable-features=Translate",
            "--disable-session-crashed-bubble", "--hide-crash-restore-bubble",
            "--disable-blink-features=AutomationControlled",
            "--window-position=-32000,-32000", "--window-size=1280,900",
            "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
            "about:blank"]
    try:
        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    except OSError as error:
        return {"ok": False, "error": "BROWSER_START_FAILED: %s" % error}
    _hide_pid(proc.pid)
    for _ in range(60):
        if _cdp_alive(cdp_port):
            return {"ok": True, "changed": True, "pid": proc.pid}
        if proc.poll() is not None:
            break
        time.sleep(0.25)
    return {"ok": False, "error": "BROWSER_START_TIMEOUT"}


def shutdown():
    """正常退出时关掉常驻的隐藏浏览器；重启 helper 走 os._exit 会保留给新进程复用。"""
    if os.environ.get("LCT_TEST_MODE") == "1":
        return
    close_browser()




def close_browser(port_num=None):
    """通过 CDP 正常关闭浏览器；失败才强杀，避免弹出「还原页面」。"""
    cdp_port = port_num or port()
    node = _node_bin()
    script = os.path.join(BASE, "collector", "close-browser.mjs")
    if node and os.path.isfile(script):
        try:
            subprocess.run([node, script, str(cdp_port)], capture_output=True, timeout=12)
        except (OSError, subprocess.TimeoutExpired):
            pass
        for _ in range(20):
            if not _cdp_alive(cdp_port):
                return True
            time.sleep(0.2)
    pid = _collector_browser_pid(cdp_port)
    if pid:
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            return False
    for _ in range(20):
        if not _cdp_alive(cdp_port):
            return True
        time.sleep(0.2)
    return False


def _write_login_marker(pid):
    _LOGIN_WINDOW["pid"] = int(pid or 0)
    try:
        os.makedirs(os.path.dirname(LOGIN_MARKER), exist_ok=True)
        with open(LOGIN_MARKER, "w", encoding="utf-8") as handle:
            json.dump({"pid": int(pid or 0), "port": port()}, handle)
    except OSError:
        pass


def _read_login_marker():
    if _LOGIN_WINDOW["pid"]:
        return _LOGIN_WINDOW["pid"]
    try:
        with open(LOGIN_MARKER, encoding="utf-8") as handle:
            return int(json.load(handle).get("pid") or 0)
    except (OSError, ValueError, TypeError):
        return 0


def _clear_login_marker():
    _LOGIN_WINDOW["pid"] = 0
    try:
        os.remove(LOGIN_MARKER)
    except OSError:
        pass


def _profile_browser_pid():
    """普通 Edge 启动器可能先退出，真正持有窗口的是带本 profile 的浏览器进程。"""
    if psutil is not None:
        want = "--user-data-dir=" + profile_dir()
        try:
            for process in psutil.process_iter(["pid", "name"]):
                try:
                    if (process.info.get("name") or "").lower() != "msedge.exe":
                        continue
                    command = " ".join(process.cmdline())
                    if want in command and "--type=" not in command:
                        return int(process.info["pid"])
                except (psutil.NoSuchProcess, psutil.AccessDenied, KeyError, ValueError):
                    continue
        except Exception:
            pass
    script = (
        "$p = Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | "
        "Where-Object { $_.CommandLine.Contains('--user-data-dir=%s') -and "
        "$_.CommandLine -notlike '*--type=*' } | Select-Object -First 1 -ExpandProperty ProcessId; $p"
        % profile_dir().replace("'", "''"))
    try:
        done = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                              capture_output=True, text=True, timeout=8,
                              encoding="utf-8", errors="replace",
                              creationflags=NO_WINDOW)
        text = (done.stdout or "").strip()
        return int(text) if text.isdigit() else 0
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return 0


def _visible_profile_browser_pid():
    """只找用户点「打开已绑定主页」后的可见窗口，不碰隐藏采集窗口。"""
    pid = _profile_browser_pid()
    if pid and "--window-position=90,90" in _browser_command(pid):
        return pid
    return 0


def _pid_alive(pid):
    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
    if handle:
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    return False


def login_window_open():
    pid = _read_login_marker()
    if not pid:
        # 没有 marker 就不是本工作台打开的登录窗口。此前这里会无条件扫描
        # Edge 进程，在机器上开着很多页面时一次要几秒，拖慢每次同步/状态请求。
        return False
    return bool(_pid_alive(pid) or _visible_profile_browser_pid())


def close_login_window():
    """关闭用户点「打开已绑定主页」弹出的可见窗口。

    Edge 启动器有时会先退出，marker 里的 PID 可能已经失效；这时按
    profile + 可见窗口参数找回真正持有窗口的进程，避免“同步成功但窗口不关”。
    """
    pid = _read_login_marker()
    if not pid or not _pid_alive(pid):
        pid = _visible_profile_browser_pid()
    if not pid:
        _clear_login_marker()
        return False
    command = _browser_command(pid)
    if "--user-data-dir=" + profile_dir() not in command or "--window-position=90,90" not in command:
        fallback = _visible_profile_browser_pid()
        if not fallback:
            _clear_login_marker()
            return False
        pid = fallback
    if _collector_browser_pid() == pid and close_browser() and not _pid_alive(pid):
        _clear_login_marker()
        return True
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        "(Get-Process -Id %d).CloseMainWindow()" % pid],
                       capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass
    for _ in range(5):
        if not _pid_alive(pid):
            _clear_login_marker()
            return True
        time.sleep(0.2)
    try:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                       capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        _log.warning("抖音登录窗口关闭失败，系统结束进程命令未完成")
        return False
    for _ in range(5):
        if not _pid_alive(pid):
            _clear_login_marker()
            return True
        time.sleep(0.2)
    _log.warning("抖音登录窗口关闭失败，系统结束进程后窗口仍存在")
    return False


def _launch_login_browser(target=None):
    b = find_browser()
    if not b:
        return {"ok": False, "error": "BROWSER_NOT_FOUND"}
    if login_window_open():
        close_login_window()
    # 隐藏的账号同步浏览器会占住同一个 profile；先关掉它，登录窗口才能真正弹出来。
    pid = _collector_browser_pid()
    if pid and "--window-position=-32000" in _browser_command(pid):
        close_browser()
        time.sleep(1.0)
    # 关掉之后 profile 可能还被旧进程占着，等它释放；还占着就清掉，否则新窗口会秒退。
    for _ in range(30):
        if not _profile_browser_pid():
            break
        time.sleep(0.2)
    stale = _profile_browser_pid()
    if stale:
        try:
            subprocess.run(["taskkill", "/PID", str(stale), "/T", "/F"],
                           capture_output=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            pass
        time.sleep(0.8)
    os.makedirs(profile_dir(), exist_ok=True)
    # 清掉上次崩溃留下的会话恢复文件，避免一开窗先弹「还原页面」。
    default_dir = os.path.join(profile_dir(), "Default")
    for name in ("Last Session", "Last Tabs"):
        try:
            os.remove(os.path.join(default_dir, name))
        except OSError:
            pass
    shutil.rmtree(os.path.join(default_dir, "Sessions"), ignore_errors=True)
    # 登录窗口接 CDP，但去掉自动化参数，保证抖音页面和普通浏览器一致、可以正常点击。
    args = [b, "--remote-debugging-port=%d" % port(),
            "--user-data-dir=%s" % profile_dir(),
            "--no-first-run", "--no-default-browser-check",
            "--disable-session-crashed-bubble", "--hide-crash-restore-bubble",
            "--window-position=90,90", "--window-size=1280,900",
            target or "--no-startup-window"]
    try:
        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        real_pid = 0
        for _ in range(25):
            real_pid = _collector_browser_pid() or _visible_profile_browser_pid()
            if real_pid:
                break
            time.sleep(0.2)
        target_pid = real_pid or proc.pid
        helper = os.path.join(BASE, "tools", "show_window.py")
        if os.path.isfile(helper):
            try:
                subprocess.run([sys.executable, helper, str(target_pid)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=NO_WINDOW, timeout=12)
            except (OSError, subprocess.TimeoutExpired):
                pass
        _write_login_marker(target_pid)
        return {"ok": True, "message": "浏览器已打开，请登录/完成验证后回到工作台重试",
                "profile": profile_dir(), "port": port(), "url": target}
    except OSError as e:
        return {"ok": False, "error": "LAUNCH_FAILED: %s" % e}


def launch_login(url=""):
    """打开可重复使用的登录浏览器。"""
    target = (url or "").strip()
    if not target.startswith("https://www.douyin.com/"):
        target = "https://www.douyin.com/"
    return _launch_login_browser(target)


_LOGIN_TABS = {}
_LOGIN_TABS_LOCK = threading.Lock()
_LOGIN_TAB_LIFETIME = 600
_DOUYIN_LOGIN_PAGE = "https://www.douyin.com/user/self"


def _login_browser_request(target_port, path, *, method="GET", read_json=False):
    import urllib.request

    request = urllib.request.Request(
        "http://127.0.0.1:%d/json/%s" % (target_port, path), method=method)
    with urllib.request.urlopen(request, timeout=2) as response:
        return json.load(response) if read_json else None


def open_binding_tab():
    """记录这次绑定打开的标签页，成功后按标识关闭。"""
    from urllib.parse import quote

    now = time.monotonic()
    token = secrets.token_urlsafe(24)
    target_port = port()
    with _LOGIN_TABS_LOCK:
        for key, entry in list(_LOGIN_TABS.items()):
            if entry["expires"] <= now:
                _LOGIN_TABS.pop(key)
        if not _cdp_alive():
            launched = _launch_login_browser()
            if not launched.get("ok"):
                return launched
            for _ in range(24):
                if _cdp_alive():
                    break
                time.sleep(0.25)
            else:
                return {"ok": False, "error": "BROWSER_NOT_READY", "hint": "登录浏览器尚未就绪，请重试。"}
        try:
            new_tab = _login_browser_request(target_port, "new?" + quote(_DOUYIN_LOGIN_PAGE, safe="") + "&new_window",
                                             method="PUT", read_json=True)
            tab_id = new_tab["id"]
            _LOGIN_TABS[token] = {"id": tab_id, "port": target_port, "db_path": db.DB_PATH,
                                  "expires": now + _LOGIN_TAB_LIFETIME}
        except (OSError, ValueError, KeyError, TypeError):
            return {"ok": False, "error": "LOGIN_TAB_FAILED", "hint": "无法打开抖音登录页，请重试。"}
        try:
            _login_browser_request(target_port, "activate/" + quote(tab_id, safe=""))
        except OSError:
            pass
    return {"ok": True, "login_token": token}


def close_binding_tab(token):
    """只关闭仍停留在抖音的绑定标签页。"""
    from urllib.parse import quote, urlsplit

    if not isinstance(token, str):
        return False
    with _LOGIN_TABS_LOCK:
        entry = _LOGIN_TABS.get(token)
        if not entry or entry["db_path"] != db.DB_PATH or entry["expires"] <= time.monotonic():
            return False
        del _LOGIN_TABS[token]
    try:
        tabs = _login_browser_request(entry["port"], "list", read_json=True)
        tab = next((tab for tab in tabs if tab.get("id") == entry["id"]), None)
        if tab is None:
            return True
        host = urlsplit(tab.get("url") or "").hostname or ""
        if host == "douyin.com" or host.endswith(".douyin.com"):
            _login_browser_request(entry["port"], "close/" + quote(entry["id"], safe=""))
            return True
    except (OSError, ValueError, TypeError):
        pass
    return False


def hot_details(urls):
    """逐个打开视频页拿作者粉丝/BGM/互动数；返回 {url: detail}。"""
    urls = [u for u in (urls or []) if str(u).startswith("https://www.douyin.com/")][:12]
    if not urls:
        return {}
    if _cdp_alive():
        # 不在用户正在使用的可见浏览器里新增采集标签。
        import urllib.request
        try:
            with urllib.request.urlopen('http://127.0.0.1:%d/json/version' % port(), timeout=2) as response:
                version = json.load(response)
            if 'Headless' not in version.get('User-Agent', ''):
                return {}
        except (OSError, ValueError):
            return {}
    script = os.path.join(os.path.dirname(CDP_SCRIPT), "hot_details.mjs")
    if not os.path.isfile(script):
        return {}
    try:
        p = subprocess.run([_node_bin() or "node", script, str(port()), json.dumps(urls),
                            find_browser() or '', profile_dir()],
                           capture_output=True, timeout=150, cwd=BASE)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    text = p.stdout.decode("utf-8", "replace")
    marker = "__DETAILS__"
    if marker not in text:
        return {}
    try:
        rows = json.loads(text.split(marker)[-1].strip().splitlines()[0])
    except (ValueError, IndexError):
        return {}
    if isinstance(rows, dict):
        return {}
    return {r["url"]: r for r in rows if r.get("ok")}


def switch_login(*, show_login=True):
    """清除工作台浏览器的抖音登录态。换号时才显示登录页。"""
    script = os.path.join(os.path.dirname(CDP_SCRIPT), "switch_login.mjs")
    if not os.path.isfile(script):
        return {"ok": False, "error": "NO_SCRIPT"}
    target_port = port()
    helper = None
    try:
        if not _cdp_alive():
            if show_login:
                launched = launch_login()
                if not launched.get("ok"):
                    return launched
            else:
                executable = find_browser()
                target_port = _free_port()
                if not executable or not target_port:
                    return {"ok": False, "error": "BROWSER_NOT_READY", "hint": "无法清除工作台浏览器的登录状态。"}
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                helper = subprocess.Popen(
                    [executable, "--headless=new", "--disable-gpu", "--no-first-run",
                     "--no-default-browser-check", "--remote-debugging-port=%d" % target_port,
                     "--user-data-dir=%s" % profile_dir(), "about:blank"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
        args = [_node_bin() or "node", script, str(target_port)]
        if not show_login:
            args.append("--silent")
        if helper is not None:
            args.append("--close-browser")
        p = subprocess.run(args,
                           capture_output=True, timeout=60, cwd=BASE)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"ok": False, "error": "SWITCH_FAILED: %s" % str(e)[:160]}
    finally:
        if helper is not None:
            try:
                helper.wait(timeout=4)
            except subprocess.TimeoutExpired:
                helper.terminate()
    text = p.stdout.decode("utf-8", "replace")
    marker = "__SWITCH__"
    if marker not in text:
        return {"ok": False, "error": "NO_RESULT",
                "detail": (p.stderr.decode("utf-8", "replace") or text)[-300:]}
    try:
        out = json.loads(text.split(marker)[-1].strip().splitlines()[0])
    except (ValueError, IndexError):
        return {"ok": False, "error": "BAD_RESULT"}
    if out.get("ok") and show_login:
        out["message"] = "已退出当前抖音登录。请在浏览器窗口扫码登录新账号，登录后会自动接入。"
    return out


_LAST_COLLECT = {"at": 0.0}
FAST_COLLECT_SECONDS = 30
# 每个地址各自的「上次采集时间」：换了出口 IP 就不该再共用同一条间隔线
_LAST_ADDR = {}

_COLLECT_LOCK = threading.Lock()
_ACTIVE_COLLECTS = {"n": 0}
_ADDR_LOCKS = {}
_LOCK_GUARD = threading.Lock()


def _address_lock(address_id):
    with _LOCK_GUARD:
        lock = _ADDR_LOCKS.get(int(address_id))
        if lock is None:
            lock = threading.Lock()
            _ADDR_LOCKS[int(address_id)] = lock
        return lock


def busy():
    """当前有没有采集在跑（直连或地址池都算），后台队列用它判断要不要等。"""
    if _COLLECT_LOCK.locked():
        return True
    with _LOCK_GUARD:
        locks = list(_ADDR_LOCKS.values())
    return any(lock.locked() for lock in locks)


def collect(*args, **kwargs):
    address = kwargs.get("address") or None
    # 直连仍然全局限一个；地址池按地址各锁一个，才可能并发跑不同出口。
    lock = _address_lock(address["id"]) if address else _COLLECT_LOCK
    if not lock.acquire(blocking=False):
        who = ("地址 #%s 正在被另一个采集占用" % address["id"]) if address else "另一个采集任务正在运行"
        return {"ok": False, "error": "COLLECT_BUSY", "hint": who + "，请稍后重试。"}
    _ACTIVE_COLLECTS["n"] += 1
    try:
        return _collect_impl(*args, **kwargs)
    finally:
        _ACTIVE_COLLECTS["n"] -= 1
        lock.release()


def search_cooldown_remaining():
    try:
        remaining = float(db.get_setting("cdp_search_blocked_until", "0") or 0) - time.time()
        return int(remaining) + 1 if remaining > 0 else 0
    except (ValueError, OverflowError):
        return 0


def pool_verdict(result):
    """一次采集结果对「这个出口地址」意味着什么。

    risk  = 被验证码 / 403 / 429 拦下，这个 IP 该歇一会儿
    login = 复制过来的登录态不认了（不是 IP 的问题，但这次也白跑）
    ok    = 真拿到了数据
    fail  = 连接不上、超时、或有响应但没数据（代理质量问题居多）
    """
    result = result or {}
    if result.get("captcha_required") or result.get("risk_response"):
        return "risk"
    error = str(result.get("error") or "")
    if error in ("RISK_RESPONSE", "CAPTCHA_REQUIRED"):
        return "risk"
    if error == "COLLECT_BUSY":
        # 地址被别的分片抢到了：不是这个地址坏了，换一个重试就行
        return "busy"
    if result.get("login_required") or error == "LOGIN_REQUIRED":
        return "login"
    if error in ("COLLECTOR_TIMEOUT", "COLLECTOR_NO_RESULT", "COLLECTOR_BAD_RESULT",
                 "DEVTOOLS_NOT_READY", "BROWSER_NOT_FOUND", "NODE_NOT_FOUND"):
        return "fail"
    if error.startswith("COLLECTOR_SPAWN_FAILED"):
        return "fail"
    if not result.get("ok"):
        return "fail"
    produced = (result.get("rows") or 0) + (result.get("comments") or 0)
    produced += len(result.get("hot") or [])
    produced += 1 if (result.get("user") or result.get("self_user")) else 0
    return "ok" if produced else "fail"


def report_address(address, result):
    """把结果回写到地址池：成功加分，被拦冷却，连续失败下线。"""
    if not address:
        return
    verdict = pool_verdict(result)
    latency = int((result or {}).get("elapsed_ms") or 0)
    if verdict == "busy":
        # 撞到「这个地址已经被别的分片占着」，既不算它也成功，也不算它失败
        result["pool"] = {"address_id": address["id"], "label": address.get("label") or "",
                          "server": address.get("server") or "", "verdict": verdict}
        return
    if verdict == "ok":
        addresspool.report(address["id"], ok=True, latency_ms=latency)
    elif verdict == "risk":
        addresspool.report(address["id"], risk=True, latency_ms=latency,
                           error=str((result or {}).get("note") or "风控拦截")[:160])
    elif verdict == "login":
        addresspool.report(address["id"], latency_ms=latency,
                           error="复制过去的登录态失效（LOGIN_REQUIRED）")
    else:
        addresspool.report(address["id"], latency_ms=latency,
                           error=str((result or {}).get("error") or "采集未拿到数据")[:160])
    result["pool"] = {"address_id": address["id"], "label": address.get("label") or "",
                      "server": address.get("server") or "", "verdict": verdict}


def collect_pooled(mode="keyword_search", attempts=3, exclude=(), **kwargs):
    """从地址池挑地址采集，一个被拦就换下一个；全都不行才如实返回失败。

    返回值沿用 browser.collect 的字段，另加 pool_attempts / pool_summary，
    这样任务结果页既能看数据，也能看「换了几个出口、各自什么结果」。
    """
    tried = [int(i) for i in (exclude or []) if str(i).strip()]
    attempts = max(1, min(int(attempts or 3), 8))
    notes, last = [], {}
    for index in range(attempts):
        address = addresspool.pick(exclude=tried)
        if not address:
            break
        tried.append(address["id"])
        try:
            result = collect(address=address, mode=mode, **kwargs)
        finally:
            addresspool.release(address["id"])
        last = result
        verdict = ((result.get("pool") or {}).get("verdict")) or pool_verdict(result)
        notes.append({"address": address.get("label") or address.get("server") or "",
                      "address_id": address["id"], "verdict": verdict,
                      "rows": result.get("rows", 0), "error": str(result.get("error") or "")[:120]})
        if verdict in ("ok", "login"):
            break
        if verdict == "busy":
            continue          # 地址被抢走：立刻换下一个，不用等
        if index < attempts - 1:
            time.sleep(random.uniform(1.5, 4.0))   # 换地址前停一下，别让节奏看着像机器
    if not last:
        counts = addresspool.stats()["counts"]
        return {"ok": False,
                "error": "NO_ADDRESS" if not counts["total"] else "POOL_EXHAUSTED",
                "hint": ("地址池里还没有地址：连接设置 → 高级 → 地址池，粘贴 ip:port 后勾选启用。"
                         if not counts["total"] else
                         "地址池没有可用地址了（冷却 %d 个、下线 %d 个）。等冷却结束，"
                         "或在地址池里点「重置冷却」再试。" % (counts["cooling"], counts["dead"])),
                "pool_attempts": notes}
    out = dict(last)
    out["pool_attempts"] = notes
    out["pool_summary"] = "；".join("%s → %s" % (item["address"], item["verdict"]) for item in notes)
    return out


def _collect_impl(mode="account_posts", url="", keyword="", limit=30, timeout=None,
            headless=None, do_ingest=True, account_name="", platform="douyin", extra=None, batch_name="",
            address=None, use_pool=False, fast=False, offscreen=False, keep_open=False,
            reuse_page=False):
    if use_pool and not address:
        address = addresspool.pick()
        if not address:
            counts = addresspool.stats()["counts"]
            return {"ok": False,
                    "error": "NO_ADDRESS" if not counts["total"] else "POOL_EXHAUSTED",
                    "hint": ("地址池里还没有地址：连接设置 → 高级 → 地址池，粘贴 ip:port 后勾选启用。"
                             if not counts["total"] else
                             "地址池没有可用地址了（冷却 %d 个、下线 %d 个）。" % (
                                 counts["cooling"], counts["dead"]))}
    using_pool = bool(address)
    remaining = search_cooldown_remaining() if mode == "keyword_search" else 0
    if remaining:
        return {"ok": False, "error": "SEARCH_COOLDOWN",
                "hint": "近期搜索遇到验证或请求受限，暂停搜索 %d 秒；请先在浏览器中完成验证。" % remaining}
    # 连续采集是触发滑块验证码的头号原因：两次之间留出间隔
    if mode != "selftest":
        if using_pool:
            try:
                gap = max(2.0, float(db.get_setting("pool_gap_sec", "6") or 6))
            except ValueError:
                gap = 6.0
            gap += random.uniform(0, 2.5)
            last = _LAST_ADDR.get(address["id"], 0.0)
            wait = gap - (time.time() - last) if last else 0
            if wait > 0:
                if wait > 12:
                    return {"ok": False, "error": "TOO_FREQUENT",
                            "hint": "这个地址刚采集过，还有 %.0f 秒才到间隔。" % wait,
                            "wait_seconds": int(wait + 1)}
                time.sleep(wait)
            _LAST_ADDR[address["id"]] = time.time()
        else:
            gap = time.time() - _LAST_COLLECT["at"]
            try:
                min_gap = int(db.get_setting("cdp_min_gap", "20") or 20)
            except ValueError:
                min_gap = 20
            if _LAST_COLLECT["at"] and gap < min_gap:
                return {"ok": False, "error": "TOO_FREQUENT",
                        "hint": "距上次采集只有 %.0f 秒。抖音对高频请求会直接弹滑块验证，"
                                "请等 %.0f 秒再试。" % (gap, min_gap - gap),
                        "wait_seconds": int(min_gap - gap + 1)}
            _LAST_COLLECT["at"] = time.time()
    cfg = {
        "mode": mode, "url": url, "keyword": keyword,
        "limit": int(limit or 30),
        "timeout": int(timeout or db.get_setting("cdp_timeout", "90") or 90),
        "browserPath": find_browser(),
        "port": port(), "profile": profile_dir(),
        "headless": True if mode == "keyword_search" else ((db.get_setting("cdp_headless", "1") == "1") if headless is None else bool(headless)),
        "offscreen": bool(offscreen),
        "keepOpen": bool(keep_open),
        "reusePage": bool(reuse_page),
        "pythonPath": sys.executable,
        "hideScript": os.path.join(BASE, "tools", "hide_window.py"),
        "ingestUrl": "http://127.0.0.1:%s/api/collector/ingest" % os.environ.get("LCT_PORT", "18889"),
        "accountName": account_name, "platform": platform,
        "doIngest": False,
        "extra": extra or {},
        "assumeLogin": bool((extra or {}).get("assume_login")),
        "loginEpoch": db.get_setting("douyin_login_epoch", ""),
    }
    if using_pool:
        profile = address_profile(address)
        if not profile.get("primed"):
            reasons = {
                "NO_MASTER_SESSION": "登录浏览器里还没有抖音登录态，地址池浏览器没法带着 Cookie 去采集。"
                                     "先在「打开登录浏览器」里扫码登录一次，再回来重试。",
                "COOKIE_COPY_FAILED": "登录浏览器的 Cookie 库被占用，复制不出来。"
                                      "把「打开登录浏览器」那个窗口开着（地址池会直接向它要 Cookie），再重试。",
            }
            return {"ok": False, "error": "POOL_PROFILE_UNPRIMED",
                    "detail": profile.get("reason") or "",
                    "export_error": profile.get("export_error") or "",
                    "hint": reasons.get(profile.get("reason") or "",
                                        "地址池浏览器要用登录态：先在「打开登录浏览器」里扫码登录一次再采集。")}
        cfg.update({
            "proxy": addresspool.browser_config(address),
            "profile": profile["path"],
            "port": _free_port() or port(),
            "reuseExisting": False,
            # 地址池采集一律无头：不能几十个窗口弹到用户脸上
            "headless": True,
            "cookiesFile": profile.get("cookies_file") or "",
            # 按流量计费的住宅/移动代理：默认挡掉图片和视频，作品数据在 JSON 里不受影响
            "blockMedia": db.get_setting("pool_block_media", "1") == "1",
        })
    else:
        # 所有非地址池的采集都跑在后台 profile（无头、独立目录）：
        # 以前会复用 9222 那个可见的登录浏览器，采集时直接在用户面前弹标签页。
        # 登录态靠 CDP 从那个浏览器导 Cookie 再灌进来，不需要它在前台出现。
        profile = background_profile()
        cfg.update({
            "profile": profile["path"],
            "port": _free_port() or port(),
            "reuseExisting": False,
            "headless": True,
            "cookiesFile": profile.get("cookies_file") or "",
        })
    if not cfg["browserPath"] and not _cdp_alive():
        return {"ok": False, "error": "BROWSER_NOT_FOUND", "hint": "在连接设置里填写 Edge/Chrome 的 msedge.exe 绝对路径"}
    if not _node_ok():
        return {"ok": False, "error": "NODE_NOT_FOUND", "hint": "需要 Node.js >= 22（全局 WebSocket）"}
    os.makedirs(cfg["profile"] or profile_dir(), exist_ok=True)
    try:
        # 留出启动和正常关闭浏览器的时间。
        if fast:
            cfg["timeout"] = min(cfg["timeout"], FAST_COLLECT_SECONDS - 5)
        p = trace.process("抖音浏览器", mode,
            [_node_bin() or "node", CDP_SCRIPT, json.dumps(cfg, ensure_ascii=False)],
            capture_output=True, timeout=FAST_COLLECT_SECONDS if fast else cfg["timeout"] + 45,
            cwd=BASE,
        )
    except subprocess.TimeoutExpired:
        result = {"ok": False, "error": "COLLECTOR_TIMEOUT"}
        if using_pool:
            report_address(address, result)
        return result
    except OSError as e:
        result = {"ok": False, "error": "COLLECTOR_SPAWN_FAILED: %s" % e}
        if using_pool:
            report_address(address, result)
        return result
    text = p.stdout.decode("utf-8", "replace")
    marker = "__RESULT__"
    if marker not in text:
        result = {"ok": False, "error": "COLLECTOR_NO_RESULT",
                  "stdout": text[-600:], "stderr": p.stderr.decode("utf-8", "replace")[-800:]}
        if using_pool:
            report_address(address, result)
        return result
    try:
        result = json.loads(text.split(marker)[-1].strip().splitlines()[0])
    except (ValueError, IndexError) as e:
        result = {"ok": False, "error": "COLLECTOR_BAD_RESULT: %s" % e, "stdout": text[-600:]}
        if using_pool:
            report_address(address, result)
        return result
    result["stderr_tail"] = p.stderr.decode("utf-8", "replace")[-500:]
    if mode == "keyword_search" and (result.get("captcha_required") or result.get("risk_response")):
        # 地址池模式下风控是某个出口 IP 的事：只冷却那个地址（下面 report_address 会做），
        # 不能封掉全局搜索，否则换 IP 也就没意义了。
        if not using_pool:
            db.set_settings({"cdp_search_blocked_until": str(int(time.time() + 600))})
    if using_pool:
        report_address(address, result)
    if do_ingest and result.get("ok"):
        from .collectors import ingest_capture

        # 在采集任务所在的线程入库，保留提交任务时的账号上下文。
        try:
            result["ingest"] = ingest_capture(
                [] if mode == "video_comments" else result.get("raw_rows") or [],
                result.pop("raw_comments", None) or [], source_url=url,
                post_url=url if mode == "video_comments" else "", keyword=keyword,
                platform=platform, account_name=account_name,
                kind="account_posts" if mode == "account_posts" else "normal", batch_name=batch_name)
        except (ValueError, OSError, sqlite3.Error) as exc:
            result.update(ok=False, error="INGEST_FAILED", ingest_error=str(exc))
    return result


SELFTEST_PAGE = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>采集链路自检</title><style>body{font:14px system-ui;padding:32px;background:#f7f7f5;color:#1b1b19}
code{background:#fff;padding:2px 6px;border:1px solid #e9e9e5;border-radius:4px}</style></head>
<body><h2>采集链路自检</h2>
<p>本页会请求 <code>/api/collector/selftest-data</code>，CDP 采集器应拦截该响应、解析 aweme_list 并写入本地内容库。</p>
<pre id="log">loading…</pre>
<script>
fetch('/api/collector/selftest-data?ts=' + Date.now())
  .then(r => r.json())
  .then(d => { document.getElementById('log').textContent =
    'status_code=' + d.status_code + ' / aweme_list=' + (d.aweme_list || []).length + ' 条响应已返回'; })
  .catch(e => { document.getElementById('log').textContent = 'fetch failed: ' + e; });
</script></body></html>"""


def selftest_data():
    now = int(time.time())
    samples = [
        ("自检样本 · 对标账号拆解工作流", 182300, 4200, 9800, 2100, 980400),
        ("自检样本 · 一键找选题实操", 96500, 1800, 5400, 960, 512000),
        ("自检样本 · 分镜分析全流程", 241800, 6100, 14300, 3200, 1260000),
        ("自检样本 · 账号复盘方法", 74800, 930, 3100, 540, 386000),
        ("自检样本 · 爆款文案改写", 133600, 2700, 7600, 1450, 704000),
    ]
    return {
        "status_code": 0, "has_more": 0,
        "aweme_list": [{
            "aweme_id": "selftest_%d" % (1000 + i),
            "desc": title,
            "create_time": now - i * 86400 * 3,
            "author": {"nickname": "链路自检账号", "follower_count": 128000},
            "statistics": {"digg_count": likes, "comment_count": comments,
                           "collect_count": collects, "share_count": shares,
                           "play_count": plays},
            "video": {
                "duration": 45000 + i * 3000,
                "cover": {"url_list": ["https://p3.douyinpic.com/selftest/cover_%d.webp" % i]},
            },
        } for i, (title, likes, comments, collects, shares, plays) in enumerate(samples)],
    }
