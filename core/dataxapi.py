"""DataXAPI（api.dataxapi.com）抖音数据：评论明细、播放量、搜索、详情。

提供评论明细（20 条/页）和真实播放量，按次计费。
"""

import json
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid

from . import collectors, db, trace, usage

PROVIDERS = {
    # 两家接口形状完全一致，只是 base、key、记账标签不同
    "dataxapi": {"base": "https://api.dataxapi.com",
                 "key": "dataxapi_api_key", "switch": "dataxapi_enabled",
                 "kind": "data:dataxapi", "label": "DataXAPI"},
    "okdata": {"base": "https://api.okdata.online",
               "key": "okdata_api_key", "switch": "okdata_enabled",
               "kind": "data:okdata", "label": "OKData"},
}
BASE = PROVIDERS["dataxapi"]["base"]
DEFAULT_PRICE = 0.002          # 美元/次；搜索端点 0.02，按实际扣费覆盖
TIMEOUT = 40


def _prov(provider="dataxapi"):
    return PROVIDERS.get(provider) or PROVIDERS["dataxapi"]


def _key(provider="dataxapi"):
    return (db.get_setting(_prov(provider)["key"], "") or "").strip()


def enabled(provider="dataxapi"):
    cfg = _prov(provider)
    return bool(_key(provider)) and (db.get_setting(cfg["switch"], "1") or "1") == "1"


def _call(path, params=None, max_price=0.03, provider="dataxapi", *, timeout=TIMEOUT):
    """一次调用。返回 (data, error, billed)。billed 是服务端返回的实际扣费。"""
    if not enabled(provider):
        return None, "DISABLED", 0.0
    cfg = _prov(provider)
    query = ("?" + urllib.parse.urlencode(params)) if params else ""
    request = urllib.request.Request(cfg["base"] + path + query, method="GET", headers={
        "Authorization": "Bearer " + _key(provider),
        "X-Max-Price": "%.4f" % max_price,
        "Idempotency-Key": str(uuid.uuid4()),
        "Accept": "application/json",
    })
    try:
        with trace.http(cfg["label"], path, request, timeout=timeout, error_ids=trace.envelope_ids) as response:
            payload = json.loads(response.read().decode("utf-8", "replace"))
            trace.record_response_ids(trace.envelope_ids(payload))
    except urllib.error.HTTPError as error:
        try:
            raw = getattr(error, "trace_error_body", None)
            if raw is None:
                with error:
                    raw = error.read()
            detail = json.loads(raw.decode("utf-8", "replace"))
            return None, "HTTP_%s:%s" % (error.code, (detail.get("code") or "")), 0.0
        except Exception:                                    # noqa: BLE001
            return None, "HTTP_%s" % error.code, 0.0
    except Exception as error:                               # noqa: BLE001
        return None, "NETWORK:%s" % str(error)[:60], 0.0
    billed = 0.0
    try:
        billed = float(((payload.get("meta") or {}).get("billing") or {}).get("amount") or 0)
    except (TypeError, ValueError):
        billed = 0.0
    if billed:
        usage.record(cfg["kind"], calls=1, units=1, cost=billed)
    data = payload.get("data") or {}
    if isinstance(data, dict):
        # page 是 data 的兄弟节点，翻页游标在这里，之前丢掉了
        data["_page"] = payload.get("page") or {}
        data["_fetched_at"] = (payload.get("meta") or {}).get("fetched_at") or ""
    return data, "", billed


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def lookup_okdata_call(request_id):
    """查询已有调用的结算回执。"""
    key = _key("okdata")
    if not key:
        return {"ok": False, "error": "UPSTREAM_KEY_MISSING"}
    request = urllib.request.Request(PROVIDERS["okdata"]["base"] + "/v1/calls/" + request_id,
                                     headers={"Authorization": "Bearer " + key, "Accept": "application/json"})
    try:
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=8) as response:
            payload = json.loads(response.read(32768))
    except urllib.error.HTTPError as error:
        error.close()
        return {"ok": False, "error": {401: "UPSTREAM_ACCESS_DENIED", 403: "UPSTREAM_ACCESS_DENIED",
                                         404: "UPSTREAM_RECORD_NOT_FOUND", 429: "UPSTREAM_RATE_LIMIT"}.get(
                                             error.code, "UPSTREAM_LOOKUP_FAILED")}
    except (OSError, ValueError):
        return {"ok": False, "error": "UPSTREAM_LOOKUP_FAILED"}
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        payload = payload["data"]
    if not isinstance(payload, dict):
        return {"ok": False, "error": "UPSTREAM_LOOKUP_FAILED"}
    recorded_id = payload.get("request_id", request_id)
    status = trace.safe_request_id(payload.get("status"))
    if recorded_id != request_id or not status:
        return {"ok": False, "error": "UPSTREAM_LOOKUP_FAILED"}
    result_status = payload.get("result_status")
    charged = payload.get("charged")
    return {"ok": True, "request_id": request_id, "status": status,
            "result_status": (result_status if type(result_status) is int else trace.safe_request_id(result_status)),
            "charged": charged if re.fullmatch(r"[0-9]{1,12}(\.[0-9]{1,12})?", str(charged)) else None}


def comments(video_id, limit=20, cursor="", provider="dataxapi"):
    """一页评论（默认 20 条）。返回 (评论列表, 下一页游标, 错误)。"""
    params = {"id": str(video_id)}
    if cursor:
        params["cursor"] = cursor
    data, error, billed = _call("/v1/douyin/videos/comments/list", params,
                                max_price=0.01, provider=provider)
    if error:
        return [], "", error
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return [], "", "INVALID_RESPONSE"
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        author = item.get("author") if isinstance(item.get("author"), dict) else {}
        node = item.get("metrics") if isinstance(item.get("metrics"), dict) else {}
        rows.append({
            "comment_id": str(item.get("id") or ""),
            "content": (item.get("text") or "").strip(),
            "nickname": (author.get("name") or author.get("username") or "").strip(),
            "likes": collectors.metric_count(node.get("likes")),
            "replies": collectors.metric_count(node.get("comments")),
            "created_at": item.get("published_at") or "",
            "source": "dataxapi",
        })
    page = data.get("_page") or data.get("page") or {}
    return rows, (page.get("next_cursor") or data.get("next_cursor") or ""), ""



def _video_counts(node):
    counts = {key: collectors.metric_count(node.get(field)) for key, field in (
        ("plays", "views"), ("likes", "likes"), ("comments", "comments"),
        ("collects", "favorites"), ("shares", "shares"),
    )}
    if counts["collects"] is None:
        counts["collects"] = collectors.metric_count(node.get("collects"))
    return counts


def metrics(video_id, provider="dataxapi"):
    """作品指标：views（播放量）与 likes。"""
    data, error, billed = _call("/v1/douyin/videos/metrics", {"id": str(video_id)},
                                max_price=0.01, provider=provider)
    if error:
        return None, error
    item = data.get("item") or {}
    node = item.get("metrics") or {}
    if item.get("id") is not None and str(item["id"]) != str(video_id):
        return None, "VIDEO_ID_MISMATCH"
    return {"plays": collectors.metric_count(node.get("views")),
            "likes": collectors.metric_count(node.get("likes"))}, ""


def video(video_id, provider="dataxapi"):
    """作品详情（标题、作者、话题、时间、指标）。"""
    data, error, billed = _call("/v1/douyin/videos/get",
                                {"id": str(video_id), "view": "full"}, max_price=0.01,
                                provider=provider)
    if error:
        return None, error
    item = data.get("item") or {}
    node = item.get("metrics") or {}
    author = item.get("author") or {}
    ext = item.get("ext") or {}
    kind = str(item.get("type") or "").lower()
    is_image = kind in ("image", "note") or bool(item.get("images") or ext.get("images_jpeg"))
    return {
        "id": str(item.get("id") or video_id),
        "title": (item.get("text") or "").strip(),
        "url": item.get("url") or ("https://www.douyin.com/video/" + str(video_id)),
        "author": (author.get("name") or "") if isinstance(author, dict) else "",
        "cover": ext.get("cover_url") or "",
        "duration": int(ext.get("duration") or 0),
        "video_url": ext.get("video_url") or "",
        "content_type": "image" if is_image else "video",
        **_video_counts(node),
        "publish_at": item.get("published_at") or "",
        "source": "dataxapi",
    }, ""


SORTS = ("relevance", "latest", "popular")   # 平台排序的三种，各给一页不同结果


def search(query, cursor="", published_within="", sort="", provider="dataxapi", *, timeout=TIMEOUT):
    """关键词搜索：一次约 7 条，翻页靠 cursor。返回 (作品列表, 下一页, 错误)。"""
    params = {"query": query, "view": "full"}   # full 才带封面、时长、视频直链
    if sort and sort != "relevance":
        # OKData 的最热叫 most_liked，DataXAPI 叫 popular
        params["sort"] = ("most_liked" if provider == "okdata" and sort == "popular" else sort)
    if published_within:
        params["published_within"] = published_within
    if cursor:
        params["cursor"] = cursor
    data, error, billed = _call("/v1/douyin/videos/search", params,
                                max_price=0.03, provider=provider, timeout=timeout)
    if error:
        return [], "", error
    rows = []
    for item in data.get("items") or []:
        if not isinstance(item, dict):
            continue
        node = item.get("metrics") or {}
        author = item.get("author") or {}
        ext = item.get("ext") or {}
        if not isinstance(author, dict):
            author = {}
        rows.append({
            "id": str(item.get("id") or ""),
            "title": (item.get("text") or "").strip(),
            "url": item.get("url") or "",
            "author": author.get("name") or author.get("username") or "",
            "author_sec_uid": author.get("sec_uid") or author.get("sec_user_id") or "",
            "followers": author.get("follower_count", author.get("followers")),
            "music": ext.get("music_title") or "",
            "music_id": ext.get("music_id") or "",
            "music_author": ext.get("music_author") or "",
            "cover": ext.get("cover_url") or "",
            "duration": int(ext.get("duration") or 0),
            "video_url": ext.get("video_url") or "",
            **_video_counts(node),
            "publish_at": item.get("published_at") or "",
            "source": "dataxapi",
        })
    page = data.get("_page") or data.get("page") or {}
    return rows, (page.get("next_cursor") or ""), ""

def media_provider():
    """播放量/评论用哪家：dataxapi 或 okdata。"""
    name = (db.get_setting("media_provider", "dataxapi") or "dataxapi").strip()
    return name if name in PROVIDERS else "dataxapi"


def trends(board, limit=50, provider="dataxapi"):
    rows, cursor, seen, at, error = [], "", set(), "", ""
    for _ in range(5):
        params = {"board": board, "view": "full"}
        if cursor:
            params["cursor"] = cursor
        data, error, _ = _call("/v1/douyin/trends/list", params, max_price=0.005, provider=provider)
        if error:
            break
        at = at or data.get("_fetched_at") or ""
        for item in data.get("items") or []:
            if not isinstance(item, dict) or not item.get("name") or item["name"] in seen:
                continue
            seen.add(item["name"])
            ext = item.get("ext") or {}
            rows.append({"rank": item.get("rank") or len(rows) + 1, "word": item["name"],
                         "hot_value": item.get("heat"), "change": None, "url": "",
                         "videos": ext.get("videos"), "views": ext.get("views"), "artist": ext.get("artist") or "",
                         "topic_id": str(item.get("id") or "") if board == "topics" else "",
                         "music_id": str(item.get("id") or "") if board == "music" else ""})
        next_cursor = (data.get("_page") or {}).get("next_cursor")
        if len(rows) >= limit or not next_cursor or next_cursor == cursor:
            break
        cursor = next_cursor
    return rows[:limit], at, error or ("" if rows else "EMPTY")


def trending_videos(board, cursor="", provider="dataxapi"):
    params = {"board": board, "view": "full"}
    if cursor:
        params["cursor"] = cursor
    data, error, _ = _call("/v1/douyin/videos/trending", params, max_price=0.005, provider=provider)
    if error:
        return [], "", error
    rows = _board_video_rows(data)
    for row in rows:
        row["_data_source"] = _prov(provider)["label"]
    return rows, (data.get("_page") or {}).get("next_cursor") or "", "" if rows else "EMPTY"


def hashtag_videos(topic_id, sort, cursor=""):
    params = {"id": topic_id, "sort": sort, "view": "full"}
    if cursor:
        params["cursor"] = cursor
    data, error, _ = _call("/v1/douyin/hashtags/videos/list",
                           params, max_price=0.005)
    return (_board_video_rows(data), (data.get("_page") or {}).get("next_cursor") or "", "") if not error else ([], "", error)


def _board_video_rows(data):
    rows = []
    for item in data.get("items") or []:
        if not isinstance(item, dict) or item.get("type") not in ("video", None) or not item.get("url"):
            continue
        author, metrics, ext = item.get("author") or {}, item.get("metrics") or {}, item.get("ext") or {}
        rows.append({"链接": item["url"], "标题": item.get("text") or "", "博主": author.get("name") or "",
                     "粉丝数": author.get("followers"), "播放量": metrics.get("views"), "点赞数": metrics.get("likes"),
                     "评论数": metrics.get("comments"), "收藏数": metrics.get("favorites"), "分享数": metrics.get("shares"),
                     "作品新增粉丝": ext.get("new_followers"), "发布时间": item.get("published_at") or "",
                     "封面": ext.get("cover_url") or "", "视频地址": ext.get("video_url") or "",
                     "时长": ext.get("duration"),
                     "内容类型": "video", "_data_source": "DataXAPI"})
    return rows


def search_users(keyword, provider="dataxapi"):
    data, error, _ = _call("/v1/douyin/users/search", {"query": keyword, "view": "full"},
                           max_price=0.005, provider=provider)
    return ((data.get("items") or []) if not error else []), error



