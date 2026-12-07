"""Batch-based content library: one collection run = one batch.

Mirrors the reference product's 内容库: batch list -> 概览/作品/报告与成果,
video/图文 type filter, batch KPIs, distribution histogram, and FULL CONTENT detail.
"""
import json
import os
import statistics

from . import dashboard, estimate, db

METRICS = dashboard.METRICS
BUCKETS = [
    {"key": "lt1w", "label": "1万以下", "min": 0, "max": 10000},
    {"key": "1to10w", "label": "1-10万", "min": 10000, "max": 100000},
    {"key": "10to100w", "label": "10-100万", "min": 100000, "max": 1000000},
    {"key": "100to1000w", "label": "100-1000万", "min": 1000000, "max": 10000000},
    {"key": "gt1000w", "label": "1000万以上", "min": 10000000, "max": None},
]


def guess_type(row):
    url = str(row.get("url") or "")
    dur = float(row.get("duration") or 0)
    explicit = str(row.get("content_type") or "").strip()
    if explicit in ("video", "image"):
        return explicit
    if "/video/" in url:
        return "video"
    if "/note/" in url or "xiaohongshu" in url or "xhslink" in url:
        return "image"
    if dur > 0:
        return "video"
    return "video" if url else "image"


def ensure_default_batch():
    """Give legacy rows (imported before batches existed) a home batch."""
    c = db.conn()
    orphan = db.connection_execute(c, "SELECT COUNT(*) n FROM posts WHERE batch_id IS NULL OR batch_id=0").fetchone()["n"]
    if not orphan:
        return None
    existing = db.connection_execute(c, "SELECT id FROM batches WHERE name=?", ("本地样本",)).fetchone()
    bid = existing["id"] if existing else db.insert("batches", {
        "name": "本地样本", "source": "legacy", "keyword": "", "owner_account_id": 0,
        "note": "升级批次体系前已导入的样本"})
    db.connection_execute(c, "UPDATE posts SET batch_id=? WHERE batch_id IS NULL OR batch_id=0", (bid,))
    pending = db.connection_execute(c,
        "SELECT id,url,duration FROM posts WHERE content_type='' OR content_type IS NULL").fetchall()
    for r in pending:
        db.connection_execute(c, "UPDATE posts SET content_type=? WHERE id=?",
                  (guess_type(dict(r)), r["id"]))
    c.commit()
    return bid


def create_batch(name, source="cdp", source_url="", keyword="", note="", kind="normal",
                 owner_account_id=None):
    if owner_account_id is None:
        owner_account_id = int(db.get_setting("self_account_id", "0") or 0)
    return db.insert("batches", {
        "name": name or "未命名批次", "source": source,
        "source_url": source_url, "keyword": keyword, "note": note, "kind": kind,
        "owner_account_id": int(owner_account_id or 0),
    })


def shot_batch(batch_id):
    """Load the FFmpeg-measured shot rows and the saved report for a storyboard batch."""
    v = db.one("SELECT * FROM videos WHERE batch_id=? ORDER BY id DESC LIMIT 1", (batch_id,))
    shots = db.query("SELECT * FROM shots WHERE video_id=? ORDER BY idx", (v["id"],)) if v else []
    rep = db.one("SELECT * FROM reports WHERE kind='shot_report' AND ref_id=? "
                 "ORDER BY id DESC LIMIT 1", (batch_id,))
    rewrites = {}
    if v:
        for row in db.query("SELECT r.* FROM reports r JOIN shots s ON r.ref_id=s.id "
                            "WHERE r.kind='shot_rewrite' AND s.video_id=? ORDER BY r.id DESC", (v["id"],)):
            versions = rewrites.setdefault(row["ref_id"], [])
            if len(versions) < 5:
                versions.append(db.load_report(row))
    return {"video": v, "shots": shots, "rewrites": rewrites,
            "report": db.load_report(rep) if rep else None}


def attach_recent(count, name, source="cdp", source_url="", keyword=""):
    """Bind the N most recently inserted posts to a new batch."""
    if not count or count <= 0:
        return None
    bid = create_batch(name, source, source_url, keyword)
    c = db.conn()
    rows = db.connection_execute(c, "SELECT id,url,duration FROM posts ORDER BY id DESC LIMIT ?", (count,)).fetchall()
    for r in rows:
        db.connection_execute(c, "UPDATE posts SET batch_id=?, content_type=? WHERE id=?",
                  (bid, guess_type(dict(r)), r["id"]))
    c.commit()
    return bid


BATCH_KINDS = [
    ("对标拆解", ("对标", "拆解")),
    ("分镜素材", ("分镜", "镜头")),
    ("视频评论", ("评论", "留言")),
    ("榜单与趋势", ("榜", "趋势", "热榜", "热点")),
    ("视频内容", ("搜索", "关键词", "采集", "视频")),
]


def batch_kind(row):
    src = (row.get("source") or "").strip()
    kind = (row.get("kind") or "").strip()
    hot_labels = {
        'hot_topic_search': '热搜关联视频', 'hot_today_hot': '今日热搜',
        'hot_topic_rank': '话题榜', 'hot_trend_rank': '趋势榜', 'hot_rising_hot': '上升热点',
        'hot_high_like_rate': '高点赞率', 'hot_low_fan': '低粉爆款',
        'hot_video_hot': '视频热榜', 'hot_high_follow_rate': '高涨粉率',
        'hot_music_rank': '音乐榜',
    }
    if kind in hot_labels:
        return hot_labels[kind]
    if kind.startswith('hot_'):
        return '榜单热点'
    if src == "douyin-web" or kind in ("account_posts", "account_breakdown"):
        return "账号作品"
    if (row.get("kind") or "") == "storyboard" or src == "ffmpeg":
        return "分镜素材"
    name = (row.get("name") or "") + " " + (row.get("keyword") or "")
    if name.strip().startswith("关键词"):
        return "关键词采集"
    for label, needles in BATCH_KINDS:
        if any(n in name for n in needles):
            return label
    if src in ("cdp", "collector", "browser"):
        return "关键词采集"
    if src == "legacy":
        return "本地样本"
    return "AI 分析结果"


def list_batches(owner_id=None):
    from .hot_match import DATED_BOARD_KINDS

    ensure_default_batch()
    where = "" if owner_id is None else " WHERE b.owner_account_id=?"
    rows = db.query(
        "SELECT b.*,(SELECT COUNT(*) FROM posts p WHERE p.batch_id=b.id) post_count,"
        "(SELECT COUNT(*) FROM posts p WHERE p.batch_id=b.id AND p.content_type='video') video_count,"
        "(SELECT COUNT(*) FROM posts p WHERE p.batch_id=b.id AND p.content_type='image') image_count,"
        "(SELECT COUNT(*) FROM posts p WHERE p.batch_id=b.id AND p.transcript<>'') transcript_count,"
        "(SELECT COUNT(*) FROM videos v WHERE v.batch_id=b.id) video_rows,"
        "(SELECT COALESCE(SUM((SELECT COUNT(*) FROM shots s WHERE s.video_id=v.id)),0) "
        " FROM videos v WHERE v.batch_id=b.id) shot_count "
        "FROM batches b" + where + " ORDER BY b.id DESC",
        () if owner_id is None else (owner_id,))
    for b in rows:
        covers = db.query(
            "SELECT cover FROM posts WHERE batch_id=? AND cover<>'' "
            "ORDER BY COALESCE(plays,0) DESC, COALESCE(likes,0) DESC LIMIT 3", (b["id"],))
        b["covers"] = [c["cover"] for c in covers]
        if (b.get("kind") or "") == "storyboard" and not b["covers"]:
            frames = db.query(
                "SELECT s.frame FROM shots s JOIN videos v ON v.id=s.video_id "
                "WHERE v.batch_id=? AND s.frame<>'' ORDER BY s.idx LIMIT 3", (b["id"],))
            b["covers"] = [f["frame"] for f in frames]
        if b.get("kind") in DATED_BOARD_KINDS:
            from .hot_match import publication_matches_board
            samples = db.query(
                "SELECT url,duration,content_type,cover,publish_at,COALESCE(transcript,'')<>'' AS transcript "
                "FROM posts WHERE batch_id=? ORDER BY COALESCE(plays,0) DESC,likes DESC", (b["id"],))
            recent = [row for row in samples if publication_matches_board(
                b["kind"], row["publish_at"], b["created_at"])][:2000]
            b["post_count"] = len(recent)
            b["video_count"] = sum(guess_type(row) == "video" for row in recent)
            b["image_count"] = len(recent) - b["video_count"]
            b["transcript_count"] = sum(bool(row.get("transcript")) for row in recent)
            b["covers"] = [row["cover"] for row in recent if row.get("cover")][:3]
        b["type_label"] = batch_kind(b)
        b["desc"] = (b.get("note") or b.get("keyword") or
                     ("来源：" + (b.get("source") or "本地") + " · " +
                      ("%d 条视频 / %d 条图文" % (b["video_count"], b["image_count"]))))
    return rows


# ---------------------------------------------------------------- 内容库分组
GROUP_DEFS = [
    ("account", "账号作品", "从抖音主页采集的作品，按账号归拢"),
    ("keyword", "关键词采集", "按关键词在抖音搜到的对标样本"),
    ("storyboard", "分镜分析", "FFmpeg 实测切镜，逐镜保留代表帧"),
    ("legacy", "本地样本", "升级批次体系前导入的样本"),
    ("other", "其他批次", "未归类的采集结果"),
]


def _source_group(b):
    kind = (b.get("kind") or "normal").strip()
    src = (b.get("source") or "").strip()
    if kind == 'keyword_search' or kind.startswith('hot_'):
        return 'keyword'
    if kind == "storyboard" or src == "ffmpeg":
        return "storyboard"
    if src == "douyin-web" or kind == "account_posts":
        return "account"
    if src in ("cdp", "collector", "browser"):
        return "keyword"
    if src == "legacy":
        return "legacy"
    return "other"


def _sec_uid(text):
    import re
    m = re.search(r"/user/([A-Za-z0-9_\-]+)", text or "")
    return m.group(1) if m else ""


def _batch_account(b):
    """账号作品批次挂上真实账号资料，内容库卡片直接显示头像/粉丝。"""
    if _source_group(b) != "account":
        return None
    sec = _sec_uid(b.get("source_url") or "")
    row = (db.one("SELECT id,sec_uid,nickname,avatar,unique_id,followers,total_likes,aweme_count,"
                  "homepage,last_sync_at FROM accounts WHERE sec_uid=?", (sec,)) if sec else None)
    if not row and b.get("source_url"):
        row = db.one("SELECT id,sec_uid,nickname,avatar,unique_id,followers,total_likes,aweme_count,"
                     "homepage,last_sync_at FROM accounts WHERE homepage=?",
                     (b.get("source_url") or "",))
    if not row:
        return None
    return dict(row)


HOT_BOARD_KEYS = [
    ('low_fan', '低粉爆款'), ('today_hot', '今日热搜'), ('video_hot', '视频热榜'),
    ('topic_rank', '话题榜'), ('rising_hot', '上升热点'), ('high_like_rate', '高点赞率'),
    ('high_follow_rate', '高涨粉率'), ('trend_rank', '趋势榜'),
]


def hot_board_cards(rows, owner_id):
    """榜单卡只读取当前工作区的采集记录。"""
    from .hot_match import beijing_day

    today = beijing_day(db.now())
    by_id = {b['id']: b for b in rows}
    keys = dict(HOT_BOARD_KEYS)
    runs = db.query(
        "SELECT t.*" + db.TASK_OWNER_JOIN + " WHERE " + db.TASK_OWNER_SQL + "=? "
        "AND t.task_key IN (" + ",".join("?" for _ in keys) + ") "
        "AND t.status IN ('done','error') ORDER BY t.id DESC", (owner_id, *keys))
    selected = {}
    for run in runs:
        key = run['task_key']
        if key == 'today_hot' and beijing_day(run['created_at']) != today:
            continue
        latest = selected.get(key)
        if latest and (latest['batch'] or latest['chart_count']):
            continue
        try:
            data = (json.loads(run['result_json'] or '{}') or {}).get('data') or {}
            params = json.loads(run['params_json'] or '{}') or {}
        except (ValueError, TypeError):
            continue
        music = key == 'music_rank'
        chart_valid = music and data.get('music_source') in ('douyin', 'dataxapi', 'wellbyte')
        chart_count = int(data.get('chart_count') or 0) if chart_valid else 0
        bid = int(data.get('batch_id') or (data.get('preview_batch_id') if music else 0) or 0)
        linked = by_id.get(bid)
        if key == 'today_hot' and linked and beijing_day(linked['created_at']) != today:
            linked = None
        batch = linked if linked and linked['item_count'] and (not music or chart_valid) else None
        hot_words = [str(row['热词']) for row in (data.get('rows') or [])
                     if isinstance(row, dict) and row.get('热词')] if key == 'today_hot' else []
        card = dict(task_key=key, name=keys[key], run_id=run['id'], status=run['status'],
                    run_at=run['created_at'], detail=run['detail'], note=data.get('note') or '',
                    batch=batch, batch_id=batch['id'] if batch else 0,
                    count=batch['item_count'] if batch else 0, chart_count=chart_count,
                    hot_word_count=len(hot_words), hot_words=hot_words[:3],
                    work_collection_error=data.get('work_collection_error') or '',
                    chart_at=data.get('chart_at') or '',
                    music_videos_requested=data.get('music_videos_requested') or
                    (params.get('video_limit', 20) if chart_valid and data.get('song_coverage') else 0))
        card['topic_batch_ids'] = [
            b['id'] for topic in data.get('topic_batches') or []
            if (b := by_id.get(int(topic.get('batch_id') or 0))) and b['item_count']
        ]
        if not latest:
            selected[key] = card
        elif batch or chart_count:
            card.update(latest_run_id=latest['run_id'], latest_at=latest['run_at'],
                        latest_status=latest['status'], topic_batch_ids=latest['topic_batch_ids'])
            if key == 'today_hot' and latest['hot_word_count']:
                card.update(hot_word_count=latest['hot_word_count'], hot_words=latest['hot_words'],
                            work_collection_error=latest['work_collection_error'])
            selected[key] = card
    return [selected.get(key) or dict(task_key=key, name=label, status='none')
            for key, label in HOT_BOARD_KEYS]


def library_overview(compact=False):
    """内容库首页：一份聚合，前端不再自己拼 7 个接口。"""
    ensure_default_batch()
    from . import accounts as accounts_mod

    aid = db.active_owner()
    rows = [batch for batch in list_batches(aid) if batch["kind"] not in ("hot_music_rank", "music_video_samples")]
    latest_analysis, latest_account_report = {}, {}
    for row in db.query(
        "SELECT r.id,r.ref_id,r.kind,r.created_at FROM reports r JOIN batches b ON b.id=r.ref_id "
        "WHERE (r.kind='account_batch' OR (r.kind='batch_insight' AND b.source='douyin-web' AND b.kind='normal')) "
        "AND b.owner_account_id=? AND " + db.REPORT_OWNER_SQL + "=? ORDER BY r.id", (aid, aid)):
        if row["kind"] == "account_batch":
            latest_analysis[row["ref_id"]] = row
        latest_account_report[row["ref_id"]] = row
    for batch in rows:
        if analysis := latest_analysis.get(batch["id"]):
            batch["latest_analysis"] = analysis
    for b in rows:
        b["group"] = _source_group(b)
        if b["group"] == "account" and b["id"] in latest_account_report:
            b["latest_analysis"] = latest_account_report[b["id"]]
        b["item_count"] = (b.get("shot_count") or 0) if b["group"] == "storyboard" \
            else (b.get("post_count") or 0)
        b["unit"] = "个镜头" if b["group"] == "storyboard" else "条"
        b["empty"] = (b["item_count"] or 0) == 0
        if b["group"] == "storyboard" and b["item_count"]:
            b["desc"] = "%d 个镜头 · FFmpeg 实测切镜" % b["item_count"]
        b["account"] = _batch_account(b)
        owner = int((b.get("account") or {}).get("id") or 0)
        if aid and b["group"] == "storyboard":
            import re as _re
            m = _re.search(r"/video/(\d+)(?:[/?#]|$)", b.get("source_url") or "")
            if m:
                authored = db.one("SELECT 1 FROM posts p JOIN batches src ON src.id=p.batch_id "
                                  "WHERE p.url=? AND p.account_id=? AND src.owner_account_id=? "
                                  "AND (src.source='douyin-web' OR src.kind='account_posts') LIMIT 1",
                                  ("https://www.douyin.com/video/" + m.group(1), aid, aid))
                if authored:
                    owner = aid
        b["owner_id"] = owner
        b["scope"] = "self" if aid and owner == aid else "benchmark"

    boards = hot_board_cards(rows, aid)
    account = None
    works = []
    if aid:
        account = accounts_mod.get(aid)
    if account:
        works = db.query(
            "SELECT p.id,p.title,p.cover,p.url,p.likes,p.plays,p.comments,p.collects,"
            "p.shares,p.publish_at,p.duration FROM posts p JOIN batches b ON b.id=p.batch_id "
            "WHERE p.account_id=? AND b.owner_account_id=? "
            "ORDER BY COALESCE(p.likes,0) DESC LIMIT 8", (aid, aid))
    total_posts = db.one("SELECT COUNT(DISTINCT p.url) c FROM posts p JOIN batches b ON b.id=p.batch_id WHERE b.owner_account_id=?", (aid,))["c"]
    real_accounts = db.one("SELECT COUNT(*) c FROM accounts WHERE sec_uid<>''")["c"]
    empty = [b for b in rows if b["empty"]]
    groups = []
    for key, label, note in (() if compact else GROUP_DEFS):
        items = [b for b in rows if b["group"] == key]
        if not items:
            continue
        groups.append({"key": key, "label": label, "note": note, "items": items,
                       "valid": sum(1 for b in items if not b["empty"]),
                       "empty": sum(1 for b in items if b["empty"])})
    return {
        "ok": True,
        "summary": {
            "accounts": real_accounts,
            "posts": total_posts,
            "batches": len(rows) - len(empty),
            "all_batches": len(rows),
            "empty": len(empty),
            "dupes": 0,
            "account_posts": (account or {}).get("works_synced", 0),
            "last_sync_at": (account or {}).get("last_sync_at", ""),
            "sync_age": (account or {}).get("sync_age", ""),
        },
        "account": account,
        "works": works,
        "groups": groups,
        "rows": rows,
        "hot_boards": boards,
        "hot_board_keys": [{"key": k, "name": n} for k, n in HOT_BOARD_KEYS],
    }


def cleanup(merge_dupes=False, drop_empty=True):
    """仅清理当前工作区真正空的批次，兼容旧客户端的合并参数。"""
    deleted = []
    if drop_empty:
        with db.conn() as connection:
            deleted = [dict(row) for row in db.connection_execute(connection,
                "DELETE FROM batches WHERE owner_account_id=? "
                "AND TRIM(COALESCE(kind,''))<>'account_posts' AND TRIM(COALESCE(source,''))<>'douyin-web' "
                "AND NOT EXISTS (SELECT 1 FROM posts p WHERE p.batch_id=batches.id) "
                "AND NOT EXISTS (SELECT 1 FROM videos v WHERE v.batch_id=batches.id) "
                "AND NOT EXISTS (SELECT 1 FROM reports r WHERE r.ref_id=batches.id "
                "AND r.kind IN ('account_batch','batch_insight','shot_report')) "
                "RETURNING name,source", (db.active_owner(),)).fetchall()]
    after = library_overview()["summary"]
    return {"ok": True, "merged": [], "deleted": deleted, "after": after,
            "message": "已清理 %d 个空批次" % len(deleted)}


def batch_posts(batch_id, content_type="", limit=1000, days=0):
    from .hot_match import DATED_BOARD_KINDS, beijing_day, publication_matches_board, publish_date_in_window

    sql = "SELECT * FROM posts WHERE 1=1"
    args = []
    if batch_id:
        sql += " AND batch_id=?"
        args.append(batch_id)
    if content_type in ("video", "image"):
        sql += " AND content_type=?"
        args.append(content_type)
    batch = db.one("SELECT kind,created_at FROM batches WHERE id=?", (batch_id,)) if batch_id else None
    if batch and batch["kind"] == "keyword_search":
        sql += " ORDER BY id ASC LIMIT ?"
    else:
        sql += " ORDER BY COALESCE(plays,0) DESC, likes DESC LIMIT ?"
    dated_board = batch and batch["kind"] in DATED_BOARD_KINDS
    if dated_board or days:
        rows = db.query(sql.removesuffix(" LIMIT ?"), args)
        now = db.now() if days else None
        selected = []
        for row in rows:
            if dated_board and not publication_matches_board(batch['kind'], row['publish_at'], batch['created_at']):
                continue
            if days and not publish_date_in_window(row['publish_at'], now, days):
                continue
            if dated_board:
                row['publish_day'] = beijing_day(row['publish_at'])
            selected.append(row)
            if len(selected) == limit:
                break
        return selected
    args.append(limit)
    return db.query(sql, args)


def _median(vals):
    return statistics.median(vals) if vals else 0


def batch_work_rows(batch_id, content_type=""):
    factor = estimate.ratio()
    return [{**row, **estimate.display_fields(row, factor)}
            for row in batch_posts(batch_id, content_type)]


def _followers(row):
    """抖音接口把作者粉丝数塞在 raw 里，取不到就返回 0（不猜）。"""
    import json as _json
    try:
        raw = _json.loads(row.get("raw") or "{}")
    except (ValueError, TypeError):
        return 0
    if not isinstance(raw, dict):
        return 0
    for k in ("followers", "粉丝数", "follower_count"):
        try:
            v = int(raw.get(k) or 0)
            if v:
                return v
        except (ValueError, TypeError):
            continue
    return 0


def _author(row):
    import json as _json
    try:
        raw = _json.loads(row.get("raw") or "{}")
    except (ValueError, TypeError):
        return ""
    return str(raw.get("nickname") or raw.get("博主") or "")[:24]


def saved_board_ranking(kind, rows):
    metric = {"hot_low_fan": "播放量 ÷ 粉丝数", "hot_video_hot": "播放量",
              "hot_high_like_rate": "点赞率", "hot_high_follow_rate": "涨粉率"}.get(kind)
    if not metric:
        return None
    ranked = []
    for row in rows:
        plays, likes, fans = row.get("plays") or 0, row.get("likes"), _followers(row)
        if (plays <= 0 or (kind == "hot_low_fan" and fans <= 0)
                or (kind == "hot_high_like_rate" and likes is None)):
            continue
        try:
            raw = json.loads(row.get("raw") or "{}")
        except (TypeError, ValueError):
            raw = {}
        follows = raw.get("work_follows") if isinstance(raw, dict) else None
        if kind == "hot_high_follow_rate" and (type(follows) is not int or follows < 0):
            continue
        value = plays / fans if kind == "hot_low_fan" else likes / plays * 100 if kind == "hot_high_like_rate" else (
            follows / plays * 100 if kind == "hot_high_follow_rate" else plays)
        ranked.append({"id": row["id"], "title": row.get("title"), "cover": row.get("cover"),
                       "plays": plays, "likes": likes, "followers": fans or None, "follows": follows,
                       "like_rate": likes / plays * 100 if likes is not None else None, "value": value,
                       "duration": row.get("duration"), "comments": row.get("comments")})
    ranked.sort(key=lambda item: (-item["value"], item["id"]))
    values = [item["value"] for item in ranked]
    return {"metric": metric, "rows": ranked, "total": len(rows), "median": _median(values) if values else None,
            "max": values[0] if values else None, "unit": "倍" if kind == "hot_low_fan" else "%" if kind != "hot_video_hot" else "",
            "method": {"hot_low_fan": "使用已记录播放量和作者粉丝数。", "hot_video_hot": "使用已记录播放量。",
                       "hot_high_like_rate": "点赞数 ÷ 已记录播放量。", "hot_high_follow_rate": "作品新增粉丝 ÷ 已记录播放量。"}[kind]}


def board_work_cards(rows):
    cards = []
    for row in rows:
        card = {key: row.get(key) for key in ("id", "title", "cover", "url", "plays", "likes", "comments",
                                               "collects", "shares", "duration", "publish_at")}
        try:
            raw = json.loads(row.get("raw") or "{}")
        except (TypeError, ValueError):
            raw = {}
        raw = raw if isinstance(raw, dict) else {}
        card.update(author=str(raw.get("nickname") or raw.get("博主") or ""), followers=_followers(row) or None,
                    follows=raw.get("work_follows"), hot_word=raw.get("_hot_word"), source=raw.get("search_source"))
        cards.append(card)
    return cards


def build(batch_id, content_type="", metric="plays", topn=5, days=0):
    if metric not in dashboard.LABEL:
        metric = "plays"
    ensure_default_batch()
    all_rows = batch_posts(batch_id, "", 2000, days=days)
    rows = batch_posts(batch_id, content_type, 2000, days=days) if content_type else all_rows
    batch = db.one("SELECT * FROM batches WHERE id=?", (batch_id,)) if batch_id else None
    from .hot_match import DATED_BOARD_KINDS, beijing_day, publish_date_in_window
    if batch and batch["kind"] in DATED_BOARD_KINDS:
        batch["publish_day"] = beijing_day(batch["created_at"])
        batch["publish_window_days"] = 1 if batch["kind"] == "hot_today_hot" else 7
    saved_ranking = saved_board_ranking(batch["kind"], rows) if batch else None
    hidden_by_board = 0
    if batch and batch["kind"] in DATED_BOARD_KINDS:
        raw_count = db.one("SELECT COUNT(*) AS n FROM posts WHERE batch_id=?", (batch_id,))["n"]
        hidden_by_board = max(0, int(raw_count) - len(all_rows))

    requested_metric = metric
    metric_note = ""
    factor = estimate.ratio()
    rows = [{**r, "recorded_plays": r.get("plays"), **estimate.display_fields(r, factor)} for r in rows]
    for r in rows:
        r["plays"] = r["display_plays"] or None
    recorded = sum((r["recorded_plays"] or 0) > 0 for r in rows)
    estimated = sum(r["play_estimated"] for r in rows)
    play_estimated = estimated > 0
    play_available = (recorded + estimated) > 0
    if rows and metric == "plays" and not play_available:
        metric = "likes"
        metric_note = "抖音网页版不返回播放量，已自动改用点赞量排序。"

    base_key = "recorded_plays" if recorded else "plays" if play_available else "likes"
    base_values = [r[base_key] for r in rows if r.get(base_key) is not None
                   and (base_key != "recorded_plays" or r[base_key] > 0)]
    base_median = _median(base_values)
    hit_line = base_median * 3
    hits = [r for r in rows
            if base_median > 0 and float(r.get(base_key, 0) or 0) >= hit_line]
    hits.sort(key=lambda r: float(r.get(base_key, 0) or 0), reverse=True)

    def rate(r, field):
        plays = r["recorded_plays"] or 0
        count = r.get(field)
        return count / plays * 100 if plays > 0 and count is not None else None

    def rate_kpi(label, field, count_label):
        values = [value for r in rows if (value := rate(r, field)) is not None]
        return {"label": label, "value": "%.2f" % _median(values) if values else "未提供",
                "unit": "%" if values else "", "sub": "%s ÷ 实采播放，%d 条可算" % (count_label, len(values))}

    computable = recorded + estimated
    if play_available:
        kpis = [
            {"label": "播放中位数", "value": dashboard.wan(base_median), "unit": "",
             "sub": "以实采播放量计算" if recorded else "以估算播放量计算"},
            {"label": "爆款", "value": str(len(hits)), "unit": "条",
             "sub": "播放 ≥ 中位数 3 倍（%s）" % (dashboard.short(hit_line) if hit_line else "—")},
            rate_kpi("点赞率中位数", "likes", "点赞"),
            rate_kpi("收藏率中位数", "collects", "收藏"),
        ]
    else:
        kpis = [
            {"label": "点赞中位数", "value": dashboard.wan(base_median), "unit": "",
             "sub": "平台不公开播放量，改看点赞"},
            {"label": "爆款", "value": str(len(hits)), "unit": "条",
             "sub": "点赞 ≥ 中位数 3 倍（%s）" % (dashboard.short(hit_line) if hit_line else "—")},
            {"label": "收藏中位数", "value": dashboard.wan(
                _median([r["collects"] for r in rows if r.get("collects") is not None])), "unit": "",
             "sub": "观众留着以后看的量"},
            {"label": "评论中位数", "value": dashboard.wan(
                _median([r["comments"] for r in rows if r.get("comments") is not None])), "unit": "",
             "sub": "互动意愿的直接信号"},
        ]

    ranked = sorted((r for r in rows if r.get(metric) is not None), key=lambda r: r[metric], reverse=True)[:topn]
    maxv = max([float(r.get(metric, 0) or 0) for r in ranked] or [1]) or 1
    top = []
    for i, r in enumerate(ranked, 1):
        d = int(r.get("duration", 0) or 0)
        top.append({
            "rank": i, "id": r["id"], "title": r.get("title", ""),
            "cover": r.get("cover", ""), "url": r.get("url", ""),
            "type": guess_type(r), "type_label": "视频" if guess_type(r) == "video" else "图文 · 1 张",
            "publish_at": r.get("publish_day") or (r.get("publish_at") or "")[:10],
            "plays": r.get("plays", 0), "likes": r.get("likes", 0),
            "comments": r.get("comments", 0), "collects": r.get("collects", 0),
            "shares": r.get("shares", 0),
            "duration_text": "%02d:%02d" % (d // 60, d % 60) if d else "—",
            "primary_text": dashboard.short(r.get(metric, 0)),
            "percent": round(float(r.get(metric, 0) or 0) / maxv * 100, 1),
        })

    distribution = []
    for b in BUCKETS:
        n = 0
        for r in rows:
            v = r.get(metric)
            if v is None:
                continue
            if v >= b["min"] and (b["max"] is None or v < b["max"]):
                n += 1
        distribution.append({"key": b["key"], "label": b["label"], "count": n})

    def leaders(field, n=4):
        out = []
        if play_available:
            for r in rows:
                value = rate(r, field)
                if value is not None:
                    out.append({"title": r.get("title", ""),
                                "percent": round(value, 2),
                                "id": r["id"]})
            return sorted(out, key=lambda x: x["percent"], reverse=True)[:n]
        vals = [float(r.get(field, 0) or 0) for r in rows]
        top_v = max(vals or [0]) or 1
        for r in rows:
            v = float(r.get(field, 0) or 0)
            if v > 0:
                out.append({"title": r.get("title", ""), "percent": round(v / top_v * 100, 1),
                            "id": r["id"], "raw": v})
        return sorted(out, key=lambda x: x.get("raw", 0), reverse=True)[:n]

    # 榜单表格：排名 / 进度条 / 各口径指标，全部来自本批真实字段，缺的显示「未提供」
    ranked_all = sorted(rows, key=lambda r: (r.get(metric) is not None, r.get(metric) or 0), reverse=True)
    max_rank_v = float(ranked_all[0].get(metric, 0) or 0) if ranked_all else 0
    ranking = []
    for i, r in enumerate(ranked_all[:200], 1):
        v = float(r.get(metric, 0) or 0)
        plays_v = r.get("plays")
        likes_v = r.get("likes")
        like_rate = rate(r, "likes")
        dd = int(r.get("duration", 0) or 0)
        ranking.append({
            "rank": i, "id": r["id"], "title": r.get("title", ""),
            "cover": r.get("cover", ""), "url": r.get("url", ""),
            "author": _author(r),
            "value": v, "value_text": dashboard.short(v) if r.get(metric) is not None else "未提供",
            "percent": round(v / max_rank_v * 100, 1) if max_rank_v else 0,
            "plays": plays_v, "likes": likes_v,
            "comments": r.get("comments"), "collects": r.get("collects"), "shares": r.get("shares"),
            "like_rate": round(like_rate, 2) if like_rate is not None else None,
            "followers": _followers(r),
            "publish_at": r.get("publish_day") or (r.get("publish_at") or "")[:10],
            "duration_text": "%02d:%02d" % (dd // 60, dd % 60) if dd else "—",
        })

    formula = {
        "metric": dashboard.LABEL[metric],
        "sample": len(rows),
        "median": dashboard.short(base_median),
        "hit_line": dashboard.short(hit_line),
        "rule": "列表按%s从高到低排；爆款线取中位数的 3 倍，本次是 %s。" % (
            dashboard.LABEL[metric], dashboard.short(hit_line)),
        "missing": ("" if not rows or play_available else
                    "播放量、点赞率、涨粉率需要播放量做分母，抖音网页接口不返回，"
                    "表格里显示为「未提供」，不做估算。"),
    }

    account = _batch_account(batch) if batch else None
    account_kpis = []
    if account:
        recent = [row for row in rows if publish_date_in_window(row.get("publish_at"), batch["created_at"], 30)]
        recent_recorded = [row["recorded_plays"] for row in recent if (row["recorded_plays"] or 0) > 0]
        recent_plays = recent_recorded or [row["plays"] for row in recent if (row.get("plays") or 0) > 0]
        ratio = [row["collects"] / row["likes"] for row in rows
                 if (row.get("likes") or 0) > 0 and row.get("collects") is not None]
        account_kpis = [
            {"label": "近 30 天发布", "value": len(recent), "unit": "条", "sub": "以批次保存日为基准"},
            {"label": "近 30 天播放中位数", "value": dashboard.wan(_median(recent_plays)) if recent_plays else "未提供",
             "unit": "", "sub": ("%d 条可算" % len(recent_plays)) + (" · 估算" if recent_plays and not recent_recorded else "")},
            next(kpi for kpi in kpis if kpi["label"] == "爆款"),
            {"label": "收藏数 ÷ 点赞数", "value": "%.2f" % _median(ratio) if ratio else "未提供",
             "unit": "", "sub": "逐条计算后取中位数 · %d 条可算" % len(ratio)},
        ]
    if not rows:
        formula["rule"] = "所选范围暂无作品，无法计算排名或爆款线。"
        for kpi in [*kpis, *account_kpis]:
            if kpi["label"] == "爆款":
                kpi["sub"] = "所选范围暂无作品"
            elif kpi["label"] != "近 30 天发布":
                kpi.update(value="—", unit="", sub="所选范围暂无作品")
    return {
        "batch": batch, "account": account, "account_kpis": account_kpis, "saved_ranking": saved_ranking,
        "metric": metric, "metric_label": dashboard.LABEL[metric],
        "requested_metric": requested_metric, "play_available": play_available, "play_estimated": play_estimated,
        "metric_note": metric_note,
        "timeline": [{"id": r["id"], "title": r["title"], "date": beijing_day(r.get("publish_at")),
                      "value": int(r.get(metric) or 0)} for r in rows],
        "ranking": ranking, "ranking_total": len(rows), "formula": formula,
        "tabs": METRICS, "content_type": content_type, "days": days,
        "counts": {
            "all": len(all_rows),
            "video": sum(1 for r in all_rows if guess_type(r) == "video"),
            "image": sum(1 for r in all_rows if guess_type(r) == "image"),
            "transcript": sum(1 for r in all_rows if (r.get("transcript") or "").strip() and "\ufffd" not in r["transcript"]),
        },
        "kpis": kpis, "top": top, "distribution": distribution, "hit_count": len(hits),
        "hits": [{"title": r.get("title", ""), "value": dashboard.short(r.get(base_key, 0)),
                  "id": r["id"]} for r in hits[:10]],
        "collect_leaders": leaders("collects"), "like_leaders": leaders("likes"),
        "sample_size": len(rows), "hit_threshold": dashboard.short(hit_line),
        "hidden_by_board": hidden_by_board,
        "median_text": dashboard.short(base_median),
        "note": "图表来自当前已保存批次；切换视图不会重新采集。" +
                ("播放量可用 %d / %d 条（实采 %d 条，估算 %d 条）。比率使用实采播放量，有实采数据时优先用它计算播放中位数。" %
                  (computable, len(rows), recorded, estimated) if play_available else ""),
    }


def post_copy_reports(post_id):
    rows = db.query(
        "SELECT r.* FROM reports r WHERE r.ref_id=? AND r.kind IN ('copy_analysis','copy_rewrite') "
        "AND " + db.REPORT_OWNER_SQL + "=? ORDER BY r.id DESC", (post_id, db.active_owner()))
    reports = {}
    for row in rows:
        kind = row["kind"]
        if kind in reports:
            continue
        report = db.load_report(row)
        payload = report["payload"]
        if not isinstance(payload, dict):
            continue
        usable = payload.get("body") if kind == "copy_rewrite" else (
            payload.get("hook") or payload.get("structure") or payload.get("reusable"))
        if usable:
            reports[kind] = report
    return reports


def post_detail(post_id):
    from . import chinese_text

    row = db.one("SELECT * FROM posts WHERE id=?", (post_id,))
    if not row:
        return None
    row["transcript"] = chinese_text.simplify(row.get("transcript") or "")
    comments = db.query("SELECT id,content,likes,replies,created_at FROM comments WHERE post_url=? "
                        "AND TRIM(content)<>'' ORDER BY likes DESC,id DESC LIMIT 20", (row["url"],)) if row.get("url") else []
    reports = db.query(
        "SELECT r.id,r.kind,r.title,r.engine,r.created_at FROM reports r WHERE r.ref_id=? "
        "AND r.kind IN ('copy_analysis','copy_rewrite','music_analysis') AND " + db.REPORT_OWNER_SQL +
        "=? ORDER BY r.id DESC LIMIT 20", (post_id, db.active_owner()))
    try:
        raw = json.loads(row.get("raw") or "{}")
        images = raw.get("images") or raw.get("图片地址") or []
    except (ValueError, AttributeError):
        images = []
    if isinstance(images, str):
        images = images.split(",")
    if not isinstance(images, list):
        images = []
    batch = db.one("SELECT kind FROM batches WHERE id=?", (row["batch_id"],))
    board_metrics = board_work_cards([row])[0] if (batch or {}).get("kind", "").startswith("hot_") else None
    return {
        "post": row, "batch_kind": (batch or {}).get("kind"), "type": guess_type(row), "comments": comments, "reports": reports,
        **estimate.display_fields(row),
        "board_metrics": board_metrics,
        "copy_reports": post_copy_reports(post_id),
        "video_url": row["video_path"] if row.get("video_path") and os.path.isfile(row["video_path"]) else "",
        "images": [value for value in images if isinstance(value, str) and value.startswith(("https://", "http://"))][:20],
        "transcript": row.get("transcript") or "",
        "comment_note": "本地已保存的评论样本，最多 20 条，按点赞量排序。",
    }


def refresh(batch_id):
    """Re-collect the batch's source and refresh its rows in place.

    The point of this function: a batch shouldn't be a frozen snapshot. Re-running
    the same keyword pulls fresh likes/comments and folds new works into the SAME
    batch, so the ranking / dashboard / insight all move with reality.
    """
    from . import browser

    batch = db.one("SELECT * FROM batches WHERE id=?", (batch_id,))
    if not batch:
        return {"ok": False, "error": "BATCH_NOT_FOUND", "message": "批次不存在"}
    if batch.get("kind") == "keyword_search":
        return {"ok": False, "error": "SEARCH_BATCH",
                "message": "请在「关键词搜索」重新运行，保存符合本次筛选条件的新批次。"}
    if batch.get("kind") == "account_breakdown":
        return {"ok": False, "error": "ACCOUNT_BREAKDOWN_BATCH",
                "message": "这批保存的是本次对标拆解的作品样本。请重新运行对标拆解采集新的样本。"}
    if (batch.get("kind") or "normal") == "storyboard":
        return {"ok": False, "error": "STORYBOARD_BATCH",
                "message": "分镜批次不通过抖音刷新，请重新分析视频。"}
    if (batch.get("kind") or "").startswith("hot_"):
        return {"ok": False, "error": "HOT_BATCH",
                "message": "榜单批次是一次采集的快照，请到「新建任务 → 榜单热点」重新运行这个功能；"
                           "在批次里刷新会把其他排序的结果混进来。"}

    kw = (batch.get("keyword") or "").strip()
    if not kw:
        name = batch.get("name") or ""
        if "·" in name:
            kw = name.split("·", 1)[1].strip()
    if not kw:
        return {"ok": False, "error": "NO_SOURCE",
                "message": "这批没有记录关键词，无法自动刷新。请用「关键词搜索」重新采集一次。"}

    before = db.one("SELECT COUNT(*) c FROM posts WHERE batch_id=?", (batch_id,))["c"]
    limit = max(20, min(before or 20, 50))

    r = browser.collect(mode="keyword_search", keyword=kw, limit=limit, timeout=90)
    if not r.get("ok"):
        return {"ok": False, "error": r.get("error", "COLLECT_FAILED"),
                "message": r.get("note") or r.get("hint") or "采集失败，请稍后重试"}
    if r.get("login_required"):
        return {"ok": False, "error": "LOGIN_REQUIRED",
                "message": r.get("note") or "抖音未登录，无法刷新"}
    if not r.get("rows"):
        return {"ok": False, "error": "NO_ROWS",
                "message": r.get("note") or "这次没有取到新的作品列表"}

    ins = (r.get("ingest") or {}).get("inserted_posts", 0)
    upd = (r.get("ingest") or {}).get("updated_posts", 0)

    # ingest 会顺手建一个新批次；把它的记录挪回原批次，再删掉这个临时批次
    new_bid = (r.get("ingest") or {}).get("batch_id")
    moved = 0
    if new_bid and int(new_bid) != int(batch_id):
        ids = [x["id"] for x in db.query(
            "SELECT id FROM posts WHERE batch_id=?", (new_bid,))]
        for pid in ids:
            db.execute("UPDATE posts SET batch_id=? WHERE id=?", (batch_id, pid))
        db.execute("DELETE FROM batches WHERE id=?", (new_bid,))
        moved = len(ids)

    after = db.one("SELECT COUNT(*) c FROM posts WHERE batch_id=?", (batch_id,))["c"]
    if moved:
        from . import batchinsight
        batchinsight.schedule(batch_id)
    from . import db as _db
    _db.execute("UPDATE batches SET note=? WHERE id=?",
                ("关键词·%s · 最近刷新 %s" % (kw, _db.now().replace("T", " ")[:16]), batch_id))

    return {
        "ok": True, "batch_id": batch_id, "keyword": kw,
        "captured": r.get("captured_responses", 0),
        "inserted": ins, "updated": upd, "moved": moved,
        "before": before, "after": after,
        "elapsed_ms": r.get("elapsed_ms", 0),
        "message": "已刷新：新增 %d 条 / 更新 %d 条，本批共 %d 条" % (ins + moved, upd, after),
    }


def purge(batch_ids):
    """删除指定批次及其作品、评论、视频/分镜行；只删数据，不动账号绑定。"""
    from . import workspace_home

    ids = sorted({int(i) for i in (batch_ids or []) if int(i or 0) > 0})
    if not ids:
        return {"ok": True, "batches": 0, "posts": 0, "videos": 0, "comments": 0}
    q = ",".join("?" * len(ids))
    owners = db.query("SELECT DISTINCT owner_account_id FROM batches WHERE id IN (%s)" % q, ids)
    posts = db.query("SELECT id,url,video_path FROM posts WHERE batch_id IN (%s)" % q, ids)
    vids = db.query("SELECT id,path FROM videos WHERE batch_id IN (%s)" % q, ids)
    urls = [p["url"] for p in posts if p.get("url")]
    for v in vids:
        db.execute("DELETE FROM shots WHERE video_id=?", (v["id"],))
    db.execute("DELETE FROM videos WHERE batch_id IN (%s)" % q, ids)
    db.execute("DELETE FROM posts WHERE batch_id IN (%s)" % q, ids)
    for u in set(urls):
        if not db.one("SELECT id FROM posts WHERE url=? LIMIT 1", (u,)):
            db.execute("DELETE FROM comments WHERE post_url=?", (u,))
    db.execute("DELETE FROM batches WHERE id IN (%s)" % q, ids)
    # 本地文件只删 data/videos 下、确认属于这些批次且没有别的行引用的 mp4
    video_dir = os.path.abspath(os.path.join(db.DATA_DIR, "videos"))
    removed_files = 0
    for path in {p.get("video_path") for p in posts} | {v.get("path") for v in vids}:
        if not path:
            continue
        full = os.path.abspath(path)
        if not full.startswith(video_dir + os.sep) or not os.path.isfile(full):
            continue
        if db.one("SELECT id FROM posts WHERE video_path=? LIMIT 1", (full,)) or \
           db.one("SELECT id FROM videos WHERE path=? LIMIT 1", (full,)):
            continue
        try:
            os.remove(full)
            removed_files += 1
        except OSError:
            pass
    for row in owners:
        workspace_home.invalidate_summary(row["owner_account_id"])
    return {"ok": True, "batches": len(ids), "posts": len(posts),
            "videos": len(vids), "comments": len(urls), "files": removed_files}


def clear_account(account_id):
    """清空某个账号工作区的全部素材（批次归属它 + 作品归属它）。"""
    aid = int(account_id or 0)
    if not aid:
        return {"ok": False, "error": "NO_ACCOUNT"}
    ids = {b["id"] for b in db.query(
        "SELECT id FROM batches WHERE owner_account_id=?", (aid,))}
    return purge(ids)
