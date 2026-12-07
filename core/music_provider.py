"""数井 Wellbyte 抖音音乐榜与同款音乐作品接口。"""
import json
import os
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from . import db, trace

BASE = "https://api.wellbyte.net/v1/douyin/app/v3/"


def environment_key_configured():
    return bool(os.environ.get("WELLBYTE_API_KEY", "").strip())


def _get(endpoint, params):
    if db.get_setting("wellbyte_enabled", "1") != "1":
        return {}, "WELLBYTE_DISABLED"
    token = db.get_setting("wellbyte_api_key", "").strip() or os.environ.get("WELLBYTE_API_KEY", "").strip()
    if not token:
        return {}, "WELLBYTE_KEY_MISSING"
    request = Request(BASE + endpoint + "?" + urlencode(params), headers={
        "Authorization": "Bearer " + token, "Accept": "application/json",
    })
    try:
        with trace.http("数井 Wellbyte", endpoint, request, timeout=20, opener=urlopen,
                        error_ids=trace.envelope_ids) as response:
            payload = json.loads(response.read(4 * 1024 * 1024))
            trace.record_response_ids(trace.envelope_ids(payload))
    except HTTPError as exc:
        return {}, "WELLBYTE_HTTP_%d" % exc.code
    except (URLError, OSError, ValueError):
        return {}, "WELLBYTE_RESPONSE_FAILED"
    if not isinstance(payload, dict) or payload.get("code") != 0:
        return {}, "WELLBYTE_API_ERROR"
    data = payload.get("data")
    if not isinstance(data, dict) or data.get("status_code") != 0:
        return {}, "WELLBYTE_UPSTREAM_ERROR"
    return data, ""


def chart(limit):
    cursor, seen, songs, release_date = "0", set(), [], ""
    for _ in range(3):
        data, error = _get("fetch_music_hot_search_list", {"chart_type": "hot", "cursor": cursor})
        if error:
            return songs[:limit], release_date, error
        release_date = str(data.get("release_date") or release_date)
        for entry in data.get("music_list") or []:
            music = entry.get("music_info") or {}
            identity = str(music.get("id_str") or music.get("id") or "")
            title = str(music.get("title") or "").strip()
            if not identity.isdigit() or identity in seen or not title:
                continue
            seen.add(identity)
            songs.append({"rank": len(songs) + 1, "word": title, "music_id": identity,
                          "artist": music.get("author") or "", "hot_value": entry.get("hot_value"),
                          "change": entry.get("rank_diff"), "url": ""})
        following = str(data.get("cursor") or "")
        if len(songs) >= limit or not data.get("has_more") or not following or following == cursor:
            break
        cursor = following
    return songs[:limit], release_date, "" if songs else "WELLBYTE_EMPTY_CHART"


def _url(data):
    return next((value for value in (data or {}).get("url_list", [])
                 if isinstance(value, str) and value.startswith("https://")), "")


def _video(item, music_id):
    identity = str(item.get("aweme_id") or "")
    music, media = item.get("music") or {}, item.get("video") or {}
    actual = str(music.get("id_str") or music.get("id") or "")
    if not identity.isdigit() or not media or item.get("images") or (actual and actual != music_id):
        return None
    try:
        date = datetime.fromtimestamp(int(item.get("create_time") or 0), timezone.utc).isoformat()
    except (ValueError, OverflowError, OSError):
        return None
    stats = item.get("statistics") or {}
    return {"链接": "https://www.douyin.com/video/" + identity, "标题": item.get("desc") or "",
            "封面": _url(media.get("cover")), "视频地址": _url(media.get("play_addr")),
            "内容类型": "video", "发布时间": date, "音乐ID": music_id,
            "音乐": music.get("title") or "", "音乐作者": music.get("author") or "",
            "博主": (item.get("author") or {}).get("nickname") or "",
            "时长": (media.get("duration") or 0) / 1000, "点赞数": stats.get("digg_count", 0),
            "评论数": stats.get("comment_count", 0), "收藏数": stats.get("collect_count", 0),
            "分享数": stats.get("share_count", 0), "播放量": stats.get("play_count")}


def videos(music_id, limit, at):
    from .hot_match import publish_date_in_window

    if not str(music_id).isdigit():
        return [], {"error": "MISSING_MUSIC_ID"}
    cursor, verified = 0, {}
    for _ in range(2):
        data, error = _get("fetch_music_video_list", {"music_id": music_id, "cursor": cursor, "count": 10})
        if error:
            return list(verified.values())[:limit], {"error": error}
        for item in data.get("aweme_list") or []:
            row = _video(item, music_id)
            if row and publish_date_in_window(row["发布时间"], at, 7):
                verified.setdefault(row["链接"], row)
        next_cursor = data.get("cursor")
        if len(verified) >= limit or not data.get("has_more") or not next_cursor or next_cursor == cursor:
            break
        cursor = next_cursor
    return sorted(verified.values(), key=lambda row: row["点赞数"] or 0, reverse=True)[:limit], {}
