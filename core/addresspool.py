"""出口地址池：给抖音采集换出口 IP，降低单 IP 触发风控的概率。

抖音的风控主要盯三件事：同一个出口 IP 的请求频率、请求节奏是否机械化、以及
同一账号在多少 IP 之间跳。原来的采集只有「本机直连 + 固定 20 秒间隔」一条路，
所以连续采集几次就会弹滑块。这一层不改平台协议，只做三件事：

1. 存一批可用的代理地址（HTTP CONNECT / SOCKS5），支持整段粘贴；
2. 每次采集挑一个「最近最少用、没被风控过」的地址，用完报告结果；
3. 某个地址被验证码/403/429 拦下就冷却它，指数退避，冷却期不参与轮换。

地址池默认关闭（settings.pool_enabled=0），关着的时候采集逻辑与以前完全一致。
"""
import base64
import http.client
import random
import re
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit

from . import db

PROTOCOLS = ("http", "socks5")
STRATEGIES = ("smart", "round_robin", "random")
MAX_COOLDOWN = 3600
DEFAULT_COOL = 300
PROBE_TARGET = ("www.douyin.com", 443)
# 一次最多收多少地址：一万行那种误粘贴会直接把列表撑爆
MAX_ADDRESSES = 2000
# 并发分片数上限（真正能开几台浏览器还要看内存，见 crawl_fleet.capacity）
MAX_CONCURRENCY = 16

_BUSY = {}
_BUSY_LOCK = threading.RLock()
_RR = {"cursor": 0}


# ---------------------------------------------------------------- 解析

def _clean_line(line):
    text = str(line or "").strip()
    if not text or text.startswith("#") or text.startswith("//"):
        return ""
    # 行尾注释：`1.2.3.4:8080  # 快代理`
    text = re.split(r"\s+#", text, maxsplit=1)[0].strip()
    return text


def parse_line(line):
    """一行 -> 一条地址；空行/注释返回 None；格式不对抛 ValueError。"""
    text = _clean_line(line)
    if not text:
        return None
    protocol, rest = "http", text
    m = re.match(r"^([A-Za-z][A-Za-z0-9+.\-]*)://(.*)$", text)
    if m:
        scheme = m.group(1).lower()
        if scheme in ("http", "https"):
            protocol = "http"
        elif scheme in ("socks5", "socks5h", "socks"):
            protocol = "socks5"
        else:
            raise ValueError("不支持的协议 %s（只支持 http / socks5）" % scheme)
        rest = m.group(2)
    username = password = ""
    if "@" in rest:
        credential, rest = rest.rsplit("@", 1)
        if ":" in credential:
            username, password = credential.split(":", 1)
        else:
            username = credential
    rest = rest.split("/")[0].strip()
    parts = [p for p in re.split(r"[\s,:]+", rest) if p]
    if len(parts) == 2:
        host, port = parts
    elif len(parts) == 4:
        # 国内代理商常见格式：ip:port:user:pass
        host, port, username, password = parts
    elif len(parts) == 3:
        host, port, username = parts
    else:
        raise ValueError("认不出格式，例：1.2.3.4:8080 或 user:pass@1.2.3.4:8080")
    if host.startswith("["):
        raise ValueError("暂不支持 IPv6 地址")
    if not re.fullmatch(r"[A-Za-z0-9.\-]{3,253}", host):
        raise ValueError("主机名不合法：%s" % host)
    try:
        port = int(port)
    except (TypeError, ValueError):
        raise ValueError("端口不是数字：%s" % port)
    if not 0 < port < 65536:
        raise ValueError("端口超出范围：%d" % port)
    return {"protocol": protocol, "host": host, "port": port,
            "username": username.strip(), "password": password.strip(),
            # 同一台网关常常挂多个账号，标签里带上用户名才分得清
            "label": "%s://%s:%d%s" % (protocol, host, port,
                                       (" · " + username.strip()) if username.strip() else "")}


def parse_text(text):
    """整段粘贴 -> (entries, errors)。errors 带行号，便于界面指出是哪行写错。"""
    entries, errors = [], []
    for index, line in enumerate(str(text or "").splitlines(), 1):
        try:
            entry = parse_line(line)
        except ValueError as exc:
            errors.append({"line": index, "text": line.strip()[:120], "error": str(exc)})
            continue
        if entry:
            entries.append(entry)
    return entries, errors


def _identity(entry):
    return "%s|%s|%d|%s" % (entry["protocol"], entry["host"],
                            int(entry["port"]), entry.get("username") or "")


# ---------------------------------------------------------------- 写入

def add_text(text):
    entries, errors = parse_text(text)
    existing = {_identity(row) for row in db.query("SELECT * FROM addresses")}
    added, skipped = [], []
    for entry in entries:
        if len(existing) >= MAX_ADDRESSES:
            errors.append({"line": 0, "text": entry["label"],
                           "error": "地址池最多 %d 个，先删掉一些再添加" % MAX_ADDRESSES})
            break
        key = _identity(entry)
        if key in existing:
            skipped.append(entry["label"])
            continue
        existing.add(key)
        values = dict(entry)
        values.update(enabled=1, weight=1, state="ready", cooldown_until=0,
                      fails=0, risk_hits=0, ok_count=0, fail_count=0,
                      latency_ms=0, exit_ip="", last_used_at="", last_error="",
                      updated_at=db.now())
        rid = db.insert("addresses", values)
        added.append(dict(values, id=rid))
    return {"ok": bool(added) or not errors, "added": added, "added_count": len(added),
            "skipped": skipped, "errors": errors}


def update(address_id, fields):
    allowed = {"label", "enabled", "weight", "note", "state", "cooldown_until",
               "fails", "risk_hits", "last_error", "username", "password"}
    data = {k: v for k, v in (fields or {}).items() if k in allowed}
    if not data:
        return {"ok": False, "error": "NO_FIELDS"}
    data["updated_at"] = db.now()
    db.execute("UPDATE addresses SET %s WHERE id=?" % ",".join(k + "=?" for k in data),
               [data[k] for k in data] + [int(address_id)])
    return {"ok": True, "id": int(address_id)}


def set_enabled(ids, enabled):
    ids = [int(i) for i in (ids or [])]
    if not ids:
        return {"ok": False, "error": "NO_IDS"}
    for rid in ids:
        state = "ready" if enabled else "disabled"
        db.execute("UPDATE addresses SET enabled=?,state=?,cooldown_until=0,updated_at=? WHERE id=?",
                   (1 if enabled else 0, state, db.now(), rid))
    return {"ok": True, "updated": len(ids), "enabled": bool(enabled)}


def remove(ids):
    ids = [int(i) for i in (ids or []) if str(i).strip()]
    if not ids:
        return {"ok": False, "error": "NO_IDS"}
    for rid in ids:
        db.execute("DELETE FROM addresses WHERE id=?", (rid,))
    return {"ok": True, "deleted": len(ids)}


def reset(ids=None):
    """手动解除冷却 / 复活被判定失败的地址。"""
    ids = [int(i) for i in (ids or []) if str(i).strip()]
    base = ("UPDATE addresses SET cooldown_until=0,fails=0,risk_hits=0,last_error='',"
            "state=CASE WHEN enabled=1 THEN 'ready' ELSE 'disabled' END,updated_at=?")
    if ids:
        db.execute(base + " WHERE id IN (%s)" % ",".join("?" for _ in ids), [db.now()] + ids)
    else:
        db.execute(base, (db.now(),))
    return {"ok": True, "reset": len(ids) if ids else "all"}


# ---------------------------------------------------------------- 读取

def _config():
    try:
        concurrency = max(1, min(int(db.get_setting("pool_concurrency", "2") or 2), MAX_CONCURRENCY))
    except ValueError:
        concurrency = 2
    try:
        gap = max(0.0, float(db.get_setting("pool_gap_sec", "6") or 6))
    except ValueError:
        gap = 6.0
    try:
        cool = max(30, min(int(db.get_setting("pool_cool_sec", "300") or 300), MAX_COOLDOWN))
    except ValueError:
        cool = DEFAULT_COOL
    try:
        max_fails = max(1, min(int(db.get_setting("pool_max_fails", "4") or 4), 20))
    except ValueError:
        max_fails = 4
    strategy = db.get_setting("pool_strategy", "smart") or "smart"
    if strategy not in STRATEGIES:
        strategy = "smart"
    return {"enabled": db.get_setting("pool_enabled", "0") == "1",
            "concurrency": concurrency, "gap": gap, "cool": cool,
            "max_fails": max_fails, "strategy": strategy}


def enabled():
    return _config()["enabled"]


def _state_of(row, now=None):
    """把存库状态和当前时间合成界面/挑选要用的状态。"""
    now = now or time.time()
    if not int(row.get("enabled") or 0):
        return "disabled"
    state = row.get("state") or "ready"
    if state == "cooling" and float(row.get("cooldown_until") or 0) <= now:
        return "ready"
    if state == "disabled":
        return "ready"
    return state


def _refresh(rows):
    """冷却到期自动恢复；返回新状态，不为了「看起来对」而写库。"""
    now = time.time()
    changed = []
    for row in rows:
        stored = row.get("state") or "ready"
        current = _state_of(row, now)
        if stored != current:
            changed.append((current, 0 if current == "ready" else row.get("cooldown_until"), row["id"]))
        row["state"] = current
    for state, until, rid in changed:
        db.execute("UPDATE addresses SET state=?,cooldown_until=? WHERE id=?",
                   (state, until, rid))
    return rows


def _server(row):
    return "%s://%s:%d" % (row.get("protocol") or "http", row["host"], int(row["port"]))


def describe(row, mask=True):
    now = time.time()
    state = row.get("state") or "ready"
    cooling = max(0, int((float(row.get("cooldown_until") or 0) - now)))
    ok, fail = int(row.get("ok_count") or 0), int(row.get("fail_count") or 0)
    out = {
        "id": row["id"], "label": row.get("label") or _server(row),
        "protocol": row.get("protocol") or "http", "host": row["host"], "port": int(row["port"]),
        "server": _server(row), "username": row.get("username") or "",
        "has_password": bool(row.get("password")),
        "password": "***" if mask and row.get("password") else "",
        "enabled": bool(int(row.get("enabled") or 0)), "weight": int(row.get("weight") or 1),
        "note": row.get("note") or "", "state": state,
        "cooling_seconds": cooling, "fails": int(row.get("fails") or 0),
        "risk_hits": int(row.get("risk_hits") or 0), "ok_count": ok, "fail_count": fail,
        "success_rate": round(ok / (ok + fail), 3) if (ok + fail) else None,
        "latency_ms": int(row.get("latency_ms") or 0), "exit_ip": row.get("exit_ip") or "",
        "last_used_at": row.get("last_used_at") or "", "last_error": row.get("last_error") or "",
        "busy": _busy(row["id"]) > 0,
    }
    return out


def list_addresses(mask=True):
    rows = _refresh(db.query("SELECT * FROM addresses ORDER BY id"))
    return [describe(row, mask) for row in rows]


def stats():
    rows = _refresh(db.query("SELECT * FROM addresses"))
    counts = {"total": len(rows), "ready": 0, "cooling": 0, "dead": 0, "disabled": 0}
    for row in rows:
        counts[row["state"]] = counts.get(row["state"], 0) + 1
    config = _config()
    counts["usable"] = counts["ready"]
    counts["workers"] = min(config["concurrency"], counts["ready"]) if config["enabled"] else 0
    return {"counts": counts, "config": config}


def runtime():
    """采集层要的几个数：开没开、并发多少、每个地址之间留多久。

    这里改的是副本：stats() 的结果会被界面缓存，不能顺手改掉它的可用数。
    """
    data = stats()
    counts = dict(data["counts"])
    counts["usable"] = sum(1 for item in list_addresses()
                           if item["state"] == "ready" and not item["busy"])
    return {"counts": counts, "config": data["config"]}


# ---------------------------------------------------------------- 轮换

def _busy(address_id):
    with _BUSY_LOCK:
        return _BUSY.get(int(address_id), 0)


def _mark_busy(address_id, delta):
    with _BUSY_LOCK:
        current = _BUSY.get(int(address_id), 0) + delta
        if current <= 0:
            _BUSY.pop(int(address_id), None)
        else:
            _BUSY[int(address_id)] = current
        return current


def pick(exclude=(), strategy=""):
    """挑一个可用地址；挑不到返回 None。

    exclude 里的 id 本次不参与（重试用）。选和占位在同一把锁里完成——否则两个并发
    分片可能同时看到「这个地址没人用」，然后一起拿走它，其中一个必然撞 COLLECT_BUSY。
    """
    config = _config()
    strategy = strategy or config["strategy"]
    skip = {int(i) for i in (exclude or []) if str(i).strip()}
    with _BUSY_LOCK:
        rows = _refresh(db.query("SELECT * FROM addresses ORDER BY id"))
        pool = [row for row in rows if row["state"] == "ready" and row["id"] not in skip
                and _busy(row["id"]) == 0]
        if not pool:
            return None
        if strategy == "random":
            chosen = random.choice(pool)
        elif strategy == "round_robin":
            ids = [row["id"] for row in pool]
            cursor = _RR["cursor"] % len(ids)
            _RR["cursor"] += 1
            chosen = next(row for row in pool if row["id"] == ids[cursor])
        else:
            # smart：先没有风控记录的，再失败少的，再最久没用的；权重高的稍微靠前
            pool.sort(key=lambda row: (
                int(row.get("risk_hits") or 0),
                int(row.get("fails") or 0),
                -(int(row.get("weight") or 1)),
                row.get("last_used_at") or "",
            ))
            chosen = pool[0]
        _mark_busy(chosen["id"], 1)
    db.execute("UPDATE addresses SET last_used_at=? WHERE id=?", (db.now(), chosen["id"]))
    return describe(chosen, mask=False)


def acquire(address_id):
    _mark_busy(address_id, 1)


def release(address_id):
    if address_id:
        _mark_busy(address_id, -1)


def report(address_id, ok=False, risk=False, error="", latency_ms=0):
    """把一次采集结果回写到地址：成功加分，被拦就冷却，连续失败就下线。"""
    if not address_id:
        return {"ok": False, "error": "NO_ADDRESS"}
    row = db.one("SELECT * FROM addresses WHERE id=?", (int(address_id),))
    if not row:
        return {"ok": False, "error": "ADDRESS_NOT_FOUND"}
    config = _config()
    now = time.time()
    values = {"last_used_at": db.now(), "updated_at": db.now()}
    if latency_ms:
        values["latency_ms"] = int(latency_ms)
    if ok:
        values.update(ok_count=int(row.get("ok_count") or 0) + 1, fails=0, risk_hits=0,
                      last_error="", state="ready" if int(row.get("enabled") or 0) else "disabled",
                      cooldown_until=0)
    elif risk:
        risk_hits = int(row.get("risk_hits") or 0) + 1
        wait = min(config["cool"] * (2 ** min(risk_hits - 1, 3)), MAX_COOLDOWN)
        values.update(fail_count=int(row.get("fail_count") or 0) + 1,
                      fails=int(row.get("fails") or 0) + 1, risk_hits=risk_hits,
                      state="cooling", cooldown_until=now + wait,
                      last_error=(error or "触发风控")[:200])
    else:
        fails = int(row.get("fails") or 0) + 1
        values.update(fail_count=int(row.get("fail_count") or 0) + 1, fails=fails,
                      last_error=(error or "采集失败")[:200])
        if fails >= config["max_fails"]:
            values.update(state="dead", cooldown_until=0)
        else:
            values.update(state="cooling", cooldown_until=now + min(60 * fails, 600))
    db.execute("UPDATE addresses SET %s WHERE id=?" % ",".join(k + "=?" for k in values),
               [values[k] for k in values] + [int(address_id)])
    return {"ok": True, "state": values.get("state") or row.get("state")}


# ---------------------------------------------------------------- 连通性检测

def _basic(username, password):
    raw = ("%s:%s" % (username or "", password or "")).encode("utf-8")
    return "Basic " + base64.b64encode(raw).decode("ascii")


def _probe_http(host, port, username, password, timeout):
    sock = socket.create_connection((host, port), timeout=timeout)
    try:
        lines = ["CONNECT %s:%d HTTP/1.1" % PROBE_TARGET,
                 "Host: %s:%d" % PROBE_TARGET]
        if username:
            lines.append("Proxy-Authorization: " + _basic(username, password))
        lines.append("")
        lines.append("")
        sock.sendall("\r\n".join(lines).encode("latin-1"))
        head = b""
        while b"\r\n\r\n" not in head and len(head) < 4096:
            chunk = sock.recv(512)
            if not chunk:
                break
            head += chunk
        first = head.split(b"\r\n", 1)[0].decode("latin-1", "replace")
        match = re.match(r"HTTP/\d(?:\.\d)?\s+(\d{3})", first)
        if not match:
            raise ValueError("代理没有返回 HTTP 状态：%s" % first[:80])
        code = int(match.group(1))
        if code == 407:
            raise PermissionError("代理要求认证（407），请填用户名密码")
        if code != 200:
            raise PermissionError("代理拒绝 CONNECT（%d）" % code)
        return True
    finally:
        try:
            sock.close()
        except OSError:
            pass


def _probe_socks5(host, port, username, password, timeout):
    sock = socket.create_connection((host, port), timeout=timeout)

    def recv_exact(size):
        data = b""
        while len(data) < size:
            chunk = sock.recv(size - len(data))
            if not chunk:
                raise ValueError("SOCKS5 连接被对端关闭")
            data += chunk
        return data

    try:
        methods = b"\x00\x02" if username else b"\x00"
        sock.sendall(b"\x05" + bytes([len(methods)]) + methods)
        reply = recv_exact(2)
        if reply[0] != 5:
            raise ValueError("不是 SOCKS5 代理（版本 %d）" % reply[0])
        if reply[1] == 0xFF:
            raise PermissionError("代理不接受可用的认证方式")
        if reply[1] == 0x02:
            if not username:
                raise PermissionError("代理要求用户名密码")
            user = (username or "").encode("utf-8")
            pwd = (password or "").encode("utf-8")
            sock.sendall(b"\x01" + bytes([len(user)]) + user + bytes([len(pwd)]) + pwd)
            auth = recv_exact(2)
            if auth[1] != 0:
                raise PermissionError("代理认证失败")
        target = PROBE_TARGET[0].encode("ascii")
        sock.sendall(b"\x05\x01\x00\x03" + bytes([len(target)]) + target
                     + PROBE_TARGET[1].to_bytes(2, "big"))
        head = recv_exact(4)
        if head[1] != 0:
            raise PermissionError("SOCKS5 连接被拒绝（code=%d）" % head[1])
        return True
    finally:
        try:
            sock.close()
        except OSError:
            pass


def _exit_ip(host, port, username, password, timeout):
    """可选：通过这个代理探一下出口 IP（失败不影响可用性判定）。

    注意必须走代理的 CONNECT 隧道；直连目标站只会测到本机 IP，等于自己骗自己。
    """
    headers = {}
    if username:
        headers["Proxy-Authorization"] = _basic(username, password)
    for candidate in ("https://api.ipify.org/", "https://myip.ipip.net/",
                      "http://ip-api.com/line/?fields=query"):
        parsed = urlsplit(candidate)
        conn = None
        try:
            if parsed.scheme == "https":
                conn = http.client.HTTPSConnection(host, port, timeout=timeout,
                                                   context=ssl._create_unverified_context())
                conn.set_tunnel(parsed.hostname, 443, headers=headers)
            else:
                conn = http.client.HTTPConnection(host, port, timeout=timeout)
                conn.set_tunnel(parsed.hostname, 80, headers=headers)
            path = parsed.path or "/"
            if parsed.query:
                path += "?" + parsed.query
            conn.request("GET", path, headers={"Host": parsed.hostname,
                                               "User-Agent": "workbench/1.0"})
            body = conn.getresponse().read(400).decode("utf-8", "replace")
        except Exception:
            continue
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        found = re.search(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", body)
        if found:
            return found.group(1)
    return ""


def check(ids=None, timeout=None):
    """逐个测连通性。返回明细；不动风控冷却（连通 ≠ 账号可用）。

    地址池可能有几百个地址，所以：并发 20 路、地址多时把单次超时压到 5 秒，
    整批检测不会拖成十几分钟（Windows 上连不通的地址一次就要等 2 秒左右）。
    """
    from concurrent.futures import ThreadPoolExecutor

    rows = db.query("SELECT * FROM addresses ORDER BY id")
    wanted = {int(i) for i in (ids or []) if str(i).strip()}
    rows = [row for row in rows if not wanted or row["id"] in wanted]
    if not rows:
        return {"ok": False, "checked": 0, "results": []}
    timeout = float(timeout or (8 if len(rows) <= 20 else 5))

    def probe(row):
        started = time.time()
        entry = {"id": row["id"], "label": row.get("label") or _server(row)}
        try:
            if (row.get("protocol") or "http") == "socks5":
                _probe_socks5(row["host"], int(row["port"]), row.get("username") or "",
                              row.get("password") or "", timeout)
            else:
                _probe_http(row["host"], int(row["port"]), row.get("username") or "",
                            row.get("password") or "", timeout)
            latency = int((time.time() - started) * 1000)
            ip = _exit_ip(row["host"], int(row["port"]), row.get("username") or "",
                          row.get("password") or "", min(3, timeout))
            db.execute("UPDATE addresses SET latency_ms=?,state=CASE WHEN enabled=1 THEN 'ready' "
                       "ELSE 'disabled' END,fails=0,exit_ip=?,last_error='',updated_at=? WHERE id=?",
                       (latency, ip, db.now(), row["id"]))
            entry.update(ok=True, latency_ms=latency, exit_ip=ip, state="ready")
        except Exception as exc:
            latency = int((time.time() - started) * 1000)
            message = "%s: %s" % (type(exc).__name__, str(exc)[:160])
            # 连 CONNECT 都建不起来的地址，先冷却一小会儿再参与轮换，
            # 免得每个分片都拿它去试一次；手动「重置冷却」可以立刻恢复。
            db.execute("UPDATE addresses SET latency_ms=?,last_error=?,fails=fails+1,"
                       "state=CASE WHEN enabled=1 AND state<>'dead' THEN 'cooling' ELSE state END,"
                       "cooldown_until=CASE WHEN enabled=1 AND state<>'dead' THEN ? ELSE cooldown_until END,"
                       "updated_at=? WHERE id=?",
                       (latency, message, time.time() + 120, db.now(), row["id"]))
            entry.update(ok=False, latency_ms=latency, error=message, state="cooling")
        finally:
            db.close_connection()   # 线程池线程用完就走，别占着库文件
        return entry

    with ThreadPoolExecutor(max_workers=min(20, len(rows))) as pool:
        results = list(pool.map(probe, rows))
    return {"ok": all(item["ok"] for item in results) if results else False,
            "checked": len(results), "results": results}


def browser_config(address):
    """采集器要的代理参数；本机直连返回 None。"""
    if not address:
        return None
    return {"server": _server(address),
            "username": address.get("username") or "",
            "password": address.get("password") or ""}


def summary_text():
    """喂给任务结果和界面的一句话状态。"""
    data = runtime()
    counts = data["counts"]
    if not data["config"]["enabled"]:
        return "地址池未启用（本机直连）"
    return "地址池 %d 个地址，可用 %d、冷却 %d、下线 %d；并发 %d" % (
        counts["total"], counts["usable"], counts["cooling"], counts["dead"],
        data["config"]["concurrency"])
