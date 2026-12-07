"""TikHub 的公开数据搜索，由调用方执行原有筛选与入库。"""

import re
from threading import Lock
from datetime import datetime, timezone
from time import monotonic, sleep
from urllib.parse import quote, urlencode, urlsplit

from . import relay, trace

SEARCH = "/api/v1/douyin/search/"
APP = "/api/v1/douyin/app/v3/"
SORT = {"最多点赞": "1", "最新发布": "2"}
WINDOW = {"最近一天": "1", "最近一周": "7", "最近一个月": "180", "最近三个月": "180", "最近半年": "180"}
DURATION = {"1分钟以内": "0-1", "1-5分钟": "1-5", "5分钟以上": "5-10000"}
_comment_request_lock = Lock()
_next_comment_request = 0.0


def _config():
    cfg = relay._cfg()
    try:
        base = urlsplit(cfg["relay_base"])
    except ValueError:
        return None
    if (cfg["relay_search_fallback"] == "1" and cfg["relay_key"] and base.scheme == "https"
            and base.netloc == "api.tikhub.io" and base.path in ("", "/") and not base.query and not base.fragment):
        return cfg
    return None


def enabled():
    return bool(_config())


def status():
    """给状态页/诊断用：只暴露是否启用和主机，不返回 key。"""
    cfg = relay._cfg()
    base = (cfg.get("relay_base") or "").strip()
    try:
        host = urlsplit(base).netloc
    except ValueError:
        host = ""
    return {
        "enabled": bool(_config()),
        "configured": bool(base and cfg.get("relay_key")),
        "base_host": host,
        "mode": "tikhub" if _config() else "cdp",
        "note": ("公开账号会优先走 TikHub。" if _config() else
                 "中转未启用：需要 api.tikhub.io 地址、key，并打开 relay_search_fallback=1。"),
    }


def failure_text(error):
    return {
        "HTTP_402": "TikHub 视频搜索等接口可能要求付费余额，当前接口余额不足或不支持免费额度（402）",
        "HTTP_401": "TikHub Key 无效或已过期（401）",
        "HTTP_403": "TikHub Key 无权调用此接口（403）",
        "HTTP_429": "TikHub 请求频率达到上限（429）",
        "INVALID_RESPONSE": "TikHub 返回了无法识别的数据",
        "PAGINATION_STALLED": "TikHub 未返回可用的下一页游标",
        "SEARCH_TIMEOUT": "TikHub 搜索达到等待时限",
        "VIDEO_DETAIL_UNAVAILABLE": "TikHub 未返回可用的作品详情",
    }.get(error, error or "未取得数据")


def browser_failed(result):
    return (not result.get("ok") or any(result.get(flag) for flag in
            ("captcha_required", "risk_response", "login_required", "error"))
            or result.get("search_stop") in ("restricted", "login_required", "time_budget", "no_search_response",
                                             "pagination_stalled", "partial_tabs", "page_budget"))


def _get(cfg, path, body=None, *, timeout=12):
    data, error = relay._request(cfg, path, timeout=timeout, body=body)
    if error:
        return None, error
    if not isinstance(data, dict) or str(data.get("code")) != "200" or not isinstance(data.get("data"), dict):
        trace.event("result_rejected", provider="TikHub", category="invalid_response")
        return None, "INVALID_RESPONSE"
    node = data["data"]
    if isinstance(node.get("data"), dict) and not any(
            k in node for k in ("business_data", "user_list", "aweme_list", "items", "comments")):
        node = {**node, **node["data"]}
    if str(node.get("status_code", 0)) != "0":
        trace.event("result_rejected", provider="TikHub", category="upstream_status")
        return None, "INVALID_RESPONSE"
    trace.event("result_validated", provider="TikHub")
    return node, ""


def _video(item):
    nested = item.get("data")
    if isinstance(nested, dict):
        item = nested
    item = item.get("aweme_info", item)
    if not isinstance(item, dict) or not re.fullmatch(r"\d+", str(item.get("aweme_id") or "")):
        return None
    image = bool(item.get("images") or item.get("aweme_type") in (68, "68"))
    author = item.get("author") or {}
    video = item.get("video") or {}
    row = relay._row_from_item({**item, "share_info": item.get("share_info") or {}}, {})
    kind = "note" if image else "video"
    row["链接"] = "https://www.douyin.com/%s/%s" % (kind, item["aweme_id"])
    row["内容类型"] = "image" if image else "video"
    row["粉丝数"] = author.get("follower_count")
    row["博主"] = author.get("nickname") or ""
    row["时长"] = (video.get("duration") or item.get("duration") or 0) / 1000
    created = item.get("create_time")
    if isinstance(created, (int, float)) and 0 < created < 10**10:
        row["发布时间"] = datetime.fromtimestamp(created, timezone.utc).isoformat()
    row["封面"] = next(iter((video.get("cover") or {}).get("url_list") or []), "")
    if not image:
        addresses = [video.get("play_addr"), *(variant.get("play_addr")
                     for variant in video.get("bit_rate") or [] if isinstance(variant, dict))]
        urls = list(dict.fromkeys(url for address in addresses if isinstance(address, dict)
                                  for url in address.get("url_list") or []
                                  if isinstance(url, str) and url.startswith("https://")))
        if urls:
            row.update({"视频地址": urls[0], "视频候选地址": urls[:8]})
    music = item.get("music") or {}
    row.update({"音乐": music.get("title") or "", "音乐作者": music.get("author") or "",
                "音乐ID": str(music.get("id_str") or music.get("id") or ""), "_data_source": "TikHub"})
    return row


def video_detail(aweme_id):
    cfg = _config()
    if not cfg:
        return None, "RELAY_SEARCH_NOT_CONFIGURED"
    node, error = _get(cfg, APP + "fetch_one_video_v2?" + urlencode({"aweme_id": aweme_id}))
    if error:
        return None, error
    detail = node.get("aweme_detail")
    if not isinstance(detail, dict):
        detail = next((item for item in node.get("aweme_list") or [] if isinstance(item, dict)
                       and str(item.get("aweme_id")) == aweme_id), None)
    if not detail or str(detail.get("aweme_id")) != aweme_id:
        return None, "VIDEO_DETAIL_UNAVAILABLE"
    return _video(detail), ""


def account_profile(sec_uid, limit):
    """用公开账号标识读取资料及作品，校验返回的账号归属。"""
    cfg = _config()
    if not cfg:
        return {"ok": False, "error": "RELAY_SEARCH_NOT_CONFIGURED"}
    query = {"sec_user_id": sec_uid}
    profile, error = _get(cfg, APP + "handler_user_profile?" + urlencode(query))
    if error:
        return {"ok": False, "error": error}
    user = profile.get("user") or {}
    if not isinstance(user, dict) or user.get("sec_uid") != sec_uid:
        return {"ok": False, "error": "ACCOUNT_MISMATCH"}
    avatar = user.get("avatar_thumb") or {}
    public = {**user, "avatar": next(iter(avatar.get("url_list") or []), ""),
              "followers": user.get("follower_count"), "following": user.get("following_count"),
              "total_likes": user.get("total_favorited"), "verified": user.get("custom_verify")}
    rows, cursors, cursor, more = {}, {0}, 0, False
    deadline = monotonic() + 35
    while len(rows) < limit and monotonic() < deadline:
        params = {**query, "max_cursor": cursor, "count": min(20, limit - len(rows))}
        page, error = _get(cfg, APP + "fetch_user_post_videos?" + urlencode(params))
        if error:
            return {"ok": False, "error": error}
        items = page.get("aweme_list")
        if items is None and "aweme_list" in page and page.get("has_more") in (0, False, "0"):
            items = []
        if not isinstance(items, list):
            return {"ok": False, "error": "INVALID_RESPONSE"}
        if page.get("sec_uid") and page["sec_uid"] != sec_uid:
            return {"ok": False, "error": "ACCOUNT_MISMATCH"}
        for item in items:
            author = item.get("author") if isinstance(item, dict) else None
            if not isinstance(author, dict) or author.get("sec_uid") != sec_uid:
                continue
            row = _video(item)
            if row:
                rows.setdefault(row["链接"], row)
        cursor, error = _next_cursor({"cursor": page.get("max_cursor"), "has_more": page.get("has_more")}, cursors)
        if error:
            return {"ok": False, "error": error}
        more = cursor is not None
        if not more:
            break
    return {"ok": True, "user": public, "raw_rows": list(rows.values())[:limit], "has_more": int(more)}


def play_counts(ids):
    cfg = _config()
    if not cfg:
        return {}, "RELAY_SEARCH_NOT_CONFIGURED"
    node, error = _get(cfg, APP + "fetch_video_statistics?" + urlencode({"aweme_ids": ",".join(ids)}))
    if error:
        return {}, error
    items = node.get("statistics_list")
    if not isinstance(items, list):
        return {}, "INVALID_RESPONSE"
    counts = {}
    for item in items:
        if isinstance(item, dict):
            video_id, count = str(item.get("aweme_id")), item.get("play_count")
            if video_id in ids and type(count) is int and count > 0:
                counts[video_id] = count
    return counts, ""


def _next_cursor(node, cursors):
    more = str(node.get("has_more")).lower()
    if more in ("false", "0"):
        return None, ""
    value = str(node.get("cursor"))
    if more not in ("true", "1") or not re.fullmatch(r"[0-9]+", value) or int(value) in cursors:
        return None, "PAGINATION_STALLED"
    cursor = int(value)
    cursors.add(cursor)
    return cursor, ""


def videos(keyword, options, limit, page_budget=4, *, on_page=None, deadline=None):
    cfg = _config()
    if not cfg:
        return {"rows": [], "seen": 0, "error": "RELAY_SEARCH_NOT_CONFIGURED", "pages": 0, "stop": "error"}
    body = {"keyword": keyword, "cursor": 0, "search_id": "", "backtrace": "",
            "sort_type": SORT.get(options.get("sort"), "0"),
            "publish_time": WINDOW.get(options.get("publish_time"), "0"),
            "filter_duration": DURATION.get(options.get("duration"), "0"),
            "content_type": {"只要视频": "1", "只要图文": "2"}.get(options.get("content_type"), "0")}
    path = SEARCH + ("fetch_video_search_v2" if body["content_type"] == "1" else "fetch_general_search_v2")
    rows, pages, error, stop = {}, 0, "", "page_budget"
    cursors = {0}
    while page_budget is None or pages < page_budget:
        remaining = deadline - monotonic() if deadline is not None else 12
        if remaining < 1:
            error = "SEARCH_TIMEOUT"
            break
        node, error = _get(cfg, path, body, timeout=min(12, remaining)) if remaining < 12 else _get(cfg, path, body)
        if node is None:
            break
        items = next((node[k] for k in ("business_data", "aweme_list", "items")
                      if isinstance(node.get(k), list)), None)
        if items is None:
            error = "INVALID_RESPONSE"
            break
        pages += 1
        new_rows = []
        for item in items:
            if isinstance(item, dict):
                row = _video(item)
                if row and row["链接"] not in rows:
                    rows[row["链接"]] = row
                    new_rows.append(row)
        reached = on_page(new_rows) if on_page is not None else len(rows) >= limit
        if reached:
            stop = "target_reached"
            break
        config = node.get("business_config") or {}
        next_page = config.get("next_page") or {}
        cursor_info = {"has_more": config.get("has_more", node.get("has_more")),
                       "cursor": next_page.get("cursor", node.get("cursor"))}
        cursor, error = _next_cursor(cursor_info, cursors)
        if cursor is None:
            stop = "source_exhausted"
            break
        body["cursor"] = cursor
        extra = node.get("extra") or {}
        body["search_id"] = (next_page.get("search_id") or node.get("search_id") or
                             next_page.get("search_request_id") or extra.get("search_request_id") or body["search_id"])
        body["backtrace"] = config.get("backtrace") or node.get("backtrace") or extra.get("backtrace") or body["backtrace"]
    return {"rows": list(rows.values())[:limit], "seen": len(rows), "error": error,
            "pages": pages, "stop": "error" if error else stop}


def _comment_page(cfg, path):
    global _next_comment_request
    with _comment_request_lock:
        wait = _next_comment_request - monotonic()
        if wait > 0:
            sleep(wait)
        _next_comment_request = monotonic() + 0.25
    return _get(cfg, path)


def comments(aweme_id, on_page, deadline):
    cfg = _config()
    if not cfg:
        return False, "RELAY_SEARCH_NOT_CONFIGURED"
    cursor, cursors = 0, {0}
    while monotonic() < deadline:
        path = APP + "fetch_video_comments?" + urlencode({"aweme_id": aweme_id, "cursor": cursor, "count": 20})
        node, error = _comment_page(cfg, path)
        if error and monotonic() + 1 < deadline and (
                error in ("HTTP_502", "HTTP_503", "HTTP_504") or
                any(text in error.lower() for text in ("winerror 10054", "connection reset", "timed out"))):
            sleep(1)
            node, error = _comment_page(cfg, path)
        if error:
            return False, error
        items = node.get("comments")
        if items is None and "comments" in node and str(node.get("has_more")).lower() in ("0", "false"):
            items = []
        if not isinstance(items, list):
            return False, "INVALID_RESPONSE"
        rows = [{"评论ID": item.get("cid"), "内容": item.get("text"),
                 "用户": (item.get("user") or {}).get("nickname"), "点赞": item.get("digg_count"),
                 "回复数": item.get("reply_comment_total"), "IP": item.get("ip_label"),
                 "时间": datetime.fromtimestamp(item["create_time"], timezone.utc).isoformat()
                 if isinstance(item.get("create_time"), (int, float)) and 0 < item["create_time"] < 10**10 else ""}
                for item in items if isinstance(item, dict)]
        if on_page(rows):
            return False, ""
        cursor, error = _next_cursor(node, cursors)
        if cursor is None:
            return not error, error
    return False, "SEARCH_TIMEOUT"


def creators(keyword, limit=20):
    cfg = _config()
    if not cfg:
        return [], "RELAY_SEARCH_NOT_CONFIGURED"
    node, error = _get(cfg, SEARCH + "fetch_user_search_v2", {"keyword": keyword, "cursor": 0})
    if error:
        return [], error
    items = node.get("user_list")
    if not isinstance(items, list):
        return [], "INVALID_RESPONSE"
    rows = []
    for item in items[:limit]:
        if not isinstance(item, dict):
            continue
        user = item.get("user_info", item)
        if not isinstance(user, dict):
            continue
        name = user.get("nickname") or user.get("nick_name")
        if not name:
            continue
        sec = user.get("sec_uid") or user.get("sec_user_id") or ""
        rows.append({"账号": name, "平台": "douyin", "粉丝": user.get("follower_count", user.get("fans_cnt", "未提供")),
                     "作品数": user.get("aweme_count", user.get("publish_cnt", "未提供")), "平均点赞": "未提供",
                     "主页": "https://www.douyin.com/user/" + quote(sec, safe="") if sec else ""})
    return rows, ""


def hot_words():
    cfg = _config()
    if not cfg:
        return [], "RELAY_SEARCH_NOT_CONFIGURED"
    node, error = _get(cfg, APP + "fetch_hot_search_list")
    if error:
        return [], error
    words = [item for item in node.get("word_list", []) if isinstance(item, dict) and item.get("word")]
    return [{"rank": index, "word": item["word"], "hot_value": item.get("hot_value") or 0}
            for index, item in enumerate(words, 1)], "" if words else "INVALID_RESPONSE"


def music_videos(music_id):
    cfg = _config()
    if not cfg:
        return [], "RELAY_SEARCH_NOT_CONFIGURED"
    node, error = _get(cfg, APP + "fetch_music_video_list?" + urlencode({"music_id": music_id, "cursor": 0}))
    if error:
        return [], error
    return [row for item in node.get("aweme_list") or [] if isinstance(item, dict)
            and (row := _video(item)) and row["音乐ID"] == music_id], ""
