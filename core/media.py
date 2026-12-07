"""抖音视频下载落盘：给 FULL CONTENT 播放、分镜分析、素材归档共用。

只从采集器或作品公开分享页返回的 `play_addr` 下载，不猜直链；下载失败如实返回，
不拿封面冒充视频。
"""
import json
from hashlib import sha256
import os
import re
import tempfile
from threading import Lock
from time import monotonic
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlsplit

from . import db, douyin_links, trace

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VIDEO_DIR = os.path.join(db.DATA_DIR, "videos")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
HEADERS = {"User-Agent": UA, "Referer": "https://www.douyin.com/"}
SHARE_PAGE_HEADERS = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_2 like Mac OS X) "
                      "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 Mobile/15E148 Safari/604.1",
                      "Accept": "text/html"}
MAX_BYTES = 180 * 1024 * 1024
_PUBLIC_SHARE_LOCK = Lock()
_public_share_misses = 0
_public_share_retry_at = 0.0


def _video_url(raw):
    for key in ("视频地址", "video_url", "播放地址", "play_url"):
        v = raw.get(key) if isinstance(raw, dict) else None
        if isinstance(v, str) and v.startswith("http"):
            return v
    return ""


def _aweme_id(url, fallback):
    m = re.search(r"/(?:video|note)/(\d{6,})", url or "")
    return m.group(1) if m else str(fallback)


def _save(url, dest, timeout=120, *, douyin_only=False):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    req = urllib.request.Request(url, headers=HEADERS)
    if douyin_only and not _douyin_media_url(url):
        raise ValueError("UNSUPPORTED_MEDIA_URL")
    open_url = urllib.request.build_opener(_MediaRedirect()).open if douyin_only else urllib.request.urlopen
    with trace.http("视频 CDN", "下载视频", req, timeout=timeout, opener=open_url) as r:
        blob = r.read(MAX_BYTES + 1)
    if len(blob) > MAX_BYTES:
        raise ValueError("视频超过下载大小上限")
    if len(blob) < 20000:
        raise ValueError("文件过小（%d 字节），可能被 CDN 拒绝" % len(blob))
    if b"ftyp" not in blob[:64]:
        raise ValueError("返回内容不是 MP4")
    tmp = ""
    try:
        with tempfile.NamedTemporaryFile(dir=os.path.dirname(dest), suffix=".part", delete=False) as f:
            tmp = f.name
            f.write(blob)
        os.replace(tmp, dest)
        trace.event("result_saved", provider="本地存储", operation="保存视频", bytes=len(blob))
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)
    return len(blob)


def _download_candidates(raw, dest):
    import time

    urls = _video_candidates(raw)
    if not urls:
        raise ValueError("NO_VIDEO_URL")
    deadline = time.monotonic() + 65
    last = TimeoutError("视频下载超时")
    for url in (urls[:4] if len(urls) > 1 else urls * 2):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            return _save(url, dest, timeout=max(1, min(18, remaining)))
        except (OSError, ValueError) as exc:
            last = exc
    raise last


def _video_candidates(raw):
    alt = raw.get("视频候选地址") or raw.get("video_candidates") or []
    return list(dict.fromkeys(url for url in [_video_url(raw), *(alt if isinstance(alt, list) else [])]
                              if isinstance(url, str) and url.startswith(("https://", "http://"))))


def _raw_video_data(post):
    try:
        raw = json.loads(post.get("raw") or "{}")
    except ValueError:
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    if post.get("video_url") and not _video_url(raw):
        raw["video_url"] = post["video_url"]
    return raw


def _douyin_media_url(url):
    return douyin_links.allowed_media_destination(url)


class _MediaRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _douyin_media_url(newurl):
            raise urllib.error.URLError("UNSUPPORTED_MEDIA_REDIRECT")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_playback_segment(post, slot, byte_range):
    candidates = [url for url in _video_candidates(_raw_video_data(post)) if url.startswith("https://")]
    if not 0 <= slot < min(3, len(candidates)) or not _douyin_media_url(candidates[slot]):
        return None
    if byte_range and not re.fullmatch(r"bytes=(?:\d{1,16}-\d{0,16}|-\d{1,16})", byte_range):
        raise ValueError("INVALID_RANGE")
    headers = {**HEADERS, "Accept-Encoding": "identity"}
    if byte_range:
        headers["Range"] = byte_range
    request = urllib.request.Request(candidates[slot], headers=headers)
    return urllib.request.build_opener(_MediaRedirect()).open(request, timeout=8)


def playback(post, refresh=False):
    """返回播放器可直接读取的地址。只在旧结果缺少地址或地址失效时补取。"""
    def sources(urls):
        return [f"/api/posts/{post['id']}/playback/{i}" if _douyin_media_url(url) else url
                for i, url in enumerate(urls[:3])]

    raw = _raw_video_data(post)
    urls = [url for url in _video_candidates(raw) if url.startswith("https://")]
    if urls and not refresh:
        return {"urls": sources(urls), "can_refresh": True}

    urls, error = _gateway_video_candidates(post.get("url"), raw.get("search_source"))
    if not urls:
        return {"urls": [], "code": error or "NO_VIDEO_URL"}
    db.execute("UPDATE posts SET raw=json_patch(CASE WHEN json_valid(raw) THEN raw ELSE '{}' END, ?) WHERE id=?",
               (json.dumps({"视频地址": urls[0], "视频候选地址": urls}, ensure_ascii=False), post["id"]))
    return {"urls": sources(urls), "can_refresh": False}


def _gateway_video_candidates(url, preferred=None, *, approved_only=False):
    from . import dataxapi, tikhub_search

    aweme_id = re.fullmatch(r"https://www\.douyin\.com/video/(\d+)", url or "")
    if not aweme_id:
        return [], "NO_VIDEO_URL"
    providers = list(dict.fromkeys([name for name in (preferred, dataxapi.media_provider(), "dataxapi", "okdata")
                                    if name in ("dataxapi", "okdata") and dataxapi.enabled(name)])) or ["tikhub"]
    error = ""
    for provider in providers:
        if provider == "tikhub" and tikhub_search.enabled():
            detail, issue = tikhub_search.video_detail(aweme_id[1])
        elif provider in ("dataxapi", "okdata") and dataxapi.enabled(provider):
            detail, issue = dataxapi.video(aweme_id[1], provider=provider)
            if detail and detail.get("id") != aweme_id[1]:
                continue
        else:
            continue
        urls = [url for url in _video_candidates(detail or {}) if url.startswith("https://")
                and (not approved_only or _douyin_media_url(url))]
        if urls:
            return urls, ""
        if issue and (not error or trace.is_transient_error(issue)):
            error = issue
    return [], error


def download_post(post_id, *, temporary_dir=None, refresh_gateway=False):
    """下载一条已入库作品。成功写 posts.video_path，返回路径与大小。"""
    row = db.one("SELECT p.*,b.source AS batch_source FROM posts p LEFT JOIN batches b ON b.id=p.batch_id "
                 "WHERE p.id=?", (post_id,))
    if not row:
        return {"ok": False, "id": post_id, "error": "POST_NOT_FOUND"}
    if row.get("video_path") and os.path.isfile(row["video_path"]):
        return {"ok": True, "id": post_id, "path": row["video_path"], "cached": True}
    source = douyin_links.first(row.get("url"))
    if source and source.kind == "media":
        path, _, error = fetch_video_for_url(source.url, temporary_dir=temporary_dir) if temporary_dir else fetch_video_for_url(source.url)
        if not path:
            return {"ok": False, "id": post_id, "error": error}
        if temporary_dir is None:
            db.execute("UPDATE posts SET video_path=? WHERE id=?", (path, post_id))
        return {"ok": True, "id": post_id, "path": path, "bytes": os.path.getsize(path)}
    try:
        raw = json.loads(row.get("raw") or "{}")
    except ValueError:
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    dest = os.path.join(VIDEO_DIR, _aweme_id(row.get("url"), post_id) + ".mp4")
    if os.path.isfile(dest) and os.path.getsize(dest):
        if temporary_dir is None:
            db.execute("UPDATE posts SET video_path=? WHERE id=?", (dest, post_id))
        return {"ok": True, "id": post_id, "path": dest, "cached": True}
    if temporary_dir is not None:
        dest = os.path.join(temporary_dir, os.path.basename(dest))
    if refresh_gateway:
        urls, error = _gateway_video_candidates(row.get("url"), raw.get("search_source"), approved_only=True)
        for url in urls[:2]:
            try:
                size = _save(url, dest, timeout=25, douyin_only=True)
            except (OSError, ValueError) as exc:
                error = ("MEDIA_HTTP_%d" % exc.code if isinstance(exc, urllib.error.HTTPError)
                         else type(exc).__name__ + ": " + str(exc)[:120])
                continue
            if temporary_dir is None:
                db.execute("UPDATE posts SET video_path=? WHERE id=?", (dest, post_id))
            return {"ok": True, "id": post_id, "path": dest, "bytes": size}
        return {"ok": False, "id": post_id, "error": error or "MEDIA_URL_UNAVAILABLE"}

    # DataXAPI 的 view=full 会带一条签名直链，直接用，省掉一次中转查询
    direct = str(raw.get("video_url") or "").strip()
    if direct.startswith(("http://", "https://")):
        try:
            size = _download_candidates({"video_url": direct}, dest)
            if temporary_dir is None:
                db.execute("UPDATE posts SET video_path=? WHERE id=?", (dest, post_id))
            return {"ok": True, "id": post_id, "path": dest, "bytes": size, "via": "dataxapi"}
        except (urllib.error.HTTPError, urllib.error.URLError, ValueError, OSError):
            pass          # 直链过期就继续走老路
    try:
        size = _download_candidates(raw, dest)
    except (urllib.error.HTTPError, urllib.error.URLError, ValueError, OSError) as e:
        from . import tikhub_search

        aweme_id = re.fullmatch(r"https://www\.douyin\.com/video/(\d+)", row.get("url") or "")
        if not (aweme_id and "tikhub" in (row.get("batch_source") or "").lower().split("+")
                and tikhub_search.enabled()):
            return {"ok": False, "id": post_id, "error": str(e)[:160]}
        detail, error = tikhub_search.video_detail(aweme_id[1])
        if error or not _video_url(detail):
            return {"ok": False, "id": post_id, "error": tikhub_search.failure_text(error)
                    if error else "作品详情没有提供可下载的视频地址"}
        try:
            size = _download_candidates(detail, dest)
        except (urllib.error.HTTPError, urllib.error.URLError, ValueError, OSError) as exc:
            return {"ok": False, "id": post_id, "error": str(exc)[:160]}
    if temporary_dir is None:
        db.execute("UPDATE posts SET video_path=? WHERE id=?", (dest, post_id))
    return {"ok": True, "id": post_id, "path": dest, "bytes": size}


UPLOAD_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}


def copy_upload_path(owner, token):
    if not re.fullmatch(r"[0-9a-f]{32}\.(?:mp4|mov|m4v|webm|mkv|avi)", str(token or "")):
        return ""
    return os.path.join(db.DATA_DIR, "copy-uploads", str(owner), token)


def measure_audio(path):
    """用 FFmpeg 解码视频混合音轨，计算音量和可试听的时间段。"""
    from array import array
    from math import log10
    import subprocess
    import sys

    rate = 8000
    try:
        result = subprocess.run([db.get_setting('ffmpeg_bin', 'ffmpeg'), '-v', 'error', '-i', path,
                                 '-map', '0:a:0', '-t', '180', '-ac', '1', '-ar', str(rate),
                                 '-f', 's16le', '-'], capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {}, type(exc).__name__
    if result.returncode or not result.stdout:
        return {}, 'NO_AUDIO_TRACK'
    pcm = array('h', result.stdout)
    if sys.byteorder != 'little':
        pcm.byteswap()
    frame = rate // 10
    energy = [sum(sample * sample for sample in pcm[i:i + frame])
              for i in range(0, len(pcm), frame)]
    window = min(30, len(energy))
    count = sum(energy[:window])
    best, start = count, 0
    for index in range(window, len(energy)):
        count += energy[index] - energy[index - window]
        if count > best:
            best, start = count, index - window + 1
    def dbfs(mean_square):
        return '静音' if not mean_square else '%.1f dBFS' % (10 * log10(mean_square / 32768**2))

    return {'实测音轨时长': '%.1f 秒' % (len(pcm) / rate),
            '平均响度（RMS）': dbfs(sum(energy) / len(pcm)),
            '峰值': dbfs(max(abs(sample) for sample in pcm)**2),
            '较响片段': '%.1f–%.1f 秒' % (start / 10, min((start + window) / 10, len(pcm) / rate))
            if best else '无有效音频'}, ''


def sample_comments(post_url, limit=10, *, source="auto", refresh=False):
    """读取指定作品的评论样本，并在本地保存实际返回的评论。"""
    from . import browser, collectors, dataxapi, tikhub_search

    def saved_rows():
        return db.query("SELECT id,content,nickname,likes,replies,created_at FROM comments WHERE post_url=? "
                        "AND TRIM(content)<>'' ORDER BY likes DESC,id DESC LIMIT ?", (post_url, limit))

    rows = saved_rows()
    if db.get_setting("collector_mode", "cdp") == "off":
        return {"ok": False, "rows": rows, "total": len(rows), "received": 0, "exhausted": False,
                "refreshed": False, "error_code": "COLLECTOR_DISABLED", "error": "COLLECTOR_DISABLED"}
    media_provider = dataxapi.media_provider()
    result, error = {}, ""
    received, exhausted = 0, False
    gateway_only = source == "gateway"
    if gateway_only and not dataxapi.enabled(media_provider):
        media_provider = next((name for name in ("dataxapi", "okdata") if dataxapi.enabled(name)), media_provider)
    can_use_tikhub = not gateway_only and tikhub_search.enabled()
    refreshed = False
    if source not in ("tikhub", "gateway") and (refresh or len(rows) < limit) and (
            source == "cdp" or (not refresh and limit <= 20) or not can_use_tikhub):
        result = browser.collect(mode="video_comments", url=post_url, limit=limit,
                                 timeout=55 if limit >= 20 else 35, do_ingest=False,
                                 **({"fast": True} if can_use_tikhub else {}))
        fresh = result.get("raw_comments") or []
        if fresh:
            collectors.import_comments(fresh, post_url)
            rows = saved_rows()
        received = len(fresh)
        error = ("CAPTCHA_REQUIRED" if result.get("captcha_required") else
                 "LOGIN_REQUIRED" if result.get("login_required") else
                 "RISK_RESPONSE" if result.get("risk_response") else result.get("error") or "")
        exhausted = bool(result.get("ok") and not error and result.get("comments_has_more") == 0)
        refreshed = bool(not error and (fresh or exhausted))
    work = douyin_links.first(post_url)
    aweme_id = work.item_id if work else ""
    if source != "cdp" and not exhausted and (len(rows) < limit or (refresh and not refreshed)) and aweme_id and can_use_tikhub:
        def save_page(items):
            nonlocal rows, received, refreshed
            received += collectors.import_comments(items, post_url)
            rows = saved_rows()
            refreshed |= bool(items)
            return len(rows) >= limit

        relay_exhausted, error = tikhub_search.comments(aweme_id, save_page, monotonic() + 35)
        exhausted = relay_exhausted or (exhausted and bool(error))
        refreshed |= bool(relay_exhausted and not error)
    if source != "cdp" and not exhausted and aweme_id and (len(rows) < limit or (refresh and not refreshed)):
        other_provider = "okdata" if media_provider == "dataxapi" else "dataxapi"
        reached_end = False
        owner = db.active_owner()
        for provider in (media_provider, other_provider):
            if not dataxapi.enabled(provider):
                continue
            progress_key = (owner, post_url, provider)
            saved = db.one("SELECT cursor FROM comment_page_progress WHERE owner_account_id=? AND post_url=? AND provider=?",
                           progress_key)
            cursor = (saved or {}).get("cursor", "") if not refresh else ""
            seen = {cursor}
            for _ in range(6):
                page, next_cursor, issue = dataxapi.comments(aweme_id, limit=20, cursor=cursor, provider=provider)
                if issue:
                    error = issue
                    break
                error = ""
                refreshed = True
                received += collectors.import_comments(page, post_url)
                rows = saved_rows()
                if not next_cursor:
                    reached_end = True
                    db.execute("DELETE FROM comment_page_progress WHERE owner_account_id=? AND post_url=? AND provider=?",
                               progress_key)
                    break
                if next_cursor in seen or next_cursor == cursor:
                    if len(rows) >= limit:
                        break
                    error = "PAGINATION_STALLED"
                    break
                db.execute("INSERT INTO comment_page_progress(owner_account_id,post_url,provider,cursor) VALUES(?,?,?,?) "
                           "ON CONFLICT(owner_account_id,post_url,provider) DO UPDATE SET cursor=excluded.cursor",
                           (*progress_key, next_cursor))
                if len(rows) >= limit:
                    break
                seen.add(next_cursor)
                cursor = next_cursor
            else:
                # 本轮达到页数上限。下一轮从该中转站已保存的位置继续。
                break
            if len(rows) >= limit or reached_end:
                break
        exhausted = reached_end and len(rows) < limit
    if exhausted or len(rows) >= limit:
        db.execute("UPDATE posts SET comment_sample_exhausted=? WHERE url=? AND batch_id IN "
                   "(SELECT id FROM batches WHERE owner_account_id=?)",
                   (int(exhausted), post_url, db.active_owner()))
    if not error and not exhausted and len(rows) < limit:
        error = "COMMENT_INCOMPLETE"
    from_relay = source == "tikhub" or error.startswith("HTTP_") or error in ("SEARCH_TIMEOUT", "PAGINATION_STALLED", "INVALID_RESPONSE")
    return {"ok": not error, "exhausted": exhausted, "total": len(rows), "received": received,
            "refreshed": refreshed,
            "rows": rows, "error_code": error, "error": tikhub_search.failure_text(error) if error and from_relay else error,
            "hint": result.get("hint", ""),
            "wait_seconds": result.get("wait_seconds", 0)}


class _ImageRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not douyin_links.allowed_image_destination(newurl):
            raise urllib.error.URLError("UNSUPPORTED_IMAGE_REDIRECT")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _save_post_images(row):
    from pathlib import Path

    raw = _raw_video_data(row)
    items = raw.get("images") or raw.get("图片地址") or []
    items = items.split(",") if isinstance(items, str) else items
    urls = list(dict.fromkeys(url.strip() for url in items if isinstance(url, str) and url.strip()))[:20] if isinstance(items, list) else []
    if not urls:
        return {"ok": False, "error": "图文作品缺少图片地址"}
    folder = Path(VIDEO_DIR) / "albums" / str(row["id"])
    folder.mkdir(parents=True, exist_ok=True)
    open_url = urllib.request.build_opener(_ImageRedirect()).open
    max_size = 15 * 1024 * 1024
    saved = 0
    for index, url in enumerate(urls, 1):
        stem = f"{index:02d}-{sha256(url.encode()).hexdigest()[:12]}"
        cached = sorted(folder.glob(stem + ".*"))
        if any(path.suffix != ".part" and path.stat().st_size > 0 for path in cached):
            saved += 1
            continue
        if not douyin_links.allowed_image_destination(url):
            continue
        temp = None
        try:
            request = urllib.request.Request(url, headers=HEADERS)
            with trace.http("图片 CDN", "下载图文图片", request, timeout=15, opener=open_url) as response:
                media_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
                ext = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif",
                       "image/webp": "webp", "image/avif": "avif"}.get(media_type)
                if not ext:
                    continue
                data = response.read(max_size + 1)
            if not 0 < len(data) <= max_size:
                continue
            with tempfile.NamedTemporaryFile(dir=folder, suffix=".part", delete=False) as file:
                temp = Path(file.name)
                file.write(data)
            temp.replace(folder / (stem + "." + ext))
            saved += 1
        except (OSError, ValueError):
            continue
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
    return {"ok": saved == len(urls), "path": str(folder) if saved else "",
            "error": "" if saved == len(urls) else "图文图片仅保存 %d/%d 张" % (saved, len(urls))}


def download_batch(batch_id, limit=10, workers=3, *, include_images=False, post_ids=None, refresh_links=False):
    """把一批里还没有本地文件的视频补下来（最多 limit 条）。"""
    if not batch_id:
        return {"ok": 0, "fail": 0, "total": 0, "errors": ["NO_BATCH"]}
    selected = ""
    args = ()
    if post_ids is not None:
        args = tuple(post_ids)
        selected = " AND p.id IN (" + ",".join("?" for _ in args) + ")" if args else " AND 0"
    rows = db.query(
        "SELECT p.id,p.content_type,p.raw FROM posts p JOIN batches b ON b.id=p.batch_id "
        "WHERE b.owner_account_id=? AND b.id=? AND p.url<>'' AND "
        "CASE WHEN p.content_type='image' THEN ? ELSE COALESCE(p.video_path,'')='' END"
        + selected + " ORDER BY p.id DESC LIMIT ?",
        (db.active_owner(), batch_id, int(include_images), *args, int(limit or 10)))
    return download_works(rows, workers, refresh_links=refresh_links)


def download_works(rows, workers=3, *, refresh_links=False):
    """保存已由调用方核对工作区和样本范围的媒体。"""
    results = []
    owner = db.active_owner()

    def save(row):
        try:
            with db.task_workspace(owner):
                if row["content_type"] == "image":
                    return {**_save_post_images(row), "id": row["id"]}
                options = {"refresh_gateway": True} if refresh_links else {}
                result = download_post(row["id"], **options)
                if not result["ok"] and not refresh_links:
                    result = download_post(row["id"], refresh_gateway=True)
                return result
        finally:
            db.close_connection()

    if rows:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
            futs = {trace.submit(ex, save, r): r["id"] for r in rows}
            for f in as_completed(futs):
                try:
                    results.append(f.result())
                except Exception as e:  # noqa: BLE001
                    results.append({"ok": False, "id": futs[f], "error": str(e)[:120]})
    ok = [r for r in results if r.get("ok")]
    return {"ok": len(ok), "fail": len(results) - len(ok), "total": len(results),
            "paths": [r.get("path") for r in ok],
            "errors": sorted({r.get("error") for r in results if not r.get("ok") and r.get("error")}),
            "work_errors": {str(r["id"]): r.get("error") or "MEDIA_DOWNLOAD_FAILED"
                            for r in results if not r.get("ok")}}


def transcription_map(operation, rows, workers):
    from . import storyboard

    if not rows:
        return []
    owner = db.active_owner()
    cap = 2 if storyboard.asr_status() == "local" else 10

    def scoped(row):
        try:
            with db.task_workspace(owner):
                return operation(row)
        except Exception as exc:
            return "", "", type(exc).__name__
        finally:
            db.close_connection()

    with ThreadPoolExecutor(max_workers=min(workers, cap, len(rows))) as executor:
        jobs = [trace.submit(executor, scoped, row) for row in rows]
        return [job.result() for job in jobs]


def transcribe_batch(batch_id, limit=10, *, fetch_missing=False, workers=1, refresh_links=False, post_ids=None):
    """对工作区内的待处理视频提取字幕或转写口播。"""
    from . import storyboard

    if not batch_id:
        return {"ok": 0, "fail": 0, "total": 0, "note": "NO_BATCH"}
    owner = db.active_owner()
    selected = ""
    args = ()
    if post_ids is not None:
        args = tuple(post_ids)
        selected = " AND p.id IN (" + ",".join("?" for _ in args) + ")" if args else " AND 0"
    rows = db.query(
        "SELECT p.id,p.url,p.platform,p.video_path,p.transcript FROM posts p JOIN batches b ON b.id=p.batch_id "
        "WHERE b.owner_account_id=? AND b.id=? AND (? OR p.video_path<>'') AND COALESCE(p.content_type,'')<>'image' "
        "AND (TRIM(COALESCE(p.transcript,''))='' OR INSTR(p.transcript,'�')>0)" + selected + " ORDER BY p.id DESC LIMIT ?",
        (owner, batch_id, int(fetch_missing), *args, int(limit or 10)))
    if not rows:
        return {"ok": 0, "fail": 0, "total": 0, "reused": 0, "failed_work_ids": [],
                "work_errors": {}, "note": "本批暂无待补提口播的视频。"}

    def saved_transcript(row):
        """同工作区、同一抖音作品已有的有效转写（用于跨批次复用）。"""
        link = douyin_links.parse_url(row["url"] or "")
        if row["platform"] == "douyin" and link and link.kind == "video" and link.item_id:
            return db.one(
                "SELECT p.transcript,p.transcript_source FROM posts p JOIN batches b ON b.id=p.batch_id "
                "WHERE b.owner_account_id=? AND b.id<>? AND p.platform='douyin' AND p.url IN (?,?) "
                "AND COALESCE(p.content_type,'')<>'image' AND TRIM(COALESCE(p.transcript,''))<>'' "
                "AND INSTR(p.transcript,'�')=0 AND TRIM(p.transcript)<>TRIM(COALESCE(p.title,'')) "
                "AND p.transcript_source IN ('video_subtitles','asr','asr_aliyun',"
                "'asr_local_whisper_base','asr_local_whisper_tiny') ORDER BY p.id DESC LIMIT 1",
                (owner, batch_id, row["url"], link.url))
        return None

    # 本地 Whisper 逐条启动进程时，每条都要重新加载模型。这里先把已经落盘的视频
    # 按并发数分组，各组只加载一次模型后连续转写，识别参数与逐条转写保持一致。
    prepared = {}
    if rows and storyboard.asr_status() == "local":
        candidates = []
        for row in rows:
            path = row["video_path"]
            if not (path and os.path.isfile(path)) or saved_transcript(row):
                continue
            try:
                subtitle = storyboard.video_subtitles(path)
            except Exception:                                    # noqa: BLE001
                subtitle = ""
            if subtitle and "\ufffd" not in subtitle:
                continue
            candidates.append((row["id"], path))
        if candidates:
            count = max(1, min(int(workers or 1), 2, len(candidates)))
            slices = [candidates[index::count] for index in range(count)]

            def run_slice(share):
                return storyboard.transcribe_many([path for _, path in share])

            with ThreadPoolExecutor(max_workers=len(slices)) as pool:
                futures = [pool.submit(run_slice, share) for share in slices]
                for share, future in zip(slices, futures):
                    try:
                        got = future.result()
                    except Exception:                            # noqa: BLE001
                        continue
                    for post_id, path in share:
                        text, _, error = got.get(path, ("", [], "ASR_EMPTY"))
                        prepared[post_id] = (text, storyboard.asr_source(), error)

    def transcribe_row(r):
        if r["id"] in prepared:
            return prepared[r["id"]]

        def read(path):
            subtitle = storyboard.video_subtitles(path)
            if subtitle and "\ufffd" not in subtitle:
                return subtitle, "video_subtitles", ""
            text, error = storyboard.transcribe(path)
            return text, storyboard.asr_source(), error

        path = r["video_path"]
        if fetch_missing and not (path and os.path.isfile(path)):
            with tempfile.TemporaryDirectory() as temporary_dir:
                options = {"temporary_dir": temporary_dir}
                if refresh_links:
                    fetched = download_post(r["id"], refresh_gateway=True, **options)
                else:
                    fetched = download_post(r["id"], **options)
                    if not fetched["ok"]:
                        fetched = download_post(r["id"], refresh_gateway=True, **options)
                return read(fetched["path"]) if fetched["ok"] else ("", "", fetched.get("error") or "无法读取视频")
        return read(path)

    def transcribe_and_save(row):
        # 只复用同工作区同一抖音作品的字幕或语音转写。
        saved = saved_transcript(row)
        if saved:
            text, source, error = saved["transcript"], saved["transcript_source"], ""
        else:
            text, source, error = transcribe_row(row)
        if not text or not text.strip() or "\ufffd" in text:
            current = db.one("SELECT transcript,transcript_source FROM posts WHERE id=? AND batch_id=? "
                             "AND TRIM(COALESCE(transcript,''))<>'' AND INSTR(transcript,'�')=0 "
                             "AND TRIM(COALESCE(transcript_source,''))<>'' AND TRIM(transcript)<>TRIM(title)",
                             (row["id"], batch_id))
            if current:
                return current["transcript"], current["transcript_source"], ""
            return "", "", "ASR_TEXT_CORRUPT" if text and "\ufffd" in text else error
        changed = db.execute_count("UPDATE posts SET transcript=?,transcript_source=? WHERE id=? AND batch_id=? "
                                   "AND transcript IS ?", (text, source, row["id"], batch_id, row["transcript"]))
        if not changed:
            current = db.one("SELECT transcript,transcript_source FROM posts WHERE id=? AND batch_id=?",
                             (row["id"], batch_id))
            if not current or not (current["transcript"] or "").strip() or "\ufffd" in current["transcript"]:
                return "", "", "口播未能保存，请重试"
        return text, "reused" if saved else source, error

    results = transcription_map(transcribe_and_save, rows, workers)
    work_errors = {str(r["id"]): (error or "ASR_EMPTY")[:160]
                   for r, (text, _, error) in zip(rows, results) if not text}
    failed_ids = [int(key) for key in work_errors]
    errors = sorted({error[:80] for error in work_errors.values()})
    reused = sum(bool(text) and source == "reused" for text, source, _ in results)
    ok = len(rows) - len(failed_ids)
    note = "已补提口播 %d / %d 条" % (ok, len(rows))
    if reused:
        note += "（复用已有转写 %d 条）" % reused
    if errors:
        note += "（%s）" % "；".join(errors[:2])
    return {"ok": ok, "fail": len(failed_ids), "total": len(rows), "reused": reused,
            "failed_work_ids": failed_ids, "work_errors": work_errors, "note": note}


class _PublicSharePageRedirect(urllib.request.HTTPRedirectHandler):
    max_redirections = 2

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # 公开详情探测只访问同一作品的移动分享页。
        target = urlsplit(newurl)
        if (target.scheme != "https" or target.netloc not in {"www.iesdouyin.com", "www.douyin.com"}
                or target.path.rstrip("/") != urlsplit(req.full_url).path.rstrip("/")):
            raise urllib.error.URLError("UNSUPPORTED_PUBLIC_SHARE_REDIRECT")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _public_video_detail(link, timeout):
    """尝试从单条公开视频分享页读取可核验的标题和原始播放地址。"""
    page = f"https://www.iesdouyin.com/share/video/{link.item_id}/"
    request = urllib.request.Request(page, headers=SHARE_PAGE_HEADERS)
    try:
        with trace.http("抖音公开分享页", "读取作品详情", request, timeout=timeout,
                        opener=urllib.request.build_opener(_PublicSharePageRedirect()).open) as response:
            html = response.read(2 * 1024 * 1024).decode("utf-8", "replace")
        anchor = re.search(r"window\._ROUTER_DATA\s*=\s*", html)
        if not anchor:
            return {}
        detail, _ = json.JSONDecoder().raw_decode(html, anchor.end())
        items = detail["loaderData"]["video_(id)/page"]["videoInfoRes"]["item_list"]
        item = next((item for item in items if isinstance(item, dict)
                     and str(item.get("aweme_id")) == link.item_id), {})
        if not item or item.get("images") or item.get("aweme_type") in (68, "68"):
            return {}
        urls = item["video"]["play_addr"]["url_list"]
        direct = next((url for url in urls if isinstance(url, str) and _douyin_media_url(url)), "") \
            if isinstance(urls, list) else ""
        title = item.get("desc")
        return {"链接": link.url, "内容类型": "video", "视频地址": direct,
                "标题": title.strip() if isinstance(title, str) else ""}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _try_public_video_detail(link, timeout):
    """连续缺少可用播放地址时暂停探测，减少失败路径的额外等待。"""
    global _public_share_misses, _public_share_retry_at
    with _PUBLIC_SHARE_LOCK:
        if monotonic() < _public_share_retry_at:
            return {}
    row = _public_video_detail(link, timeout)
    with _PUBLIC_SHARE_LOCK:
        if row.get("视频地址"):
            _public_share_misses = 0
            _public_share_retry_at = 0
        else:
            _public_share_misses += 1
            if _public_share_misses >= 2:
                _public_share_retry_at = monotonic() + 300
                _public_share_misses = 0
    return row


def fetch_video_for_url(url, timeout=90, *, temporary_dir=None, wait_for_collector=False):
    """读取抖音作品页或播放器直链并保存视频。"""
    from . import browser

    link = douyin_links.first(url)
    if not link:
        return "", {}, "没有识别到有效的抖音作品链接或视频地址。"
    url = link.url
    destination = temporary_dir or VIDEO_DIR
    if link.kind == "media":
        dest = os.path.join(destination, "douyin-" + sha256(url.encode()).hexdigest() + ".mp4")
        row = {"标题": "抖音视频直链", "链接": url, "视频地址": url, "内容类型": "video"}
        if os.path.isfile(dest) and os.path.getsize(dest):
            return dest, row, ""
        try:
            _save(url, dest, timeout=min(30, timeout), douyin_only=True)
        except (OSError, ValueError):
            return "", row, "视频直链无法读取，可能已经过期，请复制新的视频地址或作品分享链接。"
        return dest, row, ""
    resolved = douyin_links.resolve_share(link)
    public_row = {}
    if resolved.kind == "video" and resolved.item_id:
        dest = os.path.join(destination, resolved.item_id + ".mp4")
        if os.path.isfile(dest) and os.path.getsize(dest):
            cached = db.one("SELECT p.title FROM posts p JOIN batches b ON b.id=p.batch_id "
                            "WHERE p.url=? AND b.owner_account_id=? "
                            "ORDER BY p.id DESC LIMIT 1", (resolved.url, db.active_owner()))
            if cached:
                return dest, {"链接": resolved.url, "内容类型": "video", "标题": cached["title"] or ""}, ""
        public_row = _try_public_video_detail(resolved, timeout=min(4, timeout))
        if public_row.get("视频地址"):
            try:
                _save(public_row["视频地址"], dest, timeout=min(8, timeout), douyin_only=True)
                return dest, public_row, ""
            except (OSError, ValueError):
                pass
    options = dict(mode="batch_details", limit=1, do_ingest=False, timeout=timeout,
                   headless=True, extra={"urls": [url]})
    r = browser.collect(**options)
    if wait_for_collector:
        from time import sleep
        for _ in range(3):
            if r.get("error") not in {"COLLECT_BUSY", "TOO_FREQUENT"}:
                break
            wait = r.get("wait_seconds") or 5
            if wait > 30:
                break
            sleep(wait)
            r = browser.collect(**options)
    if not r.get("ok"):
        return "", public_row, (r.get("hint") or r.get("error") or "打开视频页失败")[:180]
    rows = r.get("raw_rows") or []
    if not rows:
        failures = r.get("failures") or []
        code = failures[0].get("error") if failures else ""
        reasons = {
            "UNRESOLVED_SHORT_LINK": "短链未跳到具体作品，请复制新的分享链接或填写作品 ID。",
            "CAPTCHA_REQUIRED": "抖音要求完成验证，请在登录浏览器中处理后重试。",
            "LOGIN_REQUIRED": "该作品需要登录才能读取。",
            "NO_DETAIL": "页面未返回作品详情，请检查链接或改用本地视频。",
        }
        return "", public_row, reasons.get(code, "未读到作品详情" + ("：" + code if code else ""))
    row = rows[0]
    if public_row.get("标题") and public_row["链接"] == row.get("链接") and not row.get("标题"):
        row = {**row, "标题": public_row["标题"]}
    if not _video_candidates(row) and (link.kind == "note" or row.get("内容类型") == "image"):
        return "", row, "已识别抖音图文作品，作品未提供可分析的视频。可粘贴对应播放直链或上传原视频。"
    dest = os.path.join(destination, _aweme_id(row.get("链接") or url, "video") + ".mp4")
    if os.path.isfile(dest) and os.path.getsize(dest):
        return dest, row, ""
    try:
        _download_candidates(row, dest)
    except (urllib.error.HTTPError, urllib.error.URLError, ValueError, OSError) as e:
        return "", row, "下载失败：%s" % str(e)[:160]
    return dest, row, ""
