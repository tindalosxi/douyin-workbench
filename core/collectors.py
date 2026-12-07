"""Data ingestion adapters: paste / CSV / JSON / HTTP endpoint / douyin cookie.

The original product exposes these as separate cards under 采集工具. All of them
normalise into the same post row shape so downstream analysers stay decoupled.
"""
import csv
import io
import json
import re
import urllib.error
import urllib.request

from decimal import Decimal, InvalidOperation

from . import db, douyin_links

FIELD_ALIASES = {
    "title": ["title", "标题", "视频标题", "作品标题", "描述", "desc", "文案", "笔记标题", "name"],
    "url": ["url", "链接", "视频链接", "作品链接", "share_url", "link", "地址"],
    "cover": ["cover", "封面", "封面图", "cover_url", "thumbnail"],
    "video_candidates": ["video_candidates", "视频候选地址"],
    "video_url": ["video_url", "视频地址", "播放地址", "play_url", "video_src"],
    "images": ["images", "图片地址"],
    "content_type": ["content_type", "内容类型"],
    "publish_at": ["publish_at", "发布时间", "发布日期", "created_at", "date", "时间", "create_time"],
    "duration": ["duration", "时长", "视频时长"],
    "likes": ["likes", "点赞", "点赞数", "digg_count", "like_count", "赞"],
    "comments": ["comments", "评论", "评论数", "comment_count", "评论量"],
    "collects": ["collects", "收藏", "收藏数", "collect_count", "favorite_count"],
    "shares": ["shares", "分享", "分享数", "转发", "转发数", "share_count"],
    "plays": ["plays", "播放", "播放量", "浏览量", "阅读", "view_count", "play_count"],
    "work_follows": ["work_follows", "作品新增粉丝", "单条作品涨粉数", "作品涨粉数"],
    "transcript": ["transcript", "口播", "口播文案", "逐字稿", "文案全文", "正文", "content", "text", "字幕"],
    "nickname": ["nickname", "博主", "账号", "作者", "昵称", "author", "account"],
    "author_sec_uid": ["author_sec_uid", "作者sec_uid", "作者ID"],
    "followers": ["followers", "粉丝", "粉丝数", "fans", "follower_count"],
    "music": ["music", "音乐", "bgm", "背景音乐"],
    "music_id": ["music_id", "音乐ID"],
    "music_author": ["music_author", "音乐作者", "歌手"],
    "topic_tag": ["topic_tag", "选题", "分类", "标签", "tag", "category"],
}


def _norm_key(k):
    return re.sub(r"[\s_\-()（）]", "", str(k or "")).strip().lower()


INTERACTION_FIELDS = ("likes", "comments", "collects", "shares")
COUNT_FIELDS = (*INTERACTION_FIELDS, "plays", "followers")


def normalize_row(row):
    """Map arbitrary headers (CN/EN, any order) into the canonical post shape."""
    lookup = {}
    for k, v in row.items():
        lookup[_norm_key(k)] = v
    out = {}
    for field, aliases in FIELD_ALIASES.items():
        for alias in aliases:
            hit = lookup.get(_norm_key(alias))
            if field in COUNT_FIELDS:
                hit = metric_count(hit)
            if hit not in (None, ""):
                out[field] = hit
                break
    if "work_follows" in out:
        count = work_follows_count(out)
        if count is None:
            out.pop("work_follows")
        else:
            out["work_follows"] = count
    if "duration" in out:
        try:
            out["duration"] = float(str(out["duration"]).replace("s", "").strip() or 0)
        except ValueError:
            out["duration"] = 0
    return out


def work_follows_count(row):
    for name in FIELD_ALIASES["work_follows"]:
        value = str(row.get(name, "")).strip().replace(",", "")
        if re.fullmatch(r"[0-9]+", value):
            return int(value)
    return None


def metric_count(value):
    """计数缺失或无效时返回 None，保留明确返回的 0。"""
    if isinstance(value, bool) or value is None:
        return None
    match = re.fullmatch(r"(\d+(?:\.\d+)?)[ ]*([wW万kK千]?)", str(value).strip().replace(",", ""))
    if not match:
        return None
    factor = {"w": 10000, "万": 10000, "k": 1000, "千": 1000}.get(match[2].lower(), 1)
    try:
        count = Decimal(match[1]) * factor
        return int(count) if count == count.to_integral_value() and count < 2**63 else None
    except InvalidOperation:
        return None


def interaction_values(row, *, new):
    return {key: row.get(key) for key in INTERACTION_FIELDS if new or row.get(key) is not None}


def to_int(value):
    if isinstance(value, (int, float)):
        return int(value)
    s = str(value).strip().replace(",", "").replace(" ", "")
    if not s:
        return 0
    m = re.match(r"^([\d.]+)\s*([wW万kK千]?)$", s)
    if not m:
        return 0
    n = float(m.group(1))
    suffix = m.group(2).lower()
    if suffix in ("w", "万"):
        n *= 10000
    elif suffix in ("k", "千"):
        n *= 1000
    return int(n)


def parse_paste(text, *, douyin_input=False):
    """Auto-detect JSON / CSV / TSV / URL list / free text. Returns (rows, format)."""
    text = (text or "").strip()
    if not text:
        return [], "empty"
    if text[0] in "[{":
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                data = data.get("data", data.get("items", data.get("list", [data])))
            if isinstance(data, list):
                return [normalize_row(r) for r in data if isinstance(r, dict)], "json"
        except (ValueError, TypeError):
            pass
    sample = "\n".join(text.splitlines()[:6])
    if "\t" in sample or ("," in sample and len(text.splitlines()) > 1):
        delim = "\t" if "\t" in sample else ","
        reader = csv.DictReader(io.StringIO(text), delimiter=delim)
        rows = [normalize_row(r) for r in reader]
        if douyin_input:
            rows = [row for row in rows if row]
        if rows:
            return rows, "csv"
    links = douyin_links.extract(text) if douyin_input else []
    if links:
        return [{"url": link.url, "title": ""} for link in links], "urls"
    urls = re.findall(r"https?://[^\s\u4e00-\u9fff，,；;]+", text)
    if urls and len(urls) == len([l for l in text.splitlines() if l.strip()]):
        return [{"url": u, "title": ""} for u in urls], "urls"
    if urls:
        rows = []
        for u in urls:
            rows.append({"url": u, "title": ""})
        return rows, "urls"
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    return [{"title": l[:200]} for l in lines], "lines"


def ingest_capture(rows, comments, *, source="cdp", source_url="", post_url="", keyword="",
                   platform="douyin", account_name="", kind="normal", batch_name=""):
    from . import batches

    rows = [normalize_row(row) for row in rows if isinstance(row, dict)]
    account_name = (account_name or "").strip()
    label = batch_name or account_name or keyword or "实时采集"
    bid = batches.create_batch(label, source=source, source_url=source_url, keyword=keyword, kind=kind) if rows else 0
    aid, inserted, updated = import_posts(rows, platform, account_name, batch_id=bid)
    comment_count = import_comments(comments, post_url or source_url)
    if bid and not inserted:
        db.delete("batches", bid)
        bid = 0
    return {"inserted_posts": inserted, "updated_posts": updated, "inserted_comments": comment_count,
            "account_id": aid, "batch_id": bid or None, "source": source}


def import_posts(rows, platform="douyin", account_name="", batch_id=0, *, existing_owner=None,
                 existing_kind="keyword_search"):
    """Persist normalised rows. Returns (account_id, inserted, updated).

    Re-collecting the same keyword must not pile up duplicate posts: an existing
    url is refreshed in place (likes/comments move over time) instead of inserted
    again. Same for the same title when a platform hands us no share_url.
    """
    if not rows:
        return 0, 0, 0
    with db.conn() as connection:
        db.begin(connection)
        if existing_owner is not None and not db.connection_execute(
                connection,
                "SELECT 1 FROM batches WHERE id=? AND owner_account_id=? AND kind=?",
                (batch_id, existing_owner, existing_kind)).fetchone():
            raise LookupError("原采集批次已删除，无法保存补采结果。")
        account_id, count, updated = _import_posts(connection, rows, platform, account_name, batch_id)
    if batch_id and count:
        from . import batchinsight
        batchinsight.schedule(batch_id)
    return account_id, count, updated


def _import_posts(connection, rows, platform, account_name, batch_id):
    account_id = 0
    if account_name:
        existing = db.one("SELECT id FROM accounts WHERE nickname=? AND platform=?",
                          (account_name, platform))
        if existing:
            account_id = existing["id"]
        else:
            account_id = db.insert("accounts", {
                "platform": platform, "nickname": account_name,
            }, connection=connection)
        followers = max([r.get("followers", 0) for r in rows] or [0])
        if followers:
            db.connection_execute(
                connection,
                "UPDATE accounts SET followers=?,updated_at=? WHERE id=?",
                (followers, db.now(), account_id))
    count = 0
    updated = 0
    seen = set()
    for r in rows:
        data = {k: v for k, v in r.items() if k in (
            "title", "url", "cover", "publish_at", "duration", "likes",
            "comments", "collects", "shares", "plays", "transcript", "content_type")}
        counts = normalize_row(r)
        for key in (*INTERACTION_FIELDS, "plays"):
            data.pop(key, None)
            if key in counts:
                data[key] = counts[key]
        url = (data.get("url") or "").strip()
        title = (data.get("title") or "").strip()
        key = url or title
        if key and key in seen:          # duplicate inside the same batch
            continue
        if key:
            seen.add(key)
        prev = None
        if batch_id:
            if url:
                prev = db.one("SELECT id,raw FROM posts WHERE url=? AND batch_id=? ORDER BY id LIMIT 1", (url, batch_id))
            elif title:
                prev = db.one("SELECT id,raw FROM posts WHERE title=? AND platform=? AND batch_id=? ORDER BY id LIMIT 1", (title, platform, batch_id))
        elif url:
            prev = db.one("SELECT id,raw FROM posts WHERE url=?", (url,))
        elif title:
            prev = db.one("SELECT id,raw FROM posts WHERE title=? AND platform=?",
                          (title, platform))
        if prev:
            # 只更新本次提供的字段，粘贴缺失字段不能清空已有作品数据。
            values = {k: v for k, v in data.items() if k != "url" and v not in (None, "")}
            if not (values.get("plays") or 0) > 0:
                values.pop("plays", None)
            try:
                raw = json.loads(prev.get("raw") or "{}")
                if not isinstance(raw, dict):
                    raw = {}
            except (ValueError, TypeError):
                raw = {}
            raw.update({k: v for k, v in r.items() if v not in (None, "")
                        and (k not in (*INTERACTION_FIELDS, "plays") or k in values)})
            values["raw"] = json.dumps(raw, ensure_ascii=False)
            keys = list(values)
            db.connection_execute(
                connection,
                "UPDATE posts SET %s WHERE id=?" % ",".join(k + "=?" for k in keys),
                [values[k] for k in keys] + [prev["id"]])
            updated += 1
            continue
        data.update(interaction_values(data, new=True))
        data["account_id"] = account_id or None
        data["platform"] = platform
        if batch_id:
            data["batch_id"] = batch_id
        data["raw"] = json.dumps(r, ensure_ascii=False)
        db.insert("posts", data, connection=connection)
        count += 1
    return account_id, count, updated


def fetch_endpoint(url, payload, timeout=60):
    """Optional bridge to a user-operated collector (Coze / 影刀 / meabot export)."""
    if not url:
        return None, "NO_ENDPOINT"
    body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=body,
        headers={"Content-Type": "application/json", "User-Agent": "workbench/1.0"},
        method="POST",
    )
    try:
        from . import trace
        with trace.http("自定义采集端点", "读取作品数据", req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            parsed = parsed.get("data", parsed.get("items", parsed.get("list", [parsed])))
        return [normalize_row(r) for r in parsed if isinstance(r, dict)], None
    except Exception as e:
        return None, "%s: %s" % (type(e).__name__, str(e)[:200])


def douyin_via_cookie(homepage, cookie, limit=30):
    """Best-effort public web listing. Douyin rotates signatures, so this is
    explicitly an optional path: on failure the caller falls back to import."""
    m = re.search(r"(sec_user_id|sec_uid)=([^&/?#]+)", homepage or "")
    if not m:
        return None, "HOMEPAGE_NEEDS_SEC_USER_ID"
    if not cookie:
        return None, "COOKIE_REQUIRED"
    url = ("https://www.douyin.com/aweme/v1/web/aweme/post/"
           "?device_platform=webapp&aid=6383&channel=channel_pc_web"
           "&sec_user_id=%s&max_cursor=0&count=%d" % (m.group(2), min(limit, 1000)))
    req = urllib.request.Request(url, headers={
        "Cookie": cookie,
        "Referer": "https://www.douyin.com/",
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
    })
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return None, "DOUYIN_HTTP_%s" % e.code
    except Exception as e:
        return None, "DOUYIN_%s" % type(e).__name__
    items = data.get("aweme_list") or []
    rows = []
    for a in items:
        stat = a.get("statistics") or {}
        rows.append(normalize_row({
            "标题": a.get("desc", ""),
            "链接": "https://www.douyin.com/video/" + str(a.get("aweme_id", "")),
            "发布时间": a.get("create_time", ""),
            "点赞数": stat.get("digg_count"),
            "评论数": stat.get("comment_count"),
            "收藏数": stat.get("collect_count"),
            "分享数": stat.get("share_count"),
            "播放量": stat.get("play_count"),
            "时长": ((a.get("video") or {}).get("duration") or 0) / 1000,
        }))
    return rows, None


def comment_evidence_samples(post_url, limit=20):
    """选出可用于分析的评论，保留原始评论供作品详情查看。"""
    if not post_url:
        return []
    return db.query("""
        WITH ranked AS (
            SELECT id, content, likes, replies, created_at,
                   ROW_NUMBER() OVER (
                       PARTITION BY LOWER(TRIM(content)) ORDER BY likes DESC,replies DESC,id DESC
                   ) AS position
            FROM comments
            WHERE post_url=? AND TRIM(content)<>''
              AND TRIM(REPLACE(REPLACE(content,'[',''),']',''),' 6!！。')<>''
        )
        SELECT id,SUBSTR(content,1,600) AS content,likes,replies,created_at
        FROM ranked WHERE position=1 ORDER BY likes DESC,replies DESC,id DESC LIMIT ?
    """, (post_url, limit))


def import_comments(rows, post_url=""):
    """Persist captured comment rows. Returns inserted count."""
    if not rows:
        return 0
    with db.conn() as connection:
        db.begin(connection)
        return _import_comments(connection, rows, post_url)


def _import_comments(connection, rows, post_url):
    n = 0
    for r in rows:
        content = str(r.get("内容") or r.get("content") or r.get("评论")
                      or r.get("text") or "").strip()
        if not content:
            continue
        nickname = str(r.get("用户") or r.get("nickname") or "")
        link = post_url or str(r.get("链接") or "")
        comment_id = str(r.get("评论ID") or r.get("comment_id") or r.get("cid") or "")
        previous = db.one("SELECT id FROM comments WHERE post_url=? AND comment_id=?", (link, comment_id)) if comment_id else None
        if not previous:
            previous = db.one("SELECT id FROM comments WHERE post_url=? AND content=? AND nickname=? AND COALESCE(comment_id,'')=''",
                              (link, content[:2000], nickname))
        likes = next((count for key in ("点赞", "likes") if (count := metric_count(r.get(key))) is not None), None)
        replies = next((count for key in ("回复数", "replies") if (count := metric_count(r.get(key))) is not None), None)
        if previous:
            db.connection_execute(
                connection,
                "UPDATE comments SET comment_id=?,likes=COALESCE(?,likes),"
                "replies=COALESCE(?,replies) WHERE id=?",
                (comment_id, likes, replies, previous["id"]))
            continue
        db.insert("comments", {
            "post_url": link,
            "comment_id": comment_id,
            "content": content[:2000],
            "nickname": nickname,
            "likes": likes or 0,
            "publish_at": str(r.get("时间") or r.get("publish_at") or ""),
            "ip": str(r.get("IP") or r.get("ip") or ""),
            "replies": replies or 0,
        }, connection=connection)
        n += 1
    return n


def search_posts(keyword="", min_likes=0, limit=50, account_id=0):
    sql = "SELECT * FROM posts WHERE 1=1"
    args = []
    if keyword:
        sql += " AND (title LIKE ? OR transcript LIKE ?)"
        args += ["%" + keyword + "%"] * 2
    if min_likes:
        sql += " AND likes >= ?"
        args.append(min_likes)
    if account_id:
        sql += " AND account_id = ?"
        args.append(account_id)
    sql += " ORDER BY likes DESC LIMIT ?"
    args.append(limit)
    return db.query(sql, args)
