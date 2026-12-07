"""中转站（第三方数据 API）接入。

只补浏览器拿不到的东西，其余仍走现有采集：
  1. **全补播放量**：每条入库视频按 aweme_id 查一次中转站，把播放量写回去；
  2. **被拦截时兜底**：浏览器搜索返回空/被风控时，用中转站的搜索接口整批取一次。

两层保护（2026-11-20 加）：
  - **缓存**：同一条视频在 TTL 内只查一次，避免重复计费（默认 7 天）；
  - **熔断**：连续失败 N 次后停止调用一段时间（默认 5 次 / 300 秒），防止把账单和
    时间浪费在一个已经挂掉的服务上；冷却结束后放一次试探调用，成功即恢复。

换供应商只改配置，不改代码。
"""

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import db

CFG_KEYS = {
    "relay_enabled": "1",
    "relay_search_fallback": "1",
    "relay_base": "",
    "relay_key": "",
    "relay_auth_header": "Authorization",
    "relay_auth_format": "Bearer {key}",
    "relay_detail_path": "/api/v1/douyin/app/v3/fetch_one_video?aweme_id={id}",
    "relay_search_path": "",
    "relay_plays_path": "data.statistics.play_count",
    "relay_timeout": "8",
    # 缓存与熔断
    "relay_cache_ttl_hours": "168",
    "relay_breaker_fails": "5",
    "relay_breaker_seconds": "300",
}

_BLOCKED = {"TOO_FREQUENT", "CAPTCHA_REQUIRED", "RISK_RESPONSE", "LOGIN_REQUIRED",
            "COLLECT_BUSY", "DEVTOOLS_NOT_READY", "COLLECTOR_TIMEOUT"}

_BREAKER_LOCK = threading.Lock()
_BREAKER = {"fails": 0, "open_until": 0.0, "last_error": ""}


def _cfg():
    placeholders = ",".join("?" for key in CFG_KEYS)
    saved = {row["key"]: row["value"] for row in db.query(
        "SELECT key,value FROM settings WHERE key IN (" + placeholders + ")", tuple(CFG_KEYS))}
    return {key: (saved.get(key) or default).strip() for key, default in CFG_KEYS.items()}


def _int(cfg, key, fallback):
    try:
        return int(float(cfg.get(key) or fallback))
    except (TypeError, ValueError):
        return fallback


def enabled():
    cfg = _cfg()
    return cfg["relay_enabled"] == "1" and bool(cfg["relay_base"]) and bool(cfg["relay_key"])


def plays_enabled():
    from . import tikhub_search

    return enabled() or tikhub_search.enabled()


# ----------------------------------------------------------------- 熔断

def breaker_state(now=None):
    now = now or time.time()
    with _BREAKER_LOCK:
        open_until = _BREAKER["open_until"]
        return {"open": open_until > now, "open_until": open_until,
                "fails": _BREAKER["fails"], "last_error": _BREAKER["last_error"],
                "retry_in": max(0, int(open_until - now))}


def _breaker_ok():
    with _BREAKER_LOCK:
        _BREAKER["fails"] = 0
        _BREAKER["open_until"] = 0.0
        _BREAKER["last_error"] = ""


def _breaker_fail(error, cfg):
    """连续失败到阈值就跳闸；跳闸后这段时间不再调用。"""
    limit = max(1, _int(cfg, "relay_breaker_fails", 5))
    seconds = max(10, _int(cfg, "relay_breaker_seconds", 300))
    with _BREAKER_LOCK:
        _BREAKER["fails"] += 1
        _BREAKER["last_error"] = str(error)[:120]
        if _BREAKER["fails"] >= limit:
            _BREAKER["open_until"] = time.time() + seconds
            _BREAKER["fails"] = 0


def reset_breaker():
    _breaker_ok()
    return breaker_state()


# ----------------------------------------------------------------- 缓存

def cache_get(video_id, platform="douyin"):
    """命中且未过期就返回播放量，否则 None。"""
    cfg = _cfg()
    ttl = max(1, _int(cfg, "relay_cache_ttl_hours", 168)) * 3600
    row = db.one("SELECT plays, fetched_at FROM plays_cache WHERE platform=? AND aweme_id=?",
                 (platform, str(video_id)))
    if not row:
        return None
    try:
        fetched = float(row["fetched_at"] or 0)
    except (TypeError, ValueError):
        return None
    if time.time() - fetched > ttl:
        return None
    return int(row["plays"] or 0) or None


def cache_put(video_id, plays, platform="douyin", source=""):
    db.execute(
        "INSERT INTO plays_cache(platform, aweme_id, plays, fetched_at, source) VALUES(?,?,?,?,?) "
        "ON CONFLICT(platform, aweme_id) DO UPDATE SET plays=excluded.plays, "
        "fetched_at=excluded.fetched_at, source=excluded.source",
        (platform, str(video_id), int(plays or 0), str(time.time()), source or "relay"))


# ----------------------------------------------------------------- 请求

def _headers(cfg):
    if not cfg["relay_key"]:
        return {}
    value = cfg["relay_auth_format"].replace("{key}", cfg["relay_key"])
    return {cfg["relay_auth_header"] or "Authorization": value}


def _tikhub_price():
    """TikHub 单次成本（人民币）。默认 $0.001 × 7.2，可在连接设置里改。"""
    try:
        return float(db.get_setting("tikhub_price_per_call", "0.0072") or 0.0072)
    except ValueError:
        return 0.0072


def _tikhub_response_ids(payload):
    if not isinstance(payload, dict):
        return {}
    data = payload.get("data")
    return {"upstream_request_id": payload.get("request_id"),
            "upstream_task_id": payload.get("task_id") or (data.get("task_id") if isinstance(data, dict) else None)}


def _request(cfg, path, timeout=None, body=None):
    from urllib.parse import urlsplit
    from . import trace, usage
    usage.record("data:tikhub", calls=1, units=1,
                     cost=_tikhub_price())
    url = cfg["relay_base"].rstrip("/") + path
    headers = {"User-Agent": "media-workbench/1.0", **_headers(cfg)}
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, headers=headers,
                                 data=json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None)
    try:
        route = urlsplit(path).path
        operation = route if route.startswith("/api/v1/douyin/") and re.fullmatch(r"[a-zA-Z0-9_/]+", route) else "读取抖音数据"
        is_tikhub = urlsplit(url).hostname in {"api.tikhub.io", "api.tikhub.dev"}
        provider = "TikHub" if is_tikhub else "数据中转站"
        response_ids = _tikhub_response_ids if is_tikhub else trace.envelope_ids
        with trace.http(provider, operation, req, timeout=timeout or float(cfg["relay_timeout"] or 8),
                        error_ids=response_ids) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
            trace.record_response_ids(response_ids(payload))
            return payload, ""
    except urllib.error.HTTPError as exc:
        return None, "HTTP_%d" % exc.code
    except ValueError:
        return None, "返回不是 JSON"
    except Exception as exc:  # 网络/鉴权/超时统一当失败，调用方决定是否降级
        return None, str(exc)[:160]


def _dig(data, path):
    """按 a.b.c 取字段，路径里可以带 [0] 这种下标。"""
    cur = data
    for part in [p for p in (path or "").split(".") if p]:
        match = re.match(r"^([^\[]+)(?:\[(\d+)\])?$", part)
        if not match:
            return None
        key, index = match.group(1), match.group(2)
        if isinstance(cur, dict):
            cur = cur.get(key)
        else:
            return None
        if index is not None:
            if isinstance(cur, list) and int(index) < len(cur):
                cur = cur[int(index)]
            else:
                return None
    return cur


def aweme_id(url):
    match = re.search(r"/(?:video|note)/(\d{6,})", url or "")
    return match.group(1) if match else ""


def plays_for(video_id, use_cache=True):
    """查一条视频的播放量：缓存 → 熔断 → 接口。返回 (值, 错误)。"""
    cfg = _cfg()
    if not (cfg["relay_enabled"] == "1" and cfg["relay_base"]):
        return None, "RELAY_DISABLED"
    if use_cache:
        cached = cache_get(video_id)
        if cached:
            return cached, ""
    if breaker_state()["open"]:
        return None, "BREAKER_OPEN"
    path = cfg["relay_detail_path"].replace("{id}", urllib.parse.quote(str(video_id)))
    data, error = _request(cfg, path)
    if error:
        _breaker_fail(error, cfg)
        return None, error
    value = _dig(data, cfg["relay_plays_path"])
    try:
        value = int(float(value))
    except (TypeError, ValueError):
        _breaker_fail("NO_PLAY_FIELD", cfg)
        return None, "NO_PLAY_FIELD"
    if value <= 0:
        return None, "ZERO"
    _breaker_ok()
    cache_put(video_id, value)   # 抓到就存，下次同一条视频不再花钱
    return value, ""


def fill_batch_plays(batch_id, limit=0):
    """给一个批次里缺播放量的视频补播放量，返回统计（含缓存命中/熔断次数）。"""
    from . import tikhub_search

    cfg = _cfg()
    tikhub = tikhub_search.enabled()
    if not (tikhub or (cfg["relay_enabled"] == "1" and cfg["relay_base"])):
        return {"ok": False, "error": "RELAY_DISABLED", "queried": 0, "updated": 0}
    rows = db.query(
        "SELECT p.id,p.url FROM posts p JOIN batches b ON b.id=p.batch_id WHERE b.id=? AND b.owner_account_id=? "
        "AND p.platform='douyin' AND COALESCE(p.plays,0)<=0 ORDER BY p.id", (int(batch_id), db.active_owner()))
    if limit:
        rows = rows[:int(limit)]
    if tikhub:
        return _fill_tikhub_plays(rows, cfg, tikhub_search.play_counts)
    updated = failed = cached = blocked = 0
    errors = []
    for row in rows:
        vid = aweme_id(row["url"])
        if not vid:
            continue
        value = cache_get(vid)
        if value:
            db.execute("UPDATE posts SET plays=? WHERE id=?", (value, row["id"]))
            cached += 1
            updated += 1
            continue
        value, error = plays_for(vid, use_cache=False)
        if value:
            db.execute("UPDATE posts SET plays=? WHERE id=?", (value, row["id"]))
            updated += 1
            continue
        if error == "BREAKER_OPEN":
            blocked += 1
            break          # 熔断中就别继续打接口了
        failed += 1
        if error and error not in errors and len(errors) < 3:
            errors.append(error)
    return {"ok": True, "queried": len(rows), "updated": updated, "cached": cached,
            "failed": failed, "breaker_skipped": blocked, "errors": errors,
            "breaker": breaker_state()}


def _fill_tikhub_plays(rows, cfg, lookup):
    missing, updated, cached = {}, 0, 0
    for row in rows:
        video_id = aweme_id(row["url"])
        if not video_id:
            continue
        value = cache_get(video_id)
        if value:
            updated += db.execute_count("UPDATE posts SET plays=? WHERE id=? AND COALESCE(plays,0)<=0", (value, row["id"]))
            cached += 1
        else:
            missing.setdefault(video_id, []).append(row["id"])
    ids = list(missing)
    errors, blocked = [], 0
    for offset in range(0, len(ids), 2):
        if breaker_state()["open"]:
            blocked = sum(len(missing[video_id]) for video_id in ids[offset:])
            break
        counts, error = lookup(ids[offset:offset + 2])
        if error:
            _breaker_fail(error, cfg)
            if error not in errors and len(errors) < 3:
                errors.append(error)
            if error in ("HTTP_401", "HTTP_402", "HTTP_403", "HTTP_429"):
                blocked = sum(len(missing[video_id]) for video_id in ids[offset + 2:])
                break
            continue
        _breaker_ok()
        for video_id, value in counts.items():
            cache_put(video_id, value)
            for post_id in missing[video_id]:
                updated += db.execute_count("UPDATE posts SET plays=? WHERE id=? AND COALESCE(plays,0)<=0", (value, post_id))
    return {"ok": True, "queried": len(rows), "updated": updated, "cached": cached,
            "failed": len(rows) - updated - blocked, "breaker_skipped": blocked, "errors": errors,
            "breaker": breaker_state()}


def _row_from_item(item, cfg):
    """把中转站返回的一条数据映射成采集器认识的形状（中文列名，走 normalize_row）。"""
    stats = item.get("statistics") or {}
    vid = (item.get("aweme_id") or item.get(cfg.get("relay_id_field") or "aweme_id")
           or item.get("item_id") or "")
    if not vid:
        return None
    url = item.get("share_url") or item.get("share_info", {}).get("share_url") or ""
    if not url:
        url = "https://www.douyin.com/video/%s" % vid
    created = item.get("create_time")
    publish = ""
    if isinstance(created, (int, float)) and created > 0:
        publish = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(created))
    author = item.get("author") or {}
    return {
        "链接": url,
        "标题": (item.get("desc") or "")[:200],
        "点赞数": stats.get("digg_count"),
        "评论数": stats.get("comment_count"),
        "收藏数": stats.get("collect_count"),
        "分享数": stats.get("share_count"),
        "播放量": stats.get("play_count"),
        "时长": ((item.get("video") or {}).get("duration") or 0) / 1000,
        "发布时间": publish,
        "作者": author.get("nickname") or "",
        "平台": "douyin",
    }


def search(keyword, limit=50):
    """用中转站的搜索接口拿一批作品；没配置搜索路径就返回空。"""
    cfg = _cfg()
    if not (cfg["relay_enabled"] == "1" and cfg["relay_base"] and cfg["relay_search_path"]):
        return {"ok": False, "error": "RELAY_SEARCH_NOT_CONFIGURED", "rows": []}
    if breaker_state()["open"]:
        return {"ok": False, "error": "BREAKER_OPEN", "rows": []}
    path = (cfg["relay_search_path"]
            .replace("{keyword}", urllib.parse.quote(str(keyword)))
            .replace("{limit}", str(int(limit))))
    data, error = _request(cfg, path, timeout=max(15.0, float(cfg["relay_timeout"] or 8)))
    if error:
        _breaker_fail(error, cfg)
        return {"ok": False, "error": error, "rows": []}
    items = _dig(data, "data") or data
    if isinstance(items, dict):
        items = items.get("aweme_list") or items.get("list") or items.get("items") or []
    if not isinstance(items, list):
        items = []
    rows = [row for row in (_row_from_item(item, cfg) for item in items if isinstance(item, dict)) if row]
    if rows:
        _breaker_ok()
    return {"ok": True, "rows": rows[:int(limit)], "error": ""}


def should_fallback(data):
    """浏览器的结果是不是"该切中转站"了：没拿到数据、或者明确被拦。"""
    if not isinstance(data, dict):
        return False
    if int(data.get("batch_count") or 0) > 0:
        return False
    error = str(data.get("error") or "")
    if error in _BLOCKED:
        return True
    stats = data.get("stats") or {}
    reason = str(stats.get("停页原因") or "")
    return any(word in reason for word in ("风控", "验证", "频繁", "登录", "结果已到底"))
