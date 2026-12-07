"""工作台 - local HTTP server. Python standard library only.

Run:  python server.py        -> http://127.0.0.1:18889/
"""
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# 必须在 _no_console_subprocess 之前导入 psycopg：它的 binary wrapper 在
# 子进程补丁之后加载会失败。没装 psycopg 的纯 SQLite 环境忽略即可。
try:  # noqa: SIM105
    import psycopg  # noqa: F401
except Exception:  # noqa: BLE001 - 本地 SQLite 运行不依赖 psycopg
    psycopg = None

from core import accounts, addresspool, analyzers, backup, batchinsight, batches, browser, collectors, connection_settings, dashboard, db, executor, health, host_auth, hotboard, hotsearch, instance_lock, leader, llm, media, object_storage, post_analysis, profiles, scriptreport, storyboard, tasks, tikhub_search, topiclab, usage, workspace_home, xlsx  # noqa: E402

BASE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(BASE, "web")


def _no_console_subprocess():
    """控制台辅助进程不闪黑框，但浏览器等 GUI 进程必须保留可见窗口。"""
    if os.name != "nt" or getattr(subprocess, "_lct_no_console", False):
        return
    create_no_window = 0x08000000
    gui_names = ("msedge.exe", "chrome.exe", "explorer.exe", "msedgewebview2.exe")
    originals = {name: getattr(subprocess, name) for name in ("Popen", "run", "call")}

    def is_gui(args):
        if isinstance(args, (list, tuple)) and args:
            first = str(args[0])
        elif isinstance(args, str):
            first = args.split()[0] if args.split() else ""
        else:
            first = ""
        name = os.path.basename(first).lower()
        return name in gui_names or name.startswith("msedge")

    def with_flag(func):
        def wrapper(*args, **kwargs):
            command = kwargs.get("args", args[0] if args else "")
            if not is_gui(command):
                kwargs["creationflags"] = kwargs.get("creationflags", 0) | create_no_window
            return func(*args, **kwargs)
        return wrapper

    subprocess.Popen = with_flag(originals["Popen"])
    subprocess.run = with_flag(originals["run"])
    subprocess.call = with_flag(originals["call"])
    subprocess._lct_no_console = True


_no_console_subprocess()

PORT = int(os.environ.get("LCT_PORT", "18889"))
HOST = "127.0.0.1"
BIND_HOST = os.environ.get("LCT_BIND_HOST") or HOST


def _origin_parts(value):
    try:
        parsed = urllib.parse.urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None:
            return None
        default_port = 443 if parsed.scheme == "https" else 80
        return parsed.scheme, parsed.hostname, parsed.port if parsed.port is not None else default_port
    except ValueError:
        return None


TRUSTED_ORIGINS = {
    origin for value in os.environ.get("LCT_TRUSTED_ORIGINS", "").split(",")
    if (origin := _origin_parts(value.strip())) is not None
}
ADMIN_STATUS_PATH = "/api/workspace/v1/admin/status"
ADMIN_CONNECTIONS_PATH = "/api/workspace/v1/admin/connections"
ADMIN_MODEL_TEST_PATH = ADMIN_CONNECTIONS_PATH + "/test-model"
ADMIN_TASKS_PATH = "/api/workspace/v1/admin/tasks"
ADMIN_TASK_ACTIONS = {
    ADMIN_TASKS_PATH + "/canvas-export",
    ADMIN_TASKS_PATH + "/bulk-delete",
}
TASK_LOG_PATH = re.compile(r"/api/task-runs/([0-9]{1,18})/logs")
ADMIN_TASK_LOG_PATH = re.compile(ADMIN_TASKS_PATH + r"/([0-9]{1,18})/logs")
ADMIN_TASK_TRACE_PATH = re.compile(ADMIN_TASKS_PATH + r"/([0-9]{1,18})/trace")
ADMIN_TASK_UPSTREAM_PATH = re.compile(ADMIN_TASKS_PATH + r"/([0-9]{1,18})/upstream/([a-f0-9]{16})")
MASKED_SETTING_KEYS = frozenset(connection_settings.SECRETS) | {"douyin_cookie", "integration_token"}
# 封面代理只允许抖音图片域名，避免被用成本机/内网 SSRF 探针。
COVER_HOSTS = ("douyinpic.com", "douyinstatic.com", "byteimg.com", "douyin.com",
               "snssdk.com", "zjcdn.com")


def _cover_host_ok(url):
    host = (urllib.parse.urlsplit(url or "").hostname or "").lower()
    return any(host == domain or host.endswith("." + domain) for domain in COVER_HOSTS)

LOGIN_WINDOW_SECONDS = 300
LOGIN_LIMIT = 10
_login_attempts = {}


def _login_rate_ok(ip):
    now = time.time()
    attempts = [stamp for stamp in _login_attempts.get(ip, []) if now - stamp < LOGIN_WINDOW_SECONDS]
    _login_attempts[ip] = attempts
    return len(attempts) < LOGIN_LIMIT


def _login_record(ip):
    _login_attempts.setdefault(ip, []).append(time.time())


def _session_cookie(token="", clear=False):
    parts = ["%s=%s" % (host_auth.COOKIE_NAME, token or ""), "Path=/", "HttpOnly", "SameSite=Lax"]
    parts.append("Max-Age=0" if clear else "Max-Age=%d" % (host_auth.SESSION_DAYS * 24 * 60 * 60))
    if os.environ.get("LCT_COOKIE_SECURE") == "1":
        parts.append("Secure")
    return "; ".join(parts)


_ci_lock = threading.Lock()
_ci_state = {"running": False, "error": ""}


def _ci_available():
    return (os.path.isfile(os.path.join(BASE, "tools", "ci.py"))
            and os.path.isfile(os.path.join(BASE, "tools", "run_tests.py"))
            and os.path.isdir(os.path.join(BASE, "tests")))


def _ci_last(since=0):
    try:
        with open(os.path.join(db.DATA_DIR, "ci", "last.json"), encoding="utf-8") as handle:
            if os.fstat(handle.fileno()).st_mtime < since:
                return None
            result = json.load(handle)
            return result if isinstance(result, dict) and isinstance(result.get("ok"), bool) else None
    except (OSError, ValueError):
        return None


def _ci_start():
    with _ci_lock:
        if _ci_state["running"]:
            return False
        _ci_state.update(running=True, error="")
        started = time.time()

    def run():
        error = ""
        try:
            subprocess.run([sys.executable, os.path.join(BASE, "tools", "ci.py"), "--quiet"],
                           cwd=BASE, timeout=900, capture_output=True)
            if _ci_last(started) is None:
                error = "本次自检未生成结果，请在源码目录运行 tools/ci.py 查看错误。"
        except subprocess.TimeoutExpired:
            error = "本次自检运行超时。"
        except OSError:
            error = "无法启动自检，请检查 Python 和源码目录。"
        finally:
            with _ci_lock:
                _ci_state.update(running=False, error=error)

    threading.Thread(target=run, name="lct-ci", daemon=True).start()
    return True


def _restart_soon():
    """先让后台 helper 等端口释放，再退出当前进程。"""
    subprocess.Popen(
        [sys.executable, os.path.join(BASE, "tools", "restart.py"),
         "--port", str(PORT), "--root", BASE],
        cwd=BASE, close_fds=True,
        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    threading.Timer(0.8, lambda: os._exit(0)).start()


def masked_settings():
    settings = db.all_settings()
    for key in MASKED_SETTING_KEYS:
        settings[key] = "***configured***" if settings.get(key) else ""
    return settings


@dataclass(frozen=True)
class WorkspaceIdentity:
    workspace_id: int
    role: str = "user"


class WorkbenchHTTPServer(ThreadingHTTPServer):
    # 构造 HTTPServer 时就会调用 listen，排队容量必须在监听前设置。
    request_queue_size = 128


class Handler(BaseHTTPRequestHandler):
    server_version = "Workbench/1.0"
    # 由宿主在服务端注入已认证会话的工作区解析器。默认本地模式。
    workspace_resolver = None
    workspace_role = "user"
    # 仅由使用隔离数据的本地预览处理器设置。
    local_preview_workspace_id = None

    def _full_local_preview(self, owner):
        return (type(self).local_preview_workspace_id == owner
                and self.server.server_address[0] == HOST and self.client_address[0] == HOST)

    def dispatch_workspace(self, handler):
        path = urllib.parse.urlsplit(self.path).path.rstrip("/")
        legacy_connections = (path in {"/api/settings", "/api/executor/test", "/api/address-pool", "/api/collector/cdp"}
                              or path.startswith(("/api/settings/", "/api/address-pool/")))
        from core import integration as integration_api
        # 外部项目用 integration_token 调用时，不应被宿主登录会话挡住。
        integration_ok = (path.startswith("/api/integration/")
                          and integration_api.authorized(self.headers, self.client_address[0]))
        resolver = type(self).workspace_resolver
        if resolver is None:
            if legacy_connections:
                return self._err("WORKSPACE_ADMIN_REQUIRED", 403)
            return handler()
        try:
            identity = resolver(self)
        except Exception:
            return self._err("WORKSPACE_IDENTITY_UNAVAILABLE", 503)
        if identity is None:
            if integration_ok:
                return handler()
            loopback_ingest = (path == "/api/collector/ingest" and self.client_address[0] == HOST)
            if host_auth.enabled() and (loopback_ingest or host_auth.public_path(path or "/", self.command)):
                return handler()
            return self._err("WORKSPACE_AUTH_REQUIRED", 401)
        if isinstance(identity, tuple):
            identity = WorkspaceIdentity(*identity)
        if type(identity) is int:
            identity = WorkspaceIdentity(identity)
        host_session = host_auth.enabled() and bool(getattr(self, "host_user", None))
        if (not isinstance(identity, WorkspaceIdentity) or type(identity.workspace_id) is not int
                or identity.workspace_id < 0 or (identity.workspace_id == 0 and not host_session)
                or identity.role not in ("user", "admin")):
            return self._err("WORKSPACE_AUTH_REQUIRED", 401)
        owner = identity.workspace_id
        if owner and not db.one("SELECT id FROM accounts WHERE id=?", (owner,)):
            return self._err("WORKSPACE_NOT_FOUND", 404)

        path = urllib.parse.urlsplit(self.path).path
        admin_namespace = path.startswith("/api/workspace/v1/admin/")
        admin_route = (path in (ADMIN_STATUS_PATH, ADMIN_TASKS_PATH) or path in ADMIN_TASK_ACTIONS
                       or ADMIN_TASK_LOG_PATH.fullmatch(path) or ADMIN_TASK_TRACE_PATH.fullmatch(path)
                       or ADMIN_TASK_UPSTREAM_PATH.fullmatch(path))
        if host_auth.enabled():
            host_user = getattr(self, "host_user", None) or {}
            host_role = host_user.get("role") or "viewer"
            admin_only = (legacy_connections or admin_namespace or admin_route
                          or path.startswith(("/api/host/", "/api/system/backups",
                                              "/api/system/health", "/api/system/ci",
                                              "/api/system/alerts", "/api/system/restart",
                                              "/api/settings", "/api/address-pool", "/api/integration",
                                              "/api/workspace/v1/admin")))
            if integration_ok:
                admin_only = False
            sensitive_write = (self.command != "GET"
                               and path.startswith(("/api/accounts", "/api/sync", "/api/collector",
                                                    "/api/profiles", "/api/executor")))
            destructive = (self.command == "DELETE"
                           or any(word in path for word in ("/delete", "/purge", "/cleanup")))
            if (admin_only or sensitive_write or destructive) and host_role != "admin":
                return self._err("HOST_ADMIN_REQUIRED", 403)
            if host_role == "viewer" and self.command != "GET" and path != "/api/auth/logout":
                return self._err("READ_ONLY_ROLE", 403)
            self.workspace_role = identity.role
            with db.task_workspace(owner):
                return handler()

        if legacy_connections:
            return self._err("USE_ADMIN_CONNECTIONS" if identity.role == "admin" else "WORKSPACE_ADMIN_REQUIRED", 403)
        if admin_namespace and identity.role != "admin":
            return self._err("WORKSPACE_ADMIN_REQUIRED", 403)
        readonly = {"/api/workspace/v1/identity", "/api/workspace/v1/home",
                    "/api/workspace/v1/interests", "/api/workspace/v1/creator",
                    "/api/workspace/v1/host-contract", ADMIN_STATUS_PATH,
                    "/", "/index.html", "/web/style.css", "/web/home.css", "/web/app.js",
                    "/web/home.js", "/web/script-workbench.js", "/web/position-chat.js",
                    "/web/system-settings.js",
                    "/api/account-context", "/api/topics", "/api/scripts", "/api/scripts/context", "/api/reviews"}
        ranking_export = re.fullmatch(r"/api/workspace/v1/ranking-insights/\d+/export", path)
        script_export = re.fullmatch(r"/api/workspace/v1/scripts/\d+/video-import", path)
        allowed = (self.command in {"GET", "POST"} if path == ADMIN_CONNECTIONS_PATH else
                   self.command == "POST" if path in ADMIN_TASK_ACTIONS or path == ADMIN_MODEL_TEST_PATH else
                   self.command == "GET" and (path in readonly or ranking_export or script_export
                                               or admin_route or TASK_LOG_PATH.fullmatch(path)
                                               or integration_ok))
        if not allowed and (admin_namespace or not self._full_local_preview(owner)):
            return self._err("WORKSPACE_ROUTE_NOT_ENABLED", 403)
        self.workspace_role = identity.role
        with db.task_workspace(owner):
            return handler()

    def finish(self):
        try:
            super().finish()
        finally:
            db.close_connection()

    def log_message(self, fmt, *args):
        try:
            sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))
        except Exception:
            pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", cache=False, headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        # 长请求（账号同步 30–90s）期间用户刷新/切页会让 socket 断掉。
        # 原来只有 wfile.write 包了 try，send_response/end_headers 一断就抛
        # ConnectionResetError，然后 _err 再抛一次，整个线程留一坨 traceback。
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store" if not cache else "public,max-age=3600")
            for name, value in headers or ():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            self.close_connection = True

    def _json(self, obj, code=200, headers=None):
        self._send(code, {"ok": True, **obj} if code == 200 and isinstance(obj, dict)
                   and "ok" not in obj else obj, headers=headers)

    def _err(self, message, code=400):
        self._send(code, {"ok": False, "error": str(message)})

    def _admin_api(self):
        """本机回环管理员或宿主 admin；普通宿主用户不能调管理接口。"""
        if type(self).workspace_resolver is None:
            return self.client_address[0] == HOST
        return self.workspace_role == "admin"

    def _backup_admin(self):
        """备份/回退会动整库：本机管理员或宿主管理员才可用。"""
        if type(self).workspace_resolver is None:
            return self.client_address[0] == HOST
        return self.workspace_role == "admin"

    def _origin_ok(self):
        """拒绝其它网页发来的写请求：本机服务也不接受跨站 CSRF。"""
        origin = self.headers.get("Origin") or self.headers.get("Referer") or ""
        if not origin:
            return True                      # 命令行/本地脚本没有 Origin
        parts = _origin_parts(origin)
        if parts is None:
            return False
        if parts in TRUSTED_ORIGINS:
            return True
        _, host, port = parts
        return host in ("127.0.0.1", "localhost", "::1") and port == self.server.server_address[1]

    def _integration(self, path, qs):
        """对外集成接口：给视频工作站 / 其他 AI 的只读交接层。"""
        from core import integration
        if not integration.authorized(self.headers, self.client_address[0]):
            return self._err("UNAUTHORIZED：请在请求头带上 X-LCT-Token"
                             "（未配置 integration_token 时只允许本机访问）", 401)
        name = path[len("/api/integration/v1/"):].strip("/")
        owner = db.active_owner()
        if name == "manifest":
            return self._json(integration.manifest())
        if name == "health":
            return self._json(integration.health())
        if name == "catalog":
            return self._json(integration.catalog(owner, qs))
        if name == "posts":
            data, err = integration.posts(owner, qs)
        elif name == "production":
            data, err = integration.production(owner, qs)
        elif name == "functions":
            data, err = integration.functions(), None
        elif name == "storyboard":
            data, err = integration.storyboard(owner, qs)
        elif name == "ai-handoff":
            fmt = (qs.get("format", ["json"])[0] or "json").strip().lower()
            if fmt in ("prompt", "markdown", "text", "txt"):
                text, err = integration.ai_handoff_prompt(owner, qs)
                if err:
                    return self._err(err, 404 if ("不存在" in err or "没有" in err) else 400)
                return self._send(200, text, "text/markdown; charset=utf-8")
            data, err = integration.ai_handoff(owner, qs)
        else:
            return self._err("NOT_FOUND", 404)
        if err:
            return self._err(err, 404 if ("不存在" in err or "没有" in err) else 400)
        return self._json(data)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > 8 * 1024 * 1024:
            raise ValueError("PAYLOAD_TOO_LARGE")
        raw = self.rfile.read(length) if length else b"{}"
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8", "replace"))

    def _static(self, rel, *, root=BASE):
        root = os.path.realpath(root)
        target = os.path.realpath(os.path.join(root, rel))
        if not os.path.normcase(target).startswith(os.path.normcase(root) + os.sep) or not os.path.isfile(target):
            return self._err("NOT_FOUND", 404)
        ctype = mimetypes.guess_type(target)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        # Never cache code: a stale HTML/JS would silently undo UI fixes on refresh.
        cache = rel.startswith("web/") and not target.endswith((".html", ".js", ".css"))
        with open(target, "rb") as f:
            self._send(200, f.read(), ctype, cache=cache)

    def _cover(self, url, width=""):
        """Proxy/cache remote cover images so dashboard thumbnails survive hotlink protection.

        带 w 参数时额外缓存一份缩略图：列表页一张封面动辄 1080×1080，
        十几张同时解码会让首页卡一下；缩略图只保留显示需要的像素。
        """
        import hashlib
        import urllib.request
        # parse_qs already percent-decodes; unquoting again corrupts signed URLs
        # (x-signature contains '%'/'+' after decoding), which the CDN answers
        # with 403 and the thumbnail silently falls back to "无封面".
        url = url or ""
        if not url.startswith(("http://", "https://")):
            return self._err("BAD_COVER_URL", 404)
        if not _cover_host_ok(url):
            return self._err("COVER_HOST_BLOCKED", 403)
        cache = os.path.join(db.DATA_DIR, "covers")
        os.makedirs(cache, exist_ok=True)
        fp = os.path.join(cache, hashlib.md5(url.encode("utf-8")).hexdigest() + ".bin")
        tp = fp + ".type"
        if not os.path.isfile(fp):
            req = urllib.request.Request(url, headers={
                "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                               "AppleWebKit/537.36 Chrome/120.0 Safari/537.36"),
                "Referer": "https://www.douyin.com/",
            })
            try:
                with urllib.request.urlopen(req, timeout=8) as r:
                    if not _cover_host_ok(r.geturl()):
                        return self._err("COVER_REDIRECT_BLOCKED", 403)
                    blob = r.read(3_000_000)
                    ctype = r.headers.get("Content-Type", "image/jpeg").split(";")[0]
                if not blob or not ctype.startswith("image/"):
                    return self._err("NOT_AN_IMAGE", 404)
                with open(fp, "wb") as f:
                    f.write(blob)
                with open(tp, "w", encoding="utf-8") as f:
                    f.write(ctype)
            except Exception as e:
                return self._err("COVER_FETCH_FAILED: %s" % str(e)[:80], 404)
        ctype = "image/jpeg"
        if os.path.isfile(tp):
            with open(tp, encoding="utf-8") as f:
                ctype = f.read().strip() or ctype
        try:
            wanted = int(width or 0)
        except (TypeError, ValueError):
            wanted = 0
        if 32 <= wanted <= 1200 and ctype.startswith("image/") and "svg" not in ctype:
            thumb = "%s.w%d" % (fp, wanted)
            if not os.path.isfile(thumb):
                try:
                    from PIL import Image
                    with Image.open(fp) as image:
                        if image.width <= wanted:
                            thumb = ""      # 原图已经够小，不必再压一次
                        else:
                            image = image.convert("RGB")
                            height = max(1, round(image.height * wanted / image.width))
                            image = image.resize((wanted, height), Image.LANCZOS)
                            temp = "%s.%d.tmp" % (thumb, threading.get_ident())
                            image.save(temp, "JPEG", quality=82, optimize=True)
                            os.replace(temp, thumb)
                except Exception:                               # noqa: BLE001
                    thumb = ""
            if thumb and os.path.isfile(thumb):
                with open(thumb, "rb") as f:
                    return self._send(200, f.read(), "image/jpeg", cache=True)
        with open(fp, "rb") as f:
            return self._send(200, f.read(), ctype, cache=True)

    def _local_video(self, path):
        """按浏览器请求的字节范围提供本地视频，支持跳到分镜时间。"""
        target = os.path.realpath(path or "")
        roots = (os.path.normcase(os.path.realpath(BASE)), os.path.normcase(os.path.realpath(db.DATA_DIR)))
        if not os.path.normcase(target).startswith(tuple(root + os.sep for root in roots)) or not os.path.isfile(target):
            return self._err("VIDEO_NOT_FOUND", 404)
        content_type = {".mp4": "video/mp4", ".m4v": "video/mp4",
                        ".webm": "video/webm", ".mov": "video/quicktime"}.get(
                            os.path.splitext(target)[1].lower())
        if not content_type:
            return self._err("UNSUPPORTED_FORMAT", 404)
        size = os.path.getsize(target)
        start, end = 0, size - 1
        range_header = self.headers.get("Range", "")
        if range_header:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header)
            if match and match.group(1):
                start = int(match.group(1))
                end = min(int(match.group(2)), end) if match.group(2) else end
            elif match and match.group(2) and int(match.group(2)) > 0:
                start = max(0, size - int(match.group(2)))
            else:
                start = size
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        length = end - start + 1
        self.send_response(206 if range_header else 200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        if range_header:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.end_headers()
        try:
            with open(target, "rb") as video:
                video.seek(start)
                while length > 0:
                    chunk = video.read(min(length, 256 * 1024))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    length -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _playback_segment(self, post, slot):
        try:
            upstream = media.open_playback_segment(post, slot, self.headers.get("Range", ""))
        except ValueError:
            return self._err("INVALID_RANGE", 416)
        except OSError:
            return self._err("VIDEO_STREAM_UNAVAILABLE", 502)
        if upstream is None:
            return self._err("VIDEO_NOT_FOUND", 404)
        with upstream:
            content_type = upstream.headers.get_content_type()
            if upstream.status not in (200, 206) or content_type not in ("video/mp4", "video/webm", "application/octet-stream"):
                return self._err("VIDEO_STREAM_UNAVAILABLE", 502)
            content_range = upstream.headers.get("Content-Range", "")
            if upstream.status == 206 and not re.fullmatch(r"bytes \d+-\d+/\d+", content_range):
                return self._err("INVALID_UPSTREAM_RANGE", 502)
            try:
                self.send_response(upstream.status)
                self.send_header("Content-Type", "video/mp4" if content_type == "application/octet-stream" else content_type)
                self.send_header("Cache-Control", "private, no-store")
                for field in ("Content-Length", "Accept-Ranges", "Content-Range"):
                    if upstream.headers.get(field):
                        self.send_header(field, upstream.headers[field])
                self.end_headers()
                while (block := upstream.read1(64 * 1024)):
                    self.wfile.write(block)
            except OSError:
                self.close_connection = True

    def do_GET(self):
        return self.dispatch_workspace(self._get)

    def _get(self):
        u = urllib.parse.urlparse(self.path)
        path, qs = u.path, urllib.parse.parse_qs(u.query)
        try:
            if (m := re.match(r"^/api/batches/(\d+)(?:/|$)", path)) and not db.one(
                    "SELECT id FROM batches WHERE id=? AND owner_account_id=?", (int(m[1]), db.active_owner())):
                return self._err("BATCH_NOT_FOUND", 404)
            if (m := re.match(r"^/api/posts/(\d+)(?:/|$)", path)) and not self._workspace_post(int(m[1])):
                return self._err("POST_NOT_FOUND", 404)
            if path in ("/", "/index.html"):
                return self._static("web/index.html")
            if path in ("/admin", "/admin/"):
                user = getattr(self, "host_user", None)
                if host_auth.enabled() and user and user.get("role") != "admin":
                    return self._err("ADMIN_REQUIRED", 403)
                # 管理员界面仍是完整工作台，只是导航多出系统设置。
                return self._static("web/index.html")
            if path == "/favicon.ico":
                return self._send(204, b"")
            if path.startswith("/web/"):
                target = os.path.realpath(os.path.join(BASE, path.lstrip("/")))
                if os.path.commonpath((target, WEB)) != WEB:
                    return self._err("NOT_FOUND", 404)
                return self._static(path.lstrip("/"))
            if path.startswith("/data/frames/"):
                frame = urllib.parse.unquote(path.lstrip("/"))
                filename = frame.removeprefix("data/frames/")
                if not filename or "/" in filename or "\\" in filename:
                    return self._err("FRAME_NOT_FOUND", 404)
                folder = os.path.join(db.DATA_DIR, "frames")
                # 旧版曾把自定义数据目录相对仓库的路径写入数据库。
                absolute = os.path.join(folder, filename)
                try:
                    legacy = os.path.relpath(absolute, BASE).replace("\\", "/")
                except ValueError:
                    legacy = frame
                if not db.one("SELECT s.id FROM shots s JOIN videos v ON v.id=s.video_id "
                              "JOIN batches b ON b.id=v.batch_id WHERE s.frame IN (?,?) AND b.owner_account_id=?",
                              (frame, legacy, db.active_owner())):
                    return self._err("FRAME_NOT_FOUND", 404)
                return self._static(filename, root=folder)
            if path.startswith("/api/integration/"):
                return self._integration(path, qs)
            if path == "/api/auth/me":
                if not host_auth.enabled():
                    return self._json({"mode": "local-test", "user": None, "role": None})
                user = getattr(self, "host_user", None)
                if not user:
                    return self._err("UNAUTHENTICATED", 401)
                return self._json({"mode": "host", "user": user, "role": user["role"]})
            if path == "/api/host/users":
                if not host_auth.enabled():
                    return self._err("HOST_MODE_DISABLED", 404)
                return self._json({"users": host_auth.list_users()})
            if path == "/api/workspace/v1/identity":
                owner = db.active_owner()
                mode = "host" if type(self).workspace_resolver is not None else "local-test"
                host_user = getattr(self, "host_user", None) if host_auth.enabled() else None
                return self._json({"mode": mode, "workspace_id": owner or None,
                                   "role": self.workspace_role if mode == "host" else None,
                                   "host_role": (host_user or {}).get("role"),
                                   "host_user": ({"username": host_user["username"],
                                                  "display_name": host_user["display_name"]}
                                                 if host_user else None),
                                   "full_workbench": (True if host_auth.enabled() else
                                                      mode == "local-test" or self._full_local_preview(owner)),
                                   "external_identity_connected": mode == "host"})
            if path == "/api/workspace/v1/host-contract":
                if type(self).workspace_resolver is None:
                    return self._err("WORKSPACE_HOST_REQUIRED", 403)
                return self._json(workspace_home.host_contract(self.workspace_role))
            if path == ADMIN_STATUS_PATH:
                if not self._admin_api():
                    return self._err("WORKSPACE_ADMIN_REQUIRED", 403)
                return self._json(workspace_home.admin_status())
            if path == ADMIN_CONNECTIONS_PATH:
                if not self._admin_api():
                    return self._err("WORKSPACE_ADMIN_REQUIRED", 403)
                return self._json(connection_settings.read())
            if path == ADMIN_TASKS_PATH or ADMIN_TASK_LOG_PATH.fullmatch(path):
                if not self._admin_api():
                    return self._err("WORKSPACE_ADMIN_REQUIRED", 403)
                if path == ADMIN_TASKS_PATH:
                    status = qs.get("status", ["active"])[0]
                    if status not in ("active", "all", "queued", "running", "done", "error"):
                        return self._err("INVALID_TASK_STATUS")
                    upstream_id = qs.get("upstream_id", [""])[0].strip()
                    if upstream_id and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", upstream_id):
                        return self._err("INVALID_UPSTREAM_ID", 400)
                    return self._json(tasks.admin_task_runs(status, upstream_id or None))
                run_id = int(ADMIN_TASK_LOG_PATH.fullmatch(path)[1])
                data = tasks.task_logs(run_id, admin=True)
                return self._json(data) if data else self._err("TASK_NOT_FOUND", 404)
            if (trace := ADMIN_TASK_TRACE_PATH.fullmatch(path)):
                if not self._admin_api():
                    return self._err("WORKSPACE_ADMIN_REQUIRED", 403)
                data = tasks.task_trace(int(trace[1]))
                return self._json(data) if data else self._err("TASK_NOT_FOUND", 404)
            if (match := ADMIN_TASK_UPSTREAM_PATH.fullmatch(path)):
                if not self._admin_api():
                    return self._err("WORKSPACE_ADMIN_REQUIRED", 403)
                return self._json(tasks.lookup_task_upstream(int(match[1]), match[2]))
            if (m := re.fullmatch(r"/api/workspace/v1/ranking-insights/(\d+)/export", path)):
                output = qs.get("format", ["json"])[0]
                if output not in ("json", "markdown"):
                    return self._err("INVALID_EXPORT_FORMAT")
                try:
                    report = batchinsight.export_report(db.active_owner(), int(m[1]))
                except LookupError as e:
                    return self._err(e, 404)
                if output == "markdown":
                    return self._send(200, report["markdown"], "text/markdown; charset=utf-8")
                return self._json(report)
            if path == "/api/workspace/v1/home":
                raw_page = qs.get("page", ["0"])[0]
                if not re.fullmatch(r"\d{1,8}", raw_page):
                    return self._err("INVALID_PAGE")
                return self._json(workspace_home.summary(db.active_owner(), int(raw_page),
                                  overview_only=qs.get("part") == ["overview"]))
            if path == "/api/workspace/v1/interests":
                owner = db.active_owner()
                return self._json(workspace_home.interest_lists(owner, workspace_home.workspace_rows(owner)))
            if path == "/api/workspace/v1/topic-library":
                return self._json(workspace_home.topic_library(db.active_owner()))
            if path == "/api/workspace/v1/topic-library/recommend":
                return self._json(workspace_home.recommend_from_favorites(
                    db.active_owner(), limit=max(1, min(36, collectors.to_int(qs.get("limit", ["8"])[0]) or 8)),
                    need=qs.get("need", [""])[0], profile_id=collectors.to_int(qs.get("profile_id", ["0"])[0]),
                    product_scope=qs.get("product_scope", ["none"])[0],
                    offset=max(0, collectors.to_int(qs.get("offset", ["0"])[0]))))
            if path == "/api/workspace/v1/creator":
                try:
                    return self._json(workspace_home.creator_detail(db.active_owner(), qs.get("key", [""])[0]))
                except LookupError as e:
                    return self._err(e, 404)
            if path == "/api/workspace/v1/capabilities":
                return self._json(workspace_home.capabilities())
            if path == "/api/bootstrap":
                return self._json({
                    "name": "工作台",
                    "tabs": tasks.TABS,
                    "specs": tasks.specs(),
                    "state": state(),
                    "llm": llm.status(),
                    "executor": executor.status(),
                })
            if path == "/api/state":
                return self._json(state())
            if path == "/api/hotboard":
                return self._json(hotboard.build())
            if path == "/api/batches":
                return self._json({"rows": batches.list_batches(db.active_owner())})
            if path == "/api/library":
                return self._json(batches.library_overview(compact=qs.get("view") == ["compact"]))
            if path == "/api/system/backups":
                if not self._backup_admin():
                    return self._err("BACKUP_ADMIN_REQUIRED", 403)
                return self._json({"backups": backup.list_backups(), "retention_days": backup.RETENTION_DAYS,
                                   "drills": backup.drills(), "copy": backup.copy_status()})
            if path == "/api/system/health":
                if not self._backup_admin():
                    return self._err("BACKUP_ADMIN_REQUIRED", 403)
                return self._json({"health": health.snapshot(), "alerts": health.recent(),
                                   "config": health.config(), "drills": backup.drills()})
            if path == "/api/system/cloud":
                if not self._backup_admin():
                    return self._err("BACKUP_ADMIN_REQUIRED", 403)
                return self._json({
                    "storage": object_storage.status(),
                    "database": db.backend_info(),
                    "runtime": {
                        "api_workers": int(os.environ.get("LCT_WORKER_COUNT", "1") or 1),
                        "multi_worker_ready": leader.enabled(),
                        "leader": leader.is_leader() if leader.enabled() else True,
                        "note": ("PostgreSQL + leader 选举已启用；只有 leader 跑自动同步/备份/任务队列。"
                                 if leader.enabled() else
                                 "当前单进程 + SQLite；接 PostgreSQL 并设置 LCT_MULTI_WORKER=1 才启用多 worker。"),
                    },
                    "static": {
                        "mode": "local",
                        "publish_command": "python tools/publish_web_cos.py",
                        "note": "配置 LCT_COS_* 后执行发布命令，把 web/ 和 index.html 上传到 COS。",
                    },
                })
            if path == "/api/system/ci":
                if not self._backup_admin():
                    return self._err("BACKUP_ADMIN_REQUIRED", 403)
                with _ci_lock:
                    ci_state = _ci_state.copy()
                return self._json({**ci_state, "available": _ci_available(), "result": _ci_last()})
            if path.startswith("/api/batches/") and path.endswith("/export.xlsx"):
                bid = int(path.split("/")[3])
                batch = db.one("SELECT kind FROM batches WHERE id=?", (bid,))
                if batch and batch["kind"] == "storyboard":
                    data = xlsx.shots_xlsx(batches.shot_batch(bid)["shots"])
                else:
                    from core import account_report
                    report_id = collectors.to_int(qs.get("report_id", ["0"])[0])
                    document = account_report.saved_document(bid, report_id)
                    if report_id and not document.get("references"):
                        return self._err("REPORT_NOT_FOUND", 404)
                    rows = document["references"] if report_id else batches.batch_posts(bid, "", 5000)
                    data = xlsx.posts_xlsx(rows, account_report.work_breakdowns(document))
                self.send_response(200)
                self.send_header("Content-Type",
                                 "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                self.send_header("Content-Disposition",
                                 'attachment; filename="batch_%d.xlsx"' % bid)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return
            if path.startswith("/api/batches/") and path.endswith("/music-chart"):
                bid = int(path.split("/")[3])
                row = db.one("SELECT result_json FROM task_runs WHERE task_key='music_rank' "
                             "AND json_valid(result_json) AND json_extract(result_json,'$.data.music_chart')=1 "
                             "AND COALESCE(json_extract(result_json,'$.data.batch_id'),"
                             "json_extract(result_json,'$.data.preview_batch_id'))=? ORDER BY id DESC LIMIT 1",
                             (bid,))
                return self._json({"chart": json.loads(row["result_json"]).get("data") if row else None})
            if path.startswith("/api/batches/") and path.endswith("/insight"):
                bid = int(path.split("/")[3])
                return self._json({**batchinsight.latest(bid), "pending": batchinsight.pending(bid, db.active_owner())})
            if match := re.fullmatch(r"/api/task-runs/(\d+)/snapshot-insight", path):
                from core import hot_snapshot
                return self._json(hot_snapshot.analyze(int(match[1])))
            if path.startswith("/api/batches/") and path.endswith("/reports"):
                bid = int(path.split("/")[3])
                rows = db.query("SELECT * FROM reports r WHERE ref_id=? AND kind IN ('account_batch','batch_insight') "
                                "AND " + db.REPORT_OWNER_SQL + "=? ORDER BY id DESC", (bid, db.active_owner()))
                reports = [db.load_report(row) for row in rows]
                return self._json({"reports": [r for r in reports if batchinsight.saved_report_matches_batch(r)]})
            if re.fullmatch(r"/api/batches/\d+/shots/\d+/clip", path):
                _, _, _, bid, _, sid, _ = path.split("/")
                row = db.one("SELECT s.*,v.path FROM shots s JOIN videos v ON s.video_id=v.id "
                             "JOIN batches b ON v.batch_id=b.id WHERE b.id=? AND s.id=? "
                             "AND b.kind='storyboard' AND b.owner_account_id=CAST(? AS INTEGER)",
                             (int(bid), int(sid), db.get_setting("self_account_id", "0") or "0"))
                if not row or not row["path"]:
                    return self._err("SHOT_NOT_FOUND", 404)
                clip = storyboard.make_clip(row["path"], row, row["video_id"])
                return self._local_video(clip) if clip else self._err("SHOT_CLIP_UNAVAILABLE", 404)
            if (m := re.fullmatch(r"/api/batches/(\d+)/storyboard-export", path)):
                try:
                    return self._json(workspace_home.storyboard_export(db.active_owner(), int(m[1])))
                except LookupError as e:
                    return self._err(e, 404)
            if path.startswith("/api/batches/") and path.endswith("/shots"):
                return self._json(batches.shot_batch(int(path.split("/")[3])))
            if path.startswith("/api/batches/") and path.endswith("/posts"):
                bid = int(path.split("/")[3])
                ctype = qs.get("type", [""])[0]
                from core import account_report
                breakdowns = account_report.work_breakdowns(account_report.saved_document(bid))
                rows = batches.batch_work_rows(bid, ctype)
                for row in rows:
                    if row["id"] in breakdowns:
                        row["breakdown"] = breakdowns[row["id"]]
                return self._json({"rows": rows})
            if path.startswith("/api/batches/"):
                bid = int(path.rsplit("/", 1)[-1])
                days = {"0": 0, "365": 365, "30": 30, "7": 7}.get(qs.get("days", ["0"])[0])
                if days is None:
                    return self._err("INVALID_DATE_WINDOW")
                result = batches.build(bid, qs.get("type", [""])[0], qs.get("metric", ["plays"])[0], days=days)
                owner = db.active_owner()
                result["owner_id"] = owner
                result["creator_interest"] = workspace_home.batch_creator_state(owner, result.get("account"))
                result["topic_saved"] = bool(db.one("SELECT 1 FROM saved_topic_batches WHERE owner_account_id=? AND batch_id=?",
                                                   (owner, bid)))
                return self._json(result)
            if path.startswith("/api/posts/") and path.endswith("/detail"):
                pid = int(path.split("/")[3])
                owner = db.active_owner()
                rows = workspace_home.workspace_rows(owner, pid)
                if not rows:
                    return self._err("POST_NOT_FOUND", 404)
                detail = batches.post_detail(pid)
                if not detail:
                    return self._err("POST_NOT_FOUND", 404)
                return self._json({"detail": {**detail, "owner_id": owner,
                                               "automatic_analysis": post_analysis.detail(owner, rows[0]),
                                               "interest": workspace_home.post_state(owner, rows[0])}})
            if path.startswith("/api/posts/") and path.endswith("/download"):
                pid = int(path.split("/")[3])
                if not workspace_home.workspace_rows(db.active_owner(), pid):
                    return self._err("POST_NOT_FOUND", 404)
                return self._json(media.download_post(pid))
            if (m := re.fullmatch(r"/api/posts/(\d+)/playback(?:/([0-2]))?", path)):
                rows = workspace_home.workspace_rows(db.active_owner(), int(m[1]))
                if not rows:
                    return self._err("POST_NOT_FOUND", 404)
                if m[2] is not None:
                    return self._playback_segment(rows[0], int(m[2]))
                return self._json(media.playback(rows[0], refresh=qs.get("refresh") == ["1"]))
            if path == "/api/dashboard":
                metric = qs.get("metric", ["plays"])[0]
                aid = int(qs.get("account_id", ["0"])[0])
                if aid and aid != db.active_owner():
                    return self._err("ACCOUNT_NOT_FOUND", 404)
                days = int(qs.get("days", ["30"])[0])
                return self._json(dashboard.build(metric, aid, days))
            if path == "/api/comments":
                bid = int(qs.get("batch_id", ["0"])[0])
                if bid:
                    if not db.one("SELECT id FROM batches WHERE id=? AND owner_account_id=?", (bid, db.active_owner())):
                        return self._err("BATCH_NOT_FOUND", 404)
                    urls = {p['url'] for p in batches.batch_posts(bid, limit=5000) if p.get('url')}
                    if not urls:
                        return self._json({"rows": []})
                    rows = db.query("SELECT * FROM comments WHERE post_url IN (" + ",".join("?" for _ in urls)
                                    + ") ORDER BY id DESC LIMIT 200", tuple(urls))
                    return self._json({"rows": rows})
                rows = db.query("SELECT c.* FROM comments c WHERE EXISTS (SELECT 1 FROM posts p "
                                "JOIN batches b ON b.id=p.batch_id WHERE p.url=c.post_url "
                                "AND b.owner_account_id=?) ORDER BY c.id DESC LIMIT 200", (db.active_owner(),))
                return self._json({"rows": rows})
            if path == "/api/library/task-results":
                raw_offset = qs.get("offset", ["0"])[0]
                if not re.fullmatch(r"\d{1,8}", raw_offset):
                    return self._err("INVALID_OFFSET")
                rows = db.query("SELECT t.id,t.task_key,t.title,t.engine,t.detail,t.created_at" +
                                db.TASK_OWNER_JOIN + " WHERE " + db.TASK_OWNER_SQL +
                                "=? AND t.status='done' ORDER BY t.id DESC LIMIT 16 OFFSET ?",
                                (db.active_owner(), int(raw_offset)))
                return self._json({"rows": rows[:15], "has_more": len(rows) > 15})
            if path == "/api/task-runs":
                rows = db.query(
                    "SELECT t.id,t.task_key,t.title,t.status,t.engine,t.detail,t.elapsed_ms,t.created_at,t.background,t.retry_at,"
                    "t.params_json,t.result_json"
                    + db.TASK_OWNER_JOIN + " WHERE " + db.TASK_OWNER_SQL
                    + "=? AND t.task_key NOT IN ('star_query',?,?) ORDER BY t.id DESC LIMIT 100",
                    (db.active_owner(), *tasks.RETIRED_TASKS))
                return self._json({"rows": [tasks.task_run_summary(row) for row in rows]})
            if (log := TASK_LOG_PATH.fullmatch(path)):
                data = tasks.task_logs(int(log[1]))
                return self._json(data) if data else self._err("TASK_NOT_FOUND", 404)
            if (task := re.fullmatch(r"/api/task-runs/([0-9]{1,18})", path)):
                result = tasks.task_result(int(task[1]))
                return self._json(result) if result["ok"] else self._err("TASK_NOT_FOUND", 404)
            if path == "/api/collector/status":
                return self._json({**browser.status(), "asr": storyboard.asr_status(),
                                   "relay": tikhub_search.status(),
                                   "collector_endpoint_configured": bool(db.get_setting("collector_endpoint", "").strip()),
                                   "search_blocked_until": db.get_setting("cdp_search_blocked_until", "0")})
            if path == "/api/usage":
                return self._json(usage.summary())
            if path == "/api/address-pool":
                return self._json({"addresses": addresspool.list_addresses(),
                                   "stats": addresspool.stats(),
                                   "summary": addresspool.summary_text()})
            if path == "/api/executor/status":
                return self._json(executor.status())
            if path == "/api/collector/selftest-page":
                return self._send(200, browser.SELFTEST_PAGE, "text/html; charset=utf-8")
            if path == "/api/collector/selftest-data":
                return self._send(200, browser.selftest_data())
            if path == "/api/cover":
                return self._cover(qs.get("url", [""])[0], qs.get("w", [""])[0])
            if path == "/api/video":
                video_path = qs.get("path", [""])[0]
                owner_params = (video_path, db.active_owner())
                if not video_path or not db.one(
                        "SELECT v.id FROM videos v JOIN batches b ON b.id=v.batch_id "
                        "WHERE v.path=? AND b.owner_account_id=? UNION ALL "
                        "SELECT p.id FROM posts p JOIN batches b ON b.id=p.batch_id "
                        "WHERE p.video_path=? AND b.owner_account_id=? LIMIT 1",
                        owner_params * 2):
                    return self._err("VIDEO_NOT_FOUND", 404)
                return self._local_video(video_path)
            if path == "/api/settings":
                return self._json({"settings": masked_settings(), "llm": llm.status(),
                                   "executor": executor.status()})
            if path == "/api/reports":
                kinds = [k for k in (qs.get("kinds", [""])[0] or "").split(",") if k.strip()]
                sql = ("SELECT id,kind,ref_id,title,engine,created_at,payload FROM reports r WHERE "
                       + db.REPORT_OWNER_SQL + "=?")
                args = [db.active_owner()]
                if kinds:
                    sql += " AND r.kind IN (%s)" % ",".join("?" * len(kinds))
                    args += kinds
                rows = db.query(sql + " ORDER BY r.created_at DESC,r.id DESC LIMIT 200", tuple(args))
                return self._json({"rows": [
                    {key: value for key, value in row.items() if key != 'payload'} for row in rows
                    if row['kind'] != 'batch_insight' or batchinsight.saved_report_matches_batch(db.load_report(row))
                ]})
            if path.startswith("/api/reports/"):
                row = db.one("SELECT * FROM reports r WHERE id=? AND " + db.REPORT_OWNER_SQL + "=?",
                             (path.rsplit("/", 1)[-1], db.active_owner()))
                report = db.load_report(row) if row else None
                return (self._json({"report": report}) if report and batchinsight.saved_report_matches_batch(report)
                        else self._err("REPORT_NOT_FOUND", 404))
            if path == "/api/account-context":
                return self._json(profiles.active_context())
            if path == "/api/profile-versions":
                return self._json({"ok": True, "rows": db.query(
                    "SELECT version,source,created_at FROM profile_versions "
                    "WHERE owner_account_id=? ORDER BY version DESC LIMIT 20", (db.active_owner(),))})
            if path == "/api/profiles":
                return self._json({"rows": profiles.list_all(), "steps": profiles.STEPS, "owner_id": db.active_owner()})
            if path.startswith("/api/profiles/") and path.endswith("/detail"):
                profile = profiles.get(int(path.split("/")[3]))
                return self._json({"profile": profile}) if profile else self._err("PROFILE_NOT_FOUND", 404)
            if path == "/api/topics/recommend":
                return self._json(topiclab.recommend(
                    max(1, min(36, collectors.to_int(qs.get("limit", ["8"])[0]) or 8)),
                    collectors.to_int(qs.get("account_id", ["0"])[0]),
                    need=qs.get("need", [""])[0],
                    profile_id=collectors.to_int(qs.get("profile_id", ["0"])[0]),
                    product_scope=qs.get("product_scope", ["none"])[0],
                    offset=max(0, collectors.to_int(qs.get("offset", ["0"])[0]))))
            if path.startswith("/api/topics/") and path.endswith("/detail"):
                result = topiclab.detail(int(path.split("/")[3]))
                return self._json(result) if result["ok"] else self._err("TOPIC_NOT_FOUND", 404)
            if path == "/api/products":
                return self._json({"ok": True, "rows": db.query(
                    "SELECT id,name,detail,created_at FROM products WHERE owner_account_id=? "
                    "ORDER BY id DESC", (db.active_owner(),))})
            if path == "/api/tendency":
                from core import tendency as _tendency
                return self._json(_tendency.snapshot())
            if path == "/api/tendency/keywords":
                from core import tendency as _tendency
                limit = int(qs.get("limit", ["6"])[0] or 6)
                return self._json({"ok": True, "keywords": _tendency.keywords_for(limit=limit)})
            if path == "/api/topics/scope":
                scope_owner = db.active_owner()
                row = db.one(
                    "SELECT COUNT(DISTINCT b.id) AS batches, COUNT(p.id) AS posts, "
                    "SUM(CASE WHEN TRIM(COALESCE(p.transcript,''))<>'' THEN 1 ELSE 0 END) AS transcripts "
                    "FROM posts p JOIN batches b ON b.id=p.batch_id WHERE b.owner_account_id=?",
                    (scope_owner,)) or {}
                def _scope_like(words):
                    sql = ("SELECT COUNT(*) AS c FROM batches WHERE owner_account_id=? AND ("
                           + " OR ".join(["name LIKE ?"] * len(words)) + ")")
                    return (db.one(sql, tuple([scope_owner] + ["%" + w + "%" for w in words])) or {}).get("c", 0)
                boards = _scope_like(["热搜", "热榜", "榜单", "话题", "上升"])
                keywords = _scope_like(["关键词"])
                boards += (db.one("SELECT COUNT(*) AS c FROM batches WHERE owner_account_id=? "
                                  "AND kind='storyboard'", (scope_owner,)) or {}).get("c", 0) * 0
                return self._json({
                    "ok": True,
                    "batches": row.get("batches") or 0,
                    "posts": row.get("posts") or 0,
                    "transcripts": row.get("transcripts") or 0,
                    "kinds": [
                        {"label": "视频作品", "value": row.get("posts") or 0},
                        {"label": "热点与热榜", "value": boards},
                        {"label": "关键词", "value": keywords},
                        {"label": "分镜记录", "value": (db.one(
                            "SELECT COUNT(*) AS c FROM batches WHERE owner_account_id=? AND kind='storyboard'",
                            (scope_owner,)) or {}).get("c", 0)},
                    ],
                })
            if path == "/api/topics":
                return self._json({"rows": db.query("SELECT * FROM topics WHERE owner_account_id=? AND saved_at IS NOT NULL "
                                                    "ORDER BY saved_at DESC,id DESC LIMIT 300", (db.active_owner(),))})
            if path == "/api/scripts/context":
                topic_id = collectors.to_int(qs.get("topic_id", ["0"])[0])
                topic = qs.get("topic", [""])[0].strip()[:500]
                owner = db.active_owner()
                profile_id = collectors.to_int(qs.get("profile_id", ["0"])[0])
                selected = db.one("SELECT title,angle,refs FROM topics WHERE id=? AND owner_account_id=?",
                                  (topic_id, owner)) if topic_id else None
                if topic_id and not selected:
                    return self._err("TOPIC_NOT_FOUND", 404)
                profile = db.one("SELECT id,name FROM profiles WHERE COALESCE(account_id,0)=? "
                                 "AND (?=0 OR id=?) ORDER BY updated_at DESC,id DESC LIMIT 1",
                                 (owner, profile_id, profile_id))
                if profile_id and not profile:
                    return self._err("PROFILE_NOT_FOUND", 404)
                reference_id = collectors.to_int(qs.get("reference_post_id", ["0"])[0])
                profile_id = (profile or {}).get("id", 0)
                topic = (selected or {}).get("title") or topic
                angle = (selected or {}).get("angle") or ("" if selected else qs.get("angle", [""])[0].strip())
                context = profiles.active_context(profile_id=profile_id) if topic and not (selected or reference_id) else {}
                references = scriptreport.writing_references(topic, selected, reference_id, context)
                if references is None:
                    return self._err("REFERENCE_NOT_FOUND", 404)
                account = db.one("SELECT nickname FROM accounts WHERE id=?", (owner,)) if owner else None
                return self._json({"ok": True, "owner_id": owner, "topic": topic,
                                   "angle": angle, "reviewed_sources": scriptreport.reviewed_sources(topic, angle, profile_id, references),
                                   "refs": len(references),
                                   "references": [scriptreport.reference_summary(item) for item in references],
                                   "profile_id": profile_id,
                                   "account": (profile or {}).get("name") or (account or {}).get("nickname")
                                   or "当前工作区",
                                   "versions": scriptreport.versions(topic_id, topic, reference_id) if topic else []})
            video_import = re.fullmatch(r"/api/workspace/v1/scripts/(\d+)/video-import", path)
            if video_import:
                row = db.one("SELECT r.title,r.payload FROM reports r WHERE r.id=? AND r.kind='script' AND "
                             + db.REPORT_OWNER_SQL + "=?", (int(video_import[1]), db.active_owner()))
                if not row:
                    return self._err("REPORT_NOT_FOUND", 404)
                report = db.load_report(row)
                return self._json({"ok": True,
                                   "url": "" if type(self).workspace_resolver is not None else
                                   scriptreport.video_import_url(db.get_setting("video_import_url")),
                                   "payload": scriptreport.video_payload(report["title"], report["payload"])})
            if path == "/api/scripts":
                return self._json({"rows": db.query("SELECT * FROM scripts WHERE owner_account_id=? "
                                                    "ORDER BY id DESC LIMIT 200", (db.active_owner(),))})
            if path == "/api/reviews":
                rows = db.query("SELECT * FROM reviews WHERE owner_account_id=? "
                                "ORDER BY publish_date DESC,id DESC", (db.active_owner(),))
                return self._json({"rows": rows[:500], "summary": analyzers.rule_review(rows)})
            if path == "/api/accounts":
                rows = db.query(
                    "SELECT a.id,a.nickname,a.platform,a.followers,(SELECT COUNT(*) FROM posts p "
                    "JOIN batches b ON b.id=p.batch_id WHERE p.account_id=a.id AND b.owner_account_id=?) post_count "
                    "FROM accounts a WHERE a.id=? OR EXISTS (SELECT 1 FROM posts p JOIN batches b ON b.id=p.batch_id "
                    "WHERE p.account_id=a.id AND b.owner_account_id=?) ORDER BY a.id DESC", (db.active_owner(),) * 3)
                account = accounts.get(db.active_owner()) if db.active_owner() else None
                return self._json({"rows": rows, "live": [account] if account else [],
                                   "auto": accounts.auto_sync_due()})
            if path == "/api/accounts/live":
                owner = db.active_owner()
                aid = int(qs.get("id", ["0"])[0] or 0)
                if aid and aid != owner:
                    return self._err("ACCOUNT_NOT_FOUND", 404)
                return self._json({"account": accounts.get(owner) if owner else None})
            if path == "/api/accounts/login-state":
                return self._json(browser.login_state())
            if path == "/api/accounts/timeline":
                owner = db.active_owner()
                aid = int(qs.get("id", ["0"])[0] or 0)
                if aid and aid != owner:
                    return self._err("ACCOUNT_NOT_FOUND", 404)
                return self._json({"rows": accounts.timeline(owner, int(qs.get("limit", ["40"])[0])) if owner else []})
            if path == "/api/hot/search":
                return self._json(hotsearch.latest(int(qs.get("limit", ["30"])[0] or 30)))
            if path == "/api/sync/status":
                if qs.get("view") == ["compact"]:
                    current = db.one("SELECT last_sync_at FROM accounts WHERE id=?", (db.active_owner(),))
                    return self._json({"state": accounts.sync_state(), "account": current})
                return self._json({"account": accounts.get(db.active_owner()) if db.active_owner() else None,
                                   "auto": accounts.auto_sync_due(),
                                   "state": accounts.sync_state(),
                                   "hot": {"age": hotsearch.stale_minutes(),
                                           "at": db.get_setting("hot_synced_at", "")},
                                   "login": browser.status()})
            if path == "/api/posts":
                limit = int(qs.get("limit", ["100"])[0])
                owner = db.active_owner()
                sql = "SELECT p.* FROM posts p JOIN batches b ON b.id=p.batch_id WHERE b.owner_account_id=?"
                args = [owner]
                if "account_id" in qs:
                    account_id = int(qs["account_id"][0])
                    if not owner or account_id != owner:
                        return self._json({"rows": []})
                    sql += " AND p.account_id=?"
                    args.append(account_id)
                return self._json({"rows": db.query(sql + " ORDER BY p.likes DESC LIMIT ?", (*args, limit))})
            if path == "/api/shots":
                vid = qs.get("video_id", ["0"])[0]
                video = db.one("SELECT v.* FROM videos v JOIN batches b ON b.id=v.batch_id "
                               "WHERE v.id=? AND b.owner_account_id=?", (vid, db.active_owner()))
                rows = db.query("SELECT * FROM shots WHERE video_id=? ORDER BY idx", (vid,)) if video else []
                return self._json({"rows": rows,
                                   "video": video})
            return self._err("NOT_FOUND: " + path, 404)
        except Exception as e:
            traceback.print_exc()
            return self._err("%s: %s" % (type(e).__name__, e), 500)

    def _workspace_post(self, pid):
        from core.hot_match import publication_matches_board

        row = db.one("SELECT p.*,b.kind AS batch_kind,b.created_at AS batch_created_at "
                     "FROM posts p JOIN batches b ON b.id=p.batch_id "
                     "WHERE p.id=? AND b.owner_account_id=?", (pid, db.active_owner()))
        return row if row and publication_matches_board(row['batch_kind'], row['publish_at'],
                                                        row['batch_created_at']) else None

    def _copy_video_upload(self):
        import uuid

        if self.headers.get_content_type() != "application/octet-stream":
            return self._err("请选择要上传的视频文件", 415)
        try:
            size = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return self._err("无效的文件长度")
        if not 0 < size <= media.MAX_BYTES:
            return self._err("请选择 180 MB 以内的视频文件", 413)
        name = urllib.parse.unquote(self.headers.get("X-Video-Name", ""))
        extension = os.path.splitext(name)[1].lower()
        if extension not in media.UPLOAD_EXTENSIONS:
            return self._err("不支持此视频格式", 415)
        owner = db.active_owner()
        token = uuid.uuid4().hex + extension
        path = media.copy_upload_path(owner, token)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temp = path + ".part"
        self.connection.settimeout(60)
        try:
            with open(temp, "xb") as handle:
                while size:
                    block = self.rfile.read(min(size, 1024 * 1024))
                    if not block:
                        return self._err("视频上传中断")
                    handle.write(block)
                    size -= len(block)
            info, _ = storyboard.probe(temp)
            if not info or not info.get("width") or not info.get("height"):
                return self._err("无法读取该文件的视频画面", 415)
            os.replace(temp, path)
            return self._json({"upload_id": token, "owner_id": owner})
        except (OSError, ValueError):
            return self._err("视频上传失败，请重试")
        finally:
            if os.path.isfile(temp):
                os.remove(temp)

    def _stream_script(self, params):
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        connected = True

        def send(event):
            nonlocal connected
            if connected:
                try:
                    self.wfile.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
                    self.wfile.flush()
                except OSError:
                    connected = False

        send({"phase": "checking"})
        try:
            result = tasks.run("write_by_topic", params, progress=lambda phase: send({"phase": phase}))
        except Exception:
            result = {"ok": False, "error": "SCRIPT_RUN_FAILED"}
        send({"result": result})

    def do_POST(self):
        if not self._origin_ok():
            return self._err("CROSS_ORIGIN_BLOCKED", 403)
        return self.dispatch_workspace(self._post)

    def _post(self):
        u = urllib.parse.urlparse(self.path)
        path = u.path
        try:
            if path == "/api/copy-analysis/upload":
                return self._copy_video_upload()
            if self.headers.get_content_type() != "application/json":
                return self._err("JSON_REQUIRED", 415)
            admin_json = path in ADMIN_TASK_ACTIONS or path in {ADMIN_CONNECTIONS_PATH, ADMIN_MODEL_TEST_PATH}
            if admin_json and not self._admin_api():
                return self._err("WORKSPACE_ADMIN_REQUIRED", 403)
            if admin_json and self.headers.get_content_type() != "application/json":
                return self._err("JSON_REQUIRED", 415)
            body = self._body()
            if path == "/api/auth/login":
                if not host_auth.enabled():
                    return self._err("HOST_MODE_DISABLED", 404)
                if not _login_rate_ok(self.client_address[0]):
                    return self._err("TOO_MANY_ATTEMPTS", 429)
                result = host_auth.login(
                    (body or {}).get("username"), (body or {}).get("password"), self.client_address[0])
                if not result:
                    _login_record(self.client_address[0])
                    return self._err("用户名或密码错误", 401)
                user, token = result
                return self._json({"user": user}, headers=[("Set-Cookie", _session_cookie(token))])
            if path == "/api/auth/logout":
                host_auth.revoke_session(host_auth.cookie_token(self.headers.get("Cookie")))
                return self._json({"ok": True}, headers=[("Set-Cookie", _session_cookie(clear=True))])
            if path == "/api/host/users":
                if not host_auth.enabled():
                    return self._err("HOST_MODE_DISABLED", 404)
                try:
                    user = host_auth.create_user(
                        (body or {}).get("username"), (body or {}).get("password"),
                        (body or {}).get("role") or "editor", (body or {}).get("display_name") or "")
                except ValueError as error:
                    return self._err(error)
                return self._json({"user": {"id": user["id"], "username": user["username"],
                                            "role": user["role"], "display_name": user["display_name"]}})
            if path == "/api/host/users/password":
                if not host_auth.enabled():
                    return self._err("HOST_MODE_DISABLED", 404)
                try:
                    host_auth.set_password((body or {}).get("username"), (body or {}).get("password"))
                except ValueError as error:
                    return self._err(error)
                return self._json({"ok": True})
            if path == "/api/host/users/disabled":
                if not host_auth.enabled():
                    return self._err("HOST_MODE_DISABLED", 404)
                try:
                    host_auth.set_disabled((body or {}).get("username"), bool((body or {}).get("disabled")))
                except ValueError as error:
                    return self._err(error)
                return self._json({"ok": True})
            if path == "/api/system/backups":
                if not self._backup_admin():
                    return self._err("BACKUP_ADMIN_REQUIRED", 403)
                try:
                    return self._json({"backup": backup.create("manual")})
                except (ValueError, OSError) as error:
                    return self._err("BACKUP_FAILED: %s" % str(error)[:160], 400)
            if path == "/api/system/backups/restore":
                if not self._backup_admin():
                    return self._err("BACKUP_ADMIN_REQUIRED", 403)
                try:
                    return self._json(backup.restore(body.get("name") if isinstance(body, dict) else ""))
                except (ValueError, OSError) as error:
                    return self._err("RESTORE_FAILED: %s" % str(error)[:160], 400)
            if path == "/api/system/backups/copy":
                if not self._backup_admin():
                    return self._err("BACKUP_ADMIN_REQUIRED", 403)
                try:
                    directory = body.get("directory") if isinstance(body, dict) else None
                    return self._json({"copy": backup.configure_copy(directory)})
                except ValueError as error:
                    return self._err(str(error), 400)
                except OSError:
                    return self._err("无法使用这个副本文件夹，请检查磁盘连接和权限。", 400)
            if path == "/api/system/backups/drill":
                if not self._backup_admin():
                    return self._err("BACKUP_ADMIN_REQUIRED", 403)
                try:
                    return self._json({"drill": backup.drill((body or {}).get("name") or "")})
                except (ValueError, OSError) as error:
                    return self._err("DRILL_FAILED: %s" % str(error)[:160], 400)
            if path == "/api/system/ci/run":
                if not self._backup_admin():
                    return self._err("BACKUP_ADMIN_REQUIRED", 403)
                if not _ci_available():
                    return self._err("当前安装包未附带自检所需的源码测试。", 409)
                return self._json({"started": _ci_start()})
            if path == "/api/system/restart":
                if not self._backup_admin():
                    return self._err("BACKUP_ADMIN_REQUIRED", 403)
                _restart_soon()
                return self._json({"restarting": True})
            if path == "/api/system/alerts/config":
                if not self._backup_admin():
                    return self._err("BACKUP_ADMIN_REQUIRED", 403)
                try:
                    return self._json({"config": health.save_config(
                        (body or {}).get("webhook"), (body or {}).get("type"),
                        (body or {}).get("disk_gb"), (body or {}).get("backup_hours"))})
                except ValueError as error:
                    return self._err(error)
            if path == "/api/system/alerts/test":
                if not self._backup_admin():
                    return self._err("BACKUP_ADMIN_REQUIRED", 403)
                return self._json({"result": health.send_webhook("[工作台] 测试告警")})
            if path == "/api/system/alerts/check":
                if not self._backup_admin():
                    return self._err("BACKUP_ADMIN_REQUIRED", 403)
                return self._json({"sent": health.check_once(), "alerts": health.recent()})
            if path == ADMIN_CONNECTIONS_PATH:
                try:
                    return self._json(connection_settings.save(body))
                except ValueError as error:
                    return self._err(error)
            if path == ADMIN_MODEL_TEST_PATH:
                if not llm.available():
                    return self._err("MODEL_KEY_MISSING")
                result = llm.test_connection()
                return self._json({"ok": True}) if result["ok"] else self._err("MODEL_CONNECTION_FAILED", 502)
            if path in ADMIN_TASK_ACTIONS:
                ids = body.get("task_ids") if isinstance(body, dict) else None
                if (not isinstance(ids, list) or not 1 <= len(ids) <= 50
                        or any(type(run_id) is not int or not 0 < run_id < 10**18 for run_id in ids)):
                    return self._err("INVALID_TASK_IDS")
                ids = list(dict.fromkeys(ids))
                if path.endswith("/bulk-delete"):
                    return self._json(tasks.delete_admin_task_records(ids))
                return self._json(workspace_home.canvas_task_export(db.active_owner(), ids))
            if (m := re.match(r"^/api/batches/(\d+)(?:/|$)", path)) and not db.one(
                    "SELECT id FROM batches WHERE id=? AND owner_account_id=?", (int(m[1]), db.active_owner())):
                return self._err("BATCH_NOT_FOUND", 404)
            if (m := re.match(r"^/api/posts/(\d+)(?:/|$)", path)) and not self._workspace_post(int(m[1])):
                return self._err("POST_NOT_FOUND", 404)
            if path == "/api/workspace/v1/interests":
                try:
                    return self._json(workspace_home.change_interest(db.active_owner(), body))
                except LookupError as e:
                    return self._err(e, 404)
                except ValueError as e:
                    return self._err(e)
            if match := re.fullmatch(r"/api/batches/(\d+)/topic-save", path):
                owner = db.active_owner()
                if type(body.get("owner_id")) is not int or body["owner_id"] != owner:
                    return self._err("WORKSPACE_CHANGED", 409)
                try:
                    return self._json(workspace_home.save_topic_batch(owner, int(match[1]), body.get("enabled")))
                except LookupError as e:
                    return self._err(e, 404)
                except ValueError as e:
                    return self._err(e)
            if path in {"/api/profiles/preference-tags", "/api/profiles/preference-tags/suggest",
                        "/api/profiles/preference-tags/confirm"}:
                owner = db.active_owner()
                if not owner or type(body.get("owner_id")) is not int or owner != body["owner_id"]:
                    return self._err("WORKSPACE_CHANGED", 409)
                try:
                    with db.task_workspace(owner):
                        if path.endswith(("/suggest", "/confirm")):
                            from core import preference_analysis
                            action = preference_analysis.suggest if path.endswith("/suggest") else preference_analysis.confirm
                            return self._json(action(owner, body))
                        return self._json(workspace_home.change_preference_tag(owner, body))
                except LookupError as e:
                    return self._err(e, 404)
                except ValueError as e:
                    return self._err(e)
            if path == "/api/products/save":
                name = str(body.get("name") or "").strip()[:60]
                detail = str(body.get("detail") or "").strip()[:800]
                if not name:
                    return self._err("EMPTY_NAME")
                pid = int(body.get("id") or 0)
                if pid:
                    updated = db.execute_count("UPDATE products SET name=?,detail=?,updated_at=? "
                                               "WHERE id=? AND owner_account_id=?",
                                               (name, detail, db.now(), pid, db.active_owner()))
                    if not updated:
                        return self._err("PRODUCT_NOT_FOUND", 404)
                else:
                    pid = db.insert("products", {"owner_account_id": db.active_owner(),
                                                 "name": name, "detail": detail,
                                                 "created_at": db.now(), "updated_at": db.now()})
                return self._json({"ok": True, "id": pid})
            if path == "/api/products/delete":
                deleted = db.execute_count("DELETE FROM products WHERE id=? AND owner_account_id=?",
                                           (int(body.get("id") or 0), db.active_owner()))
                return self._json({"ok": True}) if deleted else self._err("PRODUCT_NOT_FOUND", 404)
            if path in {"/api/profiles/position-chat", "/api/profiles/position-confirm"}:
                from core import position_chat
                owner = db.active_owner()
                if type(body.get("owner_id")) is not int or body["owner_id"] != owner:
                    return self._err("WORKSPACE_CHANGED", 409)
                with db.task_workspace(owner):
                    action = position_chat.respond if path.endswith("-chat") else position_chat.confirm
                    return self._json(action(body))
            if path == "/api/profiles/save":
                return self._json(profiles.save(
                    body.get("id", 0), body.get("name", ""), body.get("homepage", ""),
                    body.get("cookie"), body.get("answers") or {}, body.get("draft")))
            if path == "/api/profiles/draft":
                return self._json({"draft": profiles.build_draft(
                    body.get("answers") or {}, body.get("name", ""))})
            if path == "/api/accounts/sync":
                if body.get("profile_id") and not profiles.get(body["profile_id"]):
                    return self._err("PROFILE_NOT_FOUND", 404)
                expected_owner = body.get("expected_owner")
                if expected_owner is not None and type(expected_owner) is not int:
                    return self._err("INVALID_OWNER", 400)
                result = accounts.sync(
                    body.get("profile_id", 0), body.get("url", ""),
                    body.get("limit"), body.get("mode", "manual"),
                    expected_owner=expected_owner,
                    close_window=body.get("close_window") is True)
                return self._json(result)
            if path == "/api/accounts/bind-self":
                if body.get("profile_id") and not profiles.get(body["profile_id"]):
                    return self._err("PROFILE_NOT_FOUND", 404)
                unbound_only = body.get("only_if_unbound") is True
                result = accounts.bind_self(body.get("profile_id", 0), only_if_unbound=unbound_only)
                if result.get("ok") and unbound_only and body.get("login_token"):
                    result["login_tab_closed"] = browser.close_binding_tab(body["login_token"])
                return self._json(result)
            if path == "/api/accounts/open-login":
                if db.active_owner():
                    return self._err("WORKSPACE_CHANGED", 409)
                return self._json(browser.open_binding_tab())
            if path == "/api/accounts/logout":
                return self._json(accounts.logout_current(body.get("owner_id")))
            if path == "/api/open-folder":
                import subprocess
                target = db.DATA_DIR
                sub = str(body.get("sub") or "").strip().strip("/\\")
                if sub:
                    cand = os.path.abspath(os.path.join(target, sub))
                    if cand.startswith(target + os.sep) and os.path.isdir(cand):
                        target = cand
                try:
                    if hasattr(os, "startfile"):
                        os.startfile(target)
                    else:
                        subprocess.Popen(["explorer", target] if os.name == "nt"
                                         else ["xdg-open", target])
                    return self._json({"ok": True, "path": target})
                except Exception as e:
                    return self._json({"ok": False, "error": str(e)[:200], "path": target})
            if path.startswith("/api/posts/") and path.endswith("/topic"):
                return self._json(topiclab.save_reference(int(path.split("/")[3]),
                                                          save_to_library=body.get("save_to_library", True) is True))
            if match := re.fullmatch(r"/api/topics/(\d+)/save", path):
                result = topiclab.save(int(match[1]))
                return self._json(result) if result["ok"] else self._err(result["error"], 404)
            if path.startswith("/api/posts/") and path.endswith("/collect-comments"):
                pid = int(path.split("/")[3])
                row = db.one("SELECT p.id,p.batch_id,p.url FROM posts p JOIN batches b ON b.id=p.batch_id "
                             "WHERE p.id=? AND b.owner_account_id=?", (pid, db.active_owner()))
                if not row:
                    return self._err("POST_NOT_FOUND", 404)
                from core import tasks as _tasks
                run = _tasks.enqueue("batch_comments", {"batch_id": row["batch_id"],
                                                        "_queued_account_id": db.active_owner()})
                return self._json({"ok": True, "run": run, "batch_id": row["batch_id"],
                                   "note": "已排队补这条作品的评论，几分钟后在作品弹窗刷新"})
            if path.startswith("/api/posts/") and path.endswith("/comments"):
                pid = int(path.split("/")[3] or 0)
                post = next(iter(workspace_home.workspace_rows(db.active_owner(), pid)), None)
                if not post:
                    return self._json({"ok": False, "error": "NOT_FOUND"})
                if not post["url"]:
                    return self._err("作品没有可读取评论的链接")
                return self._json(media.sample_comments(post["url"], 20, refresh=body.get("refresh") is True))
            if path == "/api/accounts/switch":
                return self._json(accounts.switch_account(body.get("account_id", 0)))
            if path == "/api/accounts/switch-login":
                return self._json(browser.switch_login())
            if path == "/api/hot/search/sync":
                return self._json(hotsearch.sync(int(body.get("limit", 30) or 30)))
            if path.startswith("/api/batches/") and path.endswith("/refresh"):
                return self._json(batches.refresh(int(path.split("/")[3])))
            if (m := re.fullmatch(r"/api/batches/(\d+)/reports/delete", path)):
                owner = db.active_owner()
                if type(body.get("owner_id")) is not int or body["owner_id"] != owner:
                    return self._err("WORKSPACE_CHANGED", 409)
                ids = body.get("report_ids")
                if not isinstance(ids, list) or not ids or any(type(rid) is not int or rid <= 0 for rid in ids):
                    return self._err("INVALID_REPORT_IDS")
                deleted = db.execute_count(
                    "DELETE FROM reports AS r WHERE ref_id=? AND kind IN ('account_batch','batch_insight') "
                    "AND EXISTS (SELECT 1 FROM batches b WHERE b.id=r.ref_id AND b.owner_account_id=?) "
                    "AND " + db.REPORT_OWNER_SQL + "=? AND id IN (SELECT value FROM json_each(?))",
                    (int(m[1]), owner, owner, json.dumps(ids)))
                if deleted:
                    workspace_home.invalidate_summary(owner)
                return self._json({"deleted": deleted})
            if path == "/api/library/cleanup":
                return self._json(batches.cleanup(
                    drop_empty=bool(body.get("drop_empty", True))))
            if path == "/api/library/delete":
                owner = db.active_owner()
                permitted = {r["id"] for r in db.query("SELECT id FROM batches WHERE owner_account_id=?", (owner,))}
                ids = {int(x) for x in (body.get("batch_ids") or []) if str(x).isdigit()}
                batch_ids = ids & permitted
                allowed = {'low_fan','today_hot','video_hot','topic_rank','rising_hot',
                           'high_like_rate','high_follow_rate','music_rank','trend_rank'}
                ids = {int(x) for x in (body.get('task_ids') or []) if str(x).isdigit() and int(x) > 0}
                removed = 0
                for rid in ids:
                    row = db.one("SELECT t.task_key,t.status" + db.TASK_OWNER_JOIN
                                 + " WHERE t.id=? AND " + db.TASK_OWNER_SQL + "=?", (rid, owner))
                    if row and row['task_key'] in allowed and row['status'] in ('done', 'error'):
                        db.execute('DELETE FROM task_runs WHERE id=?', (rid,))
                        removed += 1
                result = batches.purge(batch_ids)
                result['tasks'] = removed
                return self._json(result)
            if path == "/api/library/clear":
                owner = db.active_owner()
                if body.get("account_id") and int(body["account_id"]) != owner:
                    return self._err("ACCOUNT_NOT_FOUND", 404)
                return self._json(batches.clear_account(owner))
            if path.startswith("/api/batches/") and path.endswith("/insight"):
                return self._json(batchinsight.build(
                    int(path.split("/")[3]),
                    body.get("requirements", ""),
                    bool(body.get("use_profile")), synthesize=True,
                    profile_id=collectors.to_int(body.get("profile_id", 0)),
                    product_id=collectors.to_int(body.get("product_id", 0))))
            if match := re.fullmatch(r"/api/task-runs/(\d+)/snapshot-insight", path):
                from core import hot_snapshot
                return self._json(hot_snapshot.analyze(int(match[1]), body))
            if path == "/api/scripts/enhance-requirements":
                owner = db.active_owner()
                if type(body.get("owner_id")) is not int or body["owner_id"] != owner:
                    return self._err("WORKSPACE_CHANGED", 409)
                return self._json(scriptreport.enhance_requirements(body))
            if path == "/api/tasks/run":
                owner = db.active_owner()
                if "owner_id" in body and (type(body["owner_id"]) is not int or body["owner_id"] != owner):
                    return self._err("WORKSPACE_CHANGED", 409)
                if body.get("key") in tasks.RETIRED_TASKS:
                    return self._err("UNKNOWN_TASK", 404)
                with db.task_workspace(owner):
                    params = body.get("params", {})
                    if body.get("key") == "write_by_topic" and self.headers.get("Accept") == "application/x-ndjson":
                        if not isinstance(params, dict):
                            return self._err("INVALID_TASK_PARAMS")
                        return self._stream_script(params)
                    result = tasks.run(body.get("key", ""), body.get("params", {}))
                    if isinstance(result, dict) and result.get("ok") is False:
                        return self._err(result.get("error") or "TASK_FAILED", 400)
                    return self._json(result)
            if path == "/api/tasks/enqueue":
                owner = db.active_owner()
                if "owner_id" in body and (type(body["owner_id"]) is not int or body["owner_id"] != owner):
                    return self._err("WORKSPACE_CHANGED", 409)
                if not isinstance(body.get("params", {}), dict):
                    return self._err("INVALID_TASK_PARAMS")
                tasks.ensure_queue()
                job = tasks.enqueue(body.get("key", ""), body.get("params", {}), owner=owner)
                if isinstance(job, dict) and job.get("ok") is False:
                    return self._err(job.get("error") or "TASK_REJECTED", 400)
                return self._json(job)
            if path == "/api/tasks/retry-collection":
                return self._json(tasks.retry_collection(collectors.to_int(body.get("run_id"))))
            if path == "/api/tasks/retry-copy-batch":
                tasks.ensure_queue()
                return self._json(tasks.retry_copy_batch(collectors.to_int(body.get("run_id"))))
            if path == "/api/collector/login":
                return self._json(browser.launch_login())
            if path == "/api/address-pool/add":
                result = addresspool.add_text(body.get("text", ""))
                result["stats"] = addresspool.stats()
                result["addresses"] = addresspool.list_addresses()
                return self._json(result)
            if path == "/api/address-pool/update":
                return self._json(addresspool.update(body.get("id", 0), body.get("fields") or {}))
            if path == "/api/address-pool/enable":
                return self._json(addresspool.set_enabled(body.get("ids") or [], bool(body.get("enabled"))))
            if path == "/api/address-pool/delete":
                return self._json(addresspool.remove(body.get("ids") or []))
            if path == "/api/address-pool/reset":
                return self._json(addresspool.reset(body.get("ids") or []))
            if path == "/api/address-pool/check":
                return self._json(addresspool.check(body.get("ids") or []))
            if path == "/api/collector/open-url":
                target = str(body.get("url") or "")
                host = urllib.parse.urlparse(target).hostname or ""
                if not (host == "douyin.com" or host.endswith(".douyin.com")):
                    return self._json({"ok": False, "error": "URL_NOT_ALLOWED"})
                return self._json(browser.launch_login(target))
            if path == "/api/collector/ingest":
                return self._json(collectors.ingest_capture(
                    body.get("rows") or [], body.get("comments") or [],
                    source=body.get("source", "cdp"), source_url=body.get("source_url") or "",
                    post_url=body.get("post_url") or "", keyword=body.get("keyword") or "",
                    platform=body.get("platform", "douyin"), account_name=body.get("account_name") or ""))
            if path == "/api/collector/cdp":
                result = browser.collect(
                    mode=body.get("mode", "account_posts"),
                    url=body.get("url", ""), keyword=body.get("keyword", ""),
                    limit=body.get("limit", 30), timeout=body.get("timeout"),
                    headless=body.get("headless"),
                    account_name=body.get("account_name", ""),
                    platform=body.get("platform", "douyin"),
                    do_ingest=body.get("do_ingest", True))
                return self._json(result)
            if path == "/api/settings":
                incoming = body.get("settings", {})
                clean = {k: v for k, v in incoming.items()
                         if k in db.DEFAULTS and not (k in MASKED_SETTING_KEYS and str(v).startswith("*"))}
                if "video_import_url" in clean:
                    value = str(clean["video_import_url"]).strip()
                    if value and not scriptreport.video_import_url(value):
                        return self._err("INVALID_VIDEO_IMPORT_URL")
                    clean["video_import_url"] = value
                db.set_settings(clean)
                return self._json({"settings": masked_settings(), "llm": llm.status(),
                                   "executor": executor.status()})
            if path == "/api/settings/test":
                return self._json(llm.test_connection())
            if path == "/api/executor/test":
                which = (body.get("mode") or "").strip()
                if which == "codex":
                    return self._json(executor.test_codex())
                if which == "llm":
                    return self._json(llm.test_connection())
                return self._json({"ok": True, "detail": "本地规则引擎无需连接测试"})
            if path == "/api/reviews":
                rid = db.insert("reviews", {
                    "platform": body.get("platform", "douyin"),
                    "publish_date": body.get("publish_date", ""),
                    "title": body.get("title", ""), "topic_tag": body.get("topic_tag", ""),
                    "plays": collectors.to_int(body.get("plays", 0)),
                    "likes": collectors.to_int(body.get("likes", 0)),
                    "comments": collectors.to_int(body.get("comments", 0)),
                    "collects": collectors.to_int(body.get("collects", 0)),
                    "shares": collectors.to_int(body.get("shares", 0)),
                    "follows": collectors.to_int(body.get("follows", 0)),
                    "note": body.get("note", ""),
                })
                return self._json({"id": rid})
            if path == "/api/reviews/import":
                rows, fmt = collectors.parse_paste(body.get("text", ""))
                n = 0
                for r in rows:
                    if not r.get("title") and not r.get("plays"):
                        continue
                    db.insert("reviews", {
                        "platform": body.get("platform", "douyin"),
                        "publish_date": str(r.get("publish_at", "")),
                        "title": str(r.get("title", "")),
                        "topic_tag": str(r.get("topic_tag", "")),
                        "plays": r.get("plays", 0), "likes": r.get("likes", 0),
                        "comments": r.get("comments", 0), "collects": r.get("collects", 0),
                        "shares": r.get("shares", 0), "follows": r.get("follows", 0),
                        "note": str(r.get("transcript", ""))[:200],
                    })
                    n += 1
                return self._json({"inserted": n, "format": fmt})
            if path == "/api/topics":
                tid = db.insert("topics", {
                    "title": body.get("title", ""), "angle": body.get("angle", ""),
                    "hook": body.get("hook", ""), "score": body.get("score", 0),
                    "source": "手动新增", "status": "pending", "saved_at": db.now()})
                return self._json({"id": tid})
            if path == "/api/storyboard/probe":
                info, err = storyboard.probe(body.get("path", "").strip().strip('"'))
                return self._json({"info": info, "error": err})
            return self._err("NOT_FOUND: " + path, 404)
        except json.JSONDecodeError:
            return self._err("INVALID_JSON")
        except Exception as e:
            traceback.print_exc()
            return self._err("%s: %s" % (type(e).__name__, e), 500)

    def do_PATCH(self):
        if not self._origin_ok():
            return self._err("CROSS_ORIGIN_BLOCKED", 403)
        return self.dispatch_workspace(self._patch)

    def _patch(self):
        u = urllib.parse.urlparse(self.path)
        try:
            body = self._body()
            parts = u.path.strip("/").split("/")
            if len(parts) >= 3 and parts[1] in db.WORKSPACE_CONTENT_TABLES:
                table, rid = parts[1], parts[2]
                owner = db.active_owner()
                if not db.one("SELECT id FROM %s WHERE id=? AND owner_account_id=?" % table, (rid, owner)):
                    return self._err("NOT_FOUND", 404)
                allowed = {
                    "topics": {"status", "score", "title", "angle", "hook"},
                    "scripts": {"stage", "scheduled_at", "title", "body", "shot_card"},
                    "reviews": {"plays", "likes", "comments", "collects", "shares", "follows",
                                "title", "topic_tag", "publish_date", "platform", "note"},
                }[table]
                data = {k: v for k, v in body.items() if k in allowed}
                if data:
                    if table == "scripts":
                        data["updated_at"] = db.now()
                    db.execute("UPDATE %s SET %s WHERE id=? AND owner_account_id=?" % (
                        table, ",".join("%s=?" % k for k in data)),
                        [*data.values(), rid, owner])
                return self._json({"updated": rid})
            return self._err("NOT_FOUND", 404)
        except Exception as e:
            return self._err("%s: %s" % (type(e).__name__, e), 500)

    def do_DELETE(self):
        if not self._origin_ok():
            return self._err("CROSS_ORIGIN_BLOCKED", 403)
        return self.dispatch_workspace(self._delete)

    def _delete(self):
        u = urllib.parse.urlparse(self.path)
        try:
            parts = u.path.strip("/").split("/")
            if len(parts) == 3 and parts[:2] == ["api", "profiles"]:
                result = profiles.delete(int(parts[2]))
                return self._json(result) if result["ok"] else self._err("PROFILE_NOT_FOUND", 404)
            if len(parts) >= 3 and parts[1] in ("topics", "scripts", "reviews", "accounts", "reports", "batches"):
                table, rid = parts[1], int(parts[2])
                owner = db.active_owner()
                if table == "scripts":
                    if not scriptreport.delete_version(rid):
                        return self._err("NOT_FOUND", 404)
                    workspace_home.invalidate_summary(owner)
                    return self._json({"deleted": rid})
                if table in db.WORKSPACE_CONTENT_TABLES:
                    changed = db.execute_count("DELETE FROM %s WHERE id=? AND owner_account_id=?" % table,
                                               (rid, owner))
                    if changed:
                        workspace_home.invalidate_summary(owner)
                    return self._json({"deleted": rid}) if changed else self._err("NOT_FOUND", 404)
                if table == "accounts":
                    return self._err("ACCOUNT_DELETE_NOT_SUPPORTED", 405)
                if table == "batches":
                    if not db.one("SELECT id FROM batches WHERE id=? AND owner_account_id=?", (rid, db.active_owner())):
                        return self._err("BATCH_NOT_FOUND", 404)
                    return self._json(batches.purge([rid]))
                if table == "reports":
                    row = db.one("SELECT kind FROM reports r WHERE id=? AND " + db.REPORT_OWNER_SQL + "=?",
                                 (rid, owner))
                    if not row:
                        return self._err("REPORT_NOT_FOUND", 404)
                    changed = scriptreport.delete_version(rid, from_report=True) if row["kind"] == "script" else (
                        db.execute_count("DELETE FROM reports AS r WHERE id=? AND " + db.REPORT_OWNER_SQL + "=?", (rid, owner)))
                    if not changed:
                        return self._err("REPORT_NOT_FOUND", 404)
                    workspace_home.invalidate_summary(owner)
                    return self._json({"deleted": rid})
            return self._err("NOT_FOUND", 404)
        except Exception as e:
            return self._err("%s: %s" % (type(e).__name__, e), 500)


def state():
    def c(sql, args=()):
        return db.one(sql, args)["c"]
    owner = db.active_owner()
    post_join = " FROM posts p JOIN batches b ON b.id=p.batch_id WHERE b.owner_account_id=?"
    return {
        "posts": c("SELECT COUNT(*) c" + post_join, (owner,)),
        "accounts": c("SELECT COUNT(*) c FROM accounts"),
        "real_accounts": c("SELECT COUNT(*) c FROM accounts WHERE sec_uid<>''"),
        "self_account_id": owner,
        **{t: c("SELECT COUNT(*) c FROM %s WHERE owner_account_id=?" % t, (owner,))
           for t in db.WORKSPACE_CONTENT_TABLES},
        "reports": c("SELECT COUNT(*) c FROM reports r WHERE " + db.REPORT_OWNER_SQL + "=?", (owner,)),
        "videos": c("SELECT COUNT(*) c FROM videos v JOIN batches b ON b.id=v.batch_id "
                    "WHERE b.owner_account_id=?", (owner,)),
        "shots": c("SELECT COUNT(*) c FROM shots s JOIN videos v ON v.id=s.video_id "
                   "JOIN batches b ON b.id=v.batch_id WHERE b.owner_account_id=?", (owner,)),
        "transcripts": c("SELECT COUNT(*) c" + post_join + " AND p.transcript<>''", (owner,)),
        "queue": tasks.queue_status(),
    }


def _already_serving():
    import urllib.request
    try:
        with urllib.request.urlopen(
                "http://%s:%d/api/bootstrap" % (HOST, PORT), timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def main():
    if BIND_HOST != HOST and not host_auth.enabled():
        print("HOST_MODE_REQUIRED: LCT_BIND_HOST requires LCT_HOST_MODE=1.")
        return 1
    try:
        from core import nightly
        nightly.start()
    except Exception:
        pass
    # Windows consoles default to cp936; force UTF-8 so the banner never kills startup.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    db.init()
    # 9222 经常被别的抖音/TikTok 采集脚本占用，工作台改用 9224。
    if db.get_setting("cdp_port", "") == "9222":
        db.set_settings({"cdp_port": "9224"})
    if host_auth.enabled():
        try:
            ready = host_auth.bootstrap_from_env()
        except ValueError as error:
            print("HOST_MODE: 初始化管理员失败：%s" % error)
            return 1
        if not ready:
            print("HOST_MODE: 还没有宿主账号。请先运行：")
            print("  python tools/host_admin.py create-admin admin")
            print("或设置环境变量 LCT_ADMIN_USER / LCT_ADMIN_PASSWORD 后重启。")
            return 1
        Handler.workspace_resolver = host_auth.resolve
        host_auth.purge_expired_sessions()
    url = "http://%s:%d/" % (HOST, PORT)

    if _already_serving():
        print("=" * 60)
        print("  工作台 is ALREADY RUNNING")
        print("  Open: " + url)
        print("  A second instance was NOT started (port %d in use)." % PORT)
        print("  Close the window that hosts the first instance to stop it.")
        print("=" * 60)
        return 3
    lock_handle = None
    multi_worker = leader.enabled()
    if not multi_worker:
        for _ in range(20):
            lock_handle = instance_lock.acquire()
            if lock_handle is not None:
                break
            time.sleep(0.25)
        if lock_handle is None:
            print("INSTANCE_BUSY: 同一个数据目录已经有一个写实例在运行。")
            print("SQLite + 本机任务队列只允许单写实例；请先关闭另一个工作台进程。")
            return 4
    try:
        server = WorkbenchHTTPServer((BIND_HOST, PORT), Handler)
    except OSError as e:
        instance_lock.release(lock_handle)
        print("PORT_BUSY: cannot bind %s:%d -> %s" % (BIND_HOST, PORT, e))
        print("Another process owns the port. Open " + url + " directly.")
        return 2

    def start_schedulers():
        nonlocal schedulers_started
        if schedulers_started:
            return
        schedulers_started = True
        tasks.start_queue()
        accounts.start_auto_sync()
        backup.start_auto()
        health.start_monitor()
        post_analysis.start()
        batchinsight.start()

    schedulers_started = False
    leader.start(start_schedulers)
    print("=" * 60)
    print("  工作台")
    print("  Open: " + url)
    print("  Data: " + db.DB_PATH)
    print("  Engine: " + ("LLM" if llm.available() else "local rule engine (no API key)"))
    print("  Mode: " + ("host login (admin/editor/viewer)" if host_auth.enabled() else "local, no login"))
    print("  Workers: " + ("multi-worker (leader election)" if multi_worker else "single instance"))
    print("  Keep this window open. Press Ctrl+C to stop.")
    print("=" * 60)
    if os.environ.get("LCT_NO_BROWSER") != "1":
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped by user.")
    finally:
        server.server_close()
        browser.shutdown()
        instance_lock.release(lock_handle)
    return 0


if __name__ == "__main__":
    sys.exit(main())
