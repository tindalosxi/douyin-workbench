"""首页、账号兴趣与工作台集成契约。"""
import datetime
import json
import re
import unicodedata
from collections import Counter
from threading import Lock
from urllib.parse import quote, urlsplit, urlunsplit

from . import account_preferences, accounts, analyzers, batchinsight, batches, db, profiles, tasks, topiclab
from .collectors import normalize_row
from .hot_match import publication_matches_board


def _http_url(value):
    value = str(value or "").strip()
    try:
        url = urlsplit(value)
        return value if url.scheme in ("http", "https") and url.hostname else ""
    except ValueError:
        return ""


def _work_key(row):
    url = _http_url(row["url"])
    if url:
        parts = urlsplit(url)
        item = re.fullmatch(r"/(?:video|note)/(\d+)/?", parts.path)
        if item and parts.hostname in {"www.douyin.com", "douyin.com", "m.douyin.com"}:
            return "douyin:" + item[1]
        return "url:" + urlunsplit(parts._replace(fragment=""))
    return "post:" + str(row["id"])


def _creator(row):
    try:
        raw = json.loads(row.get("raw") or "{}")
    except ValueError:
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    fields = normalize_row(raw)
    nested = raw.get("author")
    nested = nested if isinstance(nested, dict) else {}
    sec = str(fields.get("author_sec_uid") or nested.get("sec_uid") or "").strip()
    account_sec = row.get("creator_sec") or ""
    if not re.fullmatch(r"[\w=-]{8,220}", sec, flags=re.ASCII):
        sec = account_sec if not sec else ""
    if not sec:
        return None
    name = fields.get("nickname")
    if not isinstance(name, str):
        name = ""
    name = name or nested.get("nickname") or (row.get("creator_name") if sec == account_sec else "") or "抖音创作者"
    return {"key": "douyin:" + sec, "name": str(name)[:100],
            "url": "https://www.douyin.com/user/" + quote(sec, safe=""),
            "avatar": _http_url(row.get("creator_avatar")) if sec == account_sec else ""}


def _post_summary(row, creator):
    return {"id": row["id"], "key": _work_key(row), "title": (row["title"] or "未命名作品")[:240],
            "url": _http_url(row["url"]), "cover": row.get("cover") or "",
            "author": (creator or {}).get("name", ""), "likes": row["likes"] or 0,
            "publish_at": (row.get("publish_at") or "")[:10]}


def workspace_rows(owner, post_id=None):
    query = """SELECT p.*,b.kind AS batch_kind,b.name AS batch_name,b.created_at AS batch_created,
                      a.sec_uid AS creator_sec,a.nickname AS creator_name,a.avatar AS creator_avatar
               FROM posts p JOIN batches b ON b.id=p.batch_id LEFT JOIN accounts a ON a.id=p.account_id
               WHERE b.owner_account_id=?"""
    args = (owner,)
    if post_id is not None:
        query += " AND p.id=?"
        args += (post_id,)
    return [r for r in db.query(query + " ORDER BY p.id DESC", args)
            if publication_matches_board(r["batch_kind"], r["publish_at"], r["batch_created"])]


def _interest_items(owner, kind):
    return db.query("SELECT target_key,payload,created_at FROM workspace_interests "
                    "WHERE owner_account_id=? AND kind=? ORDER BY created_at DESC,rowid DESC", (owner, kind))


def _saved(owner, kind, key):
    return bool(db.one("SELECT 1 FROM workspace_interests WHERE owner_account_id=? AND kind=? AND target_key=?",
                       (owner, kind, key)))


def post_state(owner, row):
    key = _work_key(row)
    creator = _creator(row) if "creator_sec" in row else None
    return {"saved": _saved(owner, "work", key), "creator": creator,
            "following": bool(creator and _saved(owner, "creator", creator["key"]))}


def _batch_creator(owner, account):
    if not account or account["id"] == owner:
        return None
    sec = account["sec_uid"] or ""
    if not re.fullmatch(r"[\w=-]{8,220}", sec, flags=re.ASCII):
        return None
    return _creator({"creator_sec": sec, "creator_name": account["nickname"], "creator_avatar": account["avatar"]})


def batch_creator_state(owner, account):
    creator = _batch_creator(owner, account)
    if creator:
        return {"creator": creator, "following": _saved(owner, "creator", creator["key"])}
    return None


def interest_lists(owner, rows, limit=None):
    saved = {kind: _interest_items(owner, kind) for kind in ("work", "creator")}
    works, creators, counts = {}, {}, Counter()
    work_keys = {item["target_key"] for item in saved["work"]}
    creator_keys = {item["target_key"] for item in saved["creator"]}
    for row in rows if work_keys or creator_keys else ():
        key = _work_key(row)
        creator = _creator(row) if key in work_keys or creator_keys else None
        if key in work_keys and key not in works:
            works[key] = _post_summary(row, creator)
        if creator and creator["key"] in creator_keys:
            creators.setdefault(creator["key"], creator)
            counts[creator["key"]] += 1
    work_items = []
    for item in saved["work"][:limit]:
        key = item["target_key"]
        work_items.append({**(works.get(key) or {**json.loads(item["payload"]), "id": None}),
                           "saved_at": item["created_at"]})
    creator_items = []
    for item in saved["creator"][:limit]:
        key = item["target_key"]
        creator_items.append({**(creators.get(key) or json.loads(item["payload"])), "work_count": counts[key]})
    return {"works": work_items, "creators": creator_items,
            "work_count": len(saved["work"]), "creator_count": len(saved["creator"])}


def change_interest(owner, body):
    result = _change_interest(owner, body)
    invalidate_summary(owner)
    return result


def topic_library(owner):
    rows = workspace_rows(owner)
    interests = interest_lists(owner, rows)
    works = interests["works"]
    by_id = {row["id"]: row for row in rows}
    for work in works:
        if row := by_id.get(work["id"]):
            work.update({key: row[key] for key in ("plays", "comments", "collects", "shares", "duration", "batch_name")})
    batches_by_id = {}
    for row in rows:
        batches_by_id.setdefault(row["batch_id"], []).append(row)
    saved_batches = []
    for saved in db.query("SELECT b.id,b.name,s.saved_at FROM saved_topic_batches s JOIN batches b "
                          "ON b.id=s.batch_id WHERE s.owner_account_id=? AND b.owner_account_id=? "
                          "ORDER BY s.saved_at DESC,b.id DESC", (owner, owner)):
        posts = batches_by_id.get(saved["id"], [])
        saved_batches.append({**saved, "count": len(posts), "cover": next((p["cover"] for p in posts if p["cover"]), "")})
    return {"ok": True, "owner_id": owner, "works": works, "batches": saved_batches, "creators": interests["creators"],
            "topics": db.query("SELECT id,title,angle,hook,score,saved_at FROM topics WHERE owner_account_id=? "
                               "AND saved_at IS NOT NULL ORDER BY saved_at DESC,id DESC LIMIT 100", (owner,))}


def save_topic_batch(owner, batch_id, enabled):
    if type(enabled) is not bool:
        raise ValueError("请选择收藏或取消收藏。")
    with db.conn() as connection:
        db.begin(connection)
        if not db.connection_execute(connection, "SELECT 1 FROM batches WHERE owner_account_id=? AND id=?",
                                     (owner, batch_id)).fetchone():
            raise LookupError("当前工作区找不到这个批次。")
        if enabled:
            db.connection_execute(connection, "INSERT OR IGNORE INTO saved_topic_batches VALUES(?,?,?)",
                                  (owner, batch_id, db.now()))
        else:
            db.connection_execute(connection, "DELETE FROM saved_topic_batches WHERE owner_account_id=? AND batch_id=?",
                                  (owner, batch_id))
    return {"ok": True, "enabled": enabled}


def recommend_from_favorites(owner, *, limit=8, **options):
    rows = workspace_rows(owner)
    work_keys = {item["target_key"] for item in _interest_items(owner, "work")}
    creator_keys = {item["target_key"] for item in _interest_items(owner, "creator")}
    batch_ids = {item["batch_id"] for item in db.query(
        "SELECT batch_id FROM saved_topic_batches WHERE owner_account_id=?", (owner,))}
    ids = {row["id"] for row in rows if row["batch_id"] in batch_ids or _work_key(row) in work_keys}
    if creator_keys:
        ids.update(row["id"] for row in rows if (creator := _creator(row)) and creator["key"] in creator_keys)
    if not ids:
        return {"ok": True, "topics": [], "sample": 0, "message": "先收藏作品或批次，也可以关注已有入库作品的创作者。"}
    return topiclab.recommend(limit=limit, source_ids=ids, **options)


def _change_interest(owner, body):
    if type(body.get("owner_id")) is not int or body["owner_id"] != owner:
        raise ValueError("当前账号已切换，请刷新后重试。")
    kind, enabled = body.get("kind"), body.get("enabled")
    if kind not in ("work", "creator") or type(enabled) is not bool:
        raise ValueError("收藏或关注参数无效。")
    if type(body.get("post_id")) is int and body["post_id"] > 0:
        rows = workspace_rows(owner, body["post_id"])
        if not rows:
            raise LookupError("当前工作区找不到这条作品。")
        row = rows[0]
        creator = _creator(row)
        target = _post_summary(row, creator) if kind == "work" else creator
        if target is None:
            raise ValueError("这条记录没有可识别的创作者主页。")
        key = target["key"]
    elif kind == "creator" and type(body.get("batch_id")) is int and body["batch_id"] > 0:
        batch = db.one("SELECT * FROM batches WHERE id=? AND owner_account_id=?", (body["batch_id"], owner))
        if not batch:
            raise LookupError("当前工作区找不到这个批次。")
        target = _batch_creator(owner, batches._batch_account(batch))
        if target is None:
            raise ValueError("这个批次没有可关注的创作者。")
        key = target["key"]
    elif not enabled and isinstance(body.get("key"), str):
        target, key = None, body["key"]
    else:
        raise ValueError("请从当前工作区的作品添加收藏或关注。")
    if enabled:
        db.execute("INSERT OR IGNORE INTO workspace_interests VALUES(?,?,?,?,?)",
                   (owner, kind, key, json.dumps(target, ensure_ascii=False), db.now()))
    else:
        db.execute("DELETE FROM workspace_interests WHERE owner_account_id=? AND kind=? AND target_key=?",
                   (owner, kind, key))
    return {"enabled": enabled, "key": key}


def creator_detail(owner, key):
    saved = next((item for item in _interest_items(owner, "creator") if item["target_key"] == key), None)
    if not saved:
        raise LookupError("当前工作区尚未关注这位创作者。")
    creator, works = json.loads(saved["payload"]), {}
    for row in workspace_rows(owner):
        current = _creator(row)
        if current and current["key"] == key:
            if not works:
                creator = current
            works.setdefault(_work_key(row), _post_summary(row, current))
    return {"creator": creator, "works": list(works.values())}


def _analyzed(owner, rows):
    reports = db.query(
        "SELECT r.id,r.kind,r.ref_id,r.payload FROM reports r WHERE r.kind IN "
        "('copy_analysis','batch_insight','account_batch','shot_report') AND "
        + db.REPORT_OWNER_SQL + "=? AND json_valid(r.payload) AND json_type(r.payload)='object' ORDER BY r.id DESC",
        (owner,))
    by_post, by_batch, by_url = {}, {}, {}
    for report in reports:
        kind, source = report["kind"], report["ref_id"]
        payload = json.loads(report["payload"])
        if kind == "copy_analysis":
            by_post.setdefault(source, report)
        elif kind == "shot_report":
            if type(payload.get("source_post")) is int:
                by_post.setdefault(payload["source_post"], report)
            by_batch.setdefault(source, report)
        else:
            if kind == "batch_insight" and not batchinsight.saved_report_matches_batch({**report, "payload": payload}):
                continue
            # 只采用报告实际引用的作品，避免把同批后来补入的作品算成已分析。
            citations = payload.get("citations") or []
            if kind == "account_batch":
                document = payload.get("report_document")
                citations = document.get("references", []) if isinstance(document, dict) else []
            for item in citations if isinstance(citations, list) else ():
                if isinstance(item, dict) and type(item.get("id")) is int:
                    by_post.setdefault(item["id"], report)
    evidence = {}
    for row in rows:
        report = by_post.get(row["id"])
        if report and _http_url(row["url"]):
            by_url.setdefault(_work_key(row), report)
    for batch_id, report in by_batch.items():
        source = db.one("SELECT source_url FROM batches WHERE id=? AND owner_account_id=?", (batch_id, owner))
        if source and _http_url(source["source_url"]):
            by_url.setdefault(_work_key({"url": source["source_url"]}), report)
    for row in rows:
        key = _work_key(row)
        report = by_post.get(row["id"]) or by_url.get(key)
        if report:
            evidence.setdefault(key, (row, report))
    return evidence


_HOME_TOPIC_PAGE_SIZE = 4
_HOME_TOPIC_MAX_ITEMS = _HOME_TOPIC_PAGE_SIZE * 10

_HOME_TOPIC_SUBJECTS = (
    ("账号复盘", r"复盘|发布表现回顾"),
    ("账号拆解", r"账号拆解|账号分析|对标拆解|博主.{0,8}拆解|拆解.{0,8}(?:账号|博主)"),
    ("文案改写", r"文案改写|改写文案|文案仿写|仿写文案"),
    ("口播写作", r"写口播|口播稿|口播脚本"),
    ("分镜制作", r"分镜|镜头脚本"),
    ("选题策划", r"选题"),
    ("评论分析", r"评论分析|评论区.{0,8}(?:需求|反馈)|分析评论"),
)

_HOME_TOPIC_ANGLES = (
    ("「{focus}」先做哪一步？", "第一镜先展示结果，再演示一个观众能照做的步骤。"),
    ("「{focus}」的一个常见疑问", "选一个观众常问的问题，用真实例子讲清做法和适用条件。"),
    ("「{focus}」的两种做法怎么选？", "固定一个场景，在相同条件下比较两种做法。"),
    ("「{focus}」容易卡在哪？", "先拍一个常见错误，再用正确做法和一条自查标准收尾。"),
)


def _home_subject_signature(subject):
    title = unicodedata.normalize("NFKC", subject).casefold()
    normalized = re.sub(r"[\W_]+", "", title)
    terms = set(title.split())
    terms.update(normalized[i:i + 2] for i in range(len(normalized) - 1))
    return normalized, terms


def _home_topic_idea(item, focus, audience, goal, index):
    title, shot = _HOME_TOPIC_ANGLES[index % len(_HOME_TOPIC_ANGLES)]
    audience_label = f"给{audience[:24]}看。" if audience else ""
    angle = f"{audience_label}围绕「{focus}」拍摄。{shot}"
    if any(word in goal for word in ("转化", "成交", "咨询", "下单")):
        angle += "结尾给出一个明确的下一步。"
    return {**item, "title": title.format(focus=focus), "angle": angle}


def _topic_page(items, page):
    items = items[:_HOME_TOPIC_MAX_ITEMS]
    if page is None:
        return {"items": items}
    size = _HOME_TOPIC_PAGE_SIZE
    pages = (len(items) + size - 1) // size
    page = page % pages if pages else 0
    start = page * size
    return {"items": items[start:start + size], "page": page, "pages": pages}


def _starter_topics(evidence, own, page):
    recent = own["works_30d"]
    signal = f"近 30 天已同步 {recent} 条作品" if recent else "近 30 天未同步到发布记录"
    angles = [
        ("拍一条入门演示", "选一个观众可以马上照做的动作。第一镜先展示结果，再用两步演示过程。"),
        ("回答一个真实疑问", "选一个你经常被问到的问题。用一个真实例子说明怎么做，以及什么时候不适用。"),
        ("设计一次可比较的实拍", "挑一个容易混淆的选项，用同样的条件做对比，让观众直接看到差别。"),
        ("拆解一个常见误区", "先展示误区出现的具体场景，再拍一次正确操作，最后给出一个自查办法。"),
    ]
    ranked = sorted(evidence.values(), key=lambda entry: (
        entry[1]["kind"] in ("copy_analysis", "shot_report"), entry[0]["likes"] or 0, entry[0]["id"]), reverse=True)
    sources = {}
    for row, report in ranked:
        sources.setdefault(report["id"], (row, report))
        if len(sources) >= 12:
            break
    items = []
    for index, (row, report) in enumerate(sources.values()):
        title, angle = angles[index % len(angles)]
        items.append({"title": title, "angle": angle,
                      "reasons": [signal, "参考内容库已保存的分析，结合自己的方向选用"],
                      "source": _post_summary(row, _creator(row)), "report_id": report["id"], "report_kind": report["kind"]})
    return {**_topic_page(items, page), "sample": len(evidence), "mode": "account_diagnosis"}


def _topics(context, evidence, interests, own, page):
    position, audience = context.get("position", ""), context.get("audience", "")
    goal = context.get("goal", "")
    explicit = context.get("keywords", [])
    by_interest = {row["key"] for row in interests["works"]}
    follows = {row["key"] for row in interests["creators"]}
    recent_titles = context.get("sample_titles", [])
    extracted = analyzers.keywords([position, audience, goal, context.get("product", ""), *recent_titles], 12)
    terms = list(dict.fromkeys([*explicit, *extracted]))
    terms = [term for term in terms if len(term) >= 2 and not term.isdigit()]
    if not evidence:
        return {"items": [], "page": 0, "pages": 0, "message": "内容库暂无带分析报告的作品。完成一条文案分析或批次解读后，即可从已有分析生成选题。"}
    if not terms and not by_interest and not follows and not context.get("preferences"):
        if own:
            return _starter_topics(evidence, own, page)
        return {"items": [], "page": 0, "pages": 0, "message": "填写账号定位或目标受众，也可以先收藏几条参考作品，工作台会按这些线索筛选选题。"}
    candidates = []
    for key, (row, report) in evidence.items():
        creator = _creator(row)
        haystack = " ".join([row["title"] or "", row["batch_name"] or "", (row["transcript"] or "")[:2000],
                             report["payload"][:4000]]).casefold()
        matched = [term for term in terms if term.casefold() in haystack]
        favorite = key in by_interest
        following = bool(creator and creator["key"] in follows)
        affinity = account_preferences.affinity(context, " ".join([
            row["title"] or "", row["batch_name"] or "", (row["transcript"] or "")[:1000]]))
        if not (matched or favorite or following or affinity):
            continue
        score = affinity + sum(5 if term in explicit else 2 for term in matched)
        score += 8 * favorite + 6 * following
        subject = topiclab._clean(row["title"], 65) or (matched or ["从参考案例入手"])[0]
        labeled_terms = [term for term in matched if term in explicit] or matched[:1]
        reasons = (["命中账号关键词 " + "、".join(labeled_terms[:3])] if labeled_terms else [])
        if affinity and not labeled_terms:
            preferred = [item["topic"] for item in context.get("preferences", [])
                         if account_preferences.affinity({"preferences": [item]}, haystack)]
            if preferred:
                reasons.append("符合常用方向 " + "、".join(preferred[:2]))
        if favorite:
            reasons.append("来自你的作品收藏")
        if following:
            reasons.append("来自你关注的创作者")
        if audience:
            reasons.append("面向" + audience[:42])
        if goal:
            reasons.append("运营目标 · " + goal[:42])
        cadence_gap = bool(context.get("account_id")) and own.get("works_30d", 0) == 0
        if cadence_gap:
            reasons.append("近 30 天未同步到发布记录，适合先拍短片")
        candidates.append((score, row["likes"] or 0, row["id"], subject, {
            "reasons": reasons,
            "source": _post_summary(row, creator), "report_id": report["id"], "report_kind": report["kind"],
        }))
    ranked = sorted(candidates, key=lambda c: c[:3], reverse=True)
    picks, signatures = [], []
    while ranked and len(picks) < _HOME_TOPIC_MAX_ITEMS:
        deferred, selected_topics = [], set()
        added = 0
        for index, candidate in enumerate(ranked):
            _, _, _, subject, item = candidate
            subject_key = next((label for label, pattern in _HOME_TOPIC_SUBJECTS if re.search(pattern, subject)), "")
            if subject_key and subject_key in selected_topics:
                deferred.append(candidate)
                continue
            title_key, terms = _home_subject_signature(subject)
            if any(title_key == prior or (len(terms) >= 4 and len(other) >= 4
                   and len(terms & other) >= 0.72 * len(terms | other)) for prior, other in signatures):
                continue
            signatures.append((title_key, terms))
            if subject_key:
                selected_topics.add(subject_key)
            focus = subject_key or subject[:24].rstrip("，。！？、： ") or "从参考案例入手"
            picks.append(_home_topic_idea(item, focus, audience, goal, added))
            added += 1
            if added == _HOME_TOPIC_PAGE_SIZE:
                deferred.extend(ranked[index + 1:])
                break
        if added < _HOME_TOPIC_PAGE_SIZE:
            break
        ranked = deferred
    return {**_topic_page(picks, page), "sample": len(evidence),
            "message": "" if picks else "已有分析暂未匹配你的定位或兴趣。完善运营资料，或收藏与你方向相近的已分析作品。"}


_SUMMARY_CACHE = {}
_SUMMARY_TTL = 60
_SUMMARY_LOCK = Lock()
_SUMMARY_REVISION = 0


def summary(owner, page=0, *, overview_only=False):
    """同一账号的推荐共用排序结果，切页只取所需选题。"""
    key = (db.DB_PATH, int(owner or 0), overview_only)
    now = datetime.datetime.now().timestamp()
    with _SUMMARY_LOCK:
        hit = _SUMMARY_CACHE.get(key)
        revision = _SUMMARY_REVISION
    if hit and now - hit[0] < _SUMMARY_TTL:
        data = hit[1]
    else:
        data = _summary_build(owner, overview_only=overview_only)
        with _SUMMARY_LOCK:
            if revision == _SUMMARY_REVISION:
                if len(_SUMMARY_CACHE) > 200:
                    _SUMMARY_CACHE.clear()
                _SUMMARY_CACHE[key] = (now, data)
    if overview_only:
        return data
    rec = data["recommendations"]
    return {**data, "recommendations": {**rec, **_topic_page(rec["items"], page)}}


def invalidate_summary(owner=0):
    """收藏、关注、账号同步、入库之后调用，保证首页立刻反映变化。"""
    global _SUMMARY_REVISION
    with _SUMMARY_LOCK:
        _SUMMARY_REVISION += 1
        if not owner:
            _SUMMARY_CACHE.clear()
        else:
            for key in [k for k in _SUMMARY_CACHE if k[1] == int(owner)]:
                _SUMMARY_CACHE.pop(key, None)


def change_preference_tag(owner, body):
    context = profiles.active_context(owner)
    key, current = body.get("tag_key"), body.get("topic")
    tags = context.get("preferences") or []
    tag = next((tag for tag in tags if tag["tag_key"] == key and tag["topic"] == current), None)
    if not tag:
        raise LookupError("标签已更新，请重新打开账号定位。")

    action = body.get("action")
    if action == "remove":
        replacement = ""
    elif action == "rename":
        name = body.get("name")
        replacement = name.strip() if isinstance(name, str) else ""
        if not (2 <= len(replacement) <= 24) or any(not char.isprintable() for char in replacement):
            raise ValueError("请输入 2 到 24 个字符的标签名称。")
        normalized = account_preferences._fold(replacement)
        overrides = account_preferences.preference_overrides(owner)
        if any(account_preferences._fold(other["topic"]) == normalized for other in tags if other is not tag) or any(
                value and account_preferences._fold(value) == normalized for old, value in overrides.items() if old != key):
            raise ValueError("已存在同名标签。")
    else:
        raise ValueError("无效的标签操作。")

    if replacement != tag["topic"]:
        changes = [(owner, key, replacement)]
        display_key = account_preferences._fold(tag["topic"])
        if action == "remove" and display_key != key:
            changes.append((owner, display_key, ""))
        con = db.conn()
        with con:
            con.executemany(
                "INSERT INTO workspace_preference_overrides(owner_account_id,topic_key,replacement) VALUES(?,?,?) "
                "ON CONFLICT(owner_account_id,topic_key) DO UPDATE SET replacement=excluded.replacement",
                changes)
        invalidate_summary(owner)
    return {"profile": profiles.active_context(owner)}


def _summary_build(owner, *, overview_only=False):
    rows = workspace_rows(owner)
    account = accounts.get(owner) if owner else None
    saved = interest_lists(owner, rows)
    own = {}
    if account:
        own = {k: account[k] for k in ("id", "nickname", "avatar", "unique_id", "homepage", "last_sync_at",
                "last_sync_status", "last_sync_error", "followers", "total_likes", "aweme_count", "works_synced", "works_30d",
                "avg_likes", "series", "delta")}
    own_rows = {}
    for row in rows:
        if owner and row["account_id"] == owner:
            own_rows.setdefault(_work_key(row), row)
    liked = sorted(own_rows.values(), key=lambda row: row["likes"] or 0, reverse=True)[:3]
    data = {"owner_id": owner, "account": own or None,
            "profile_id": (db.one("SELECT id FROM profiles WHERE account_id=? ORDER BY updated_at DESC,id DESC LIMIT 1",
                                  (owner,)) or {}).get("id"),
            "interests": {**saved, "works": saved["works"][:3], "creators": saved["creators"][:3]},
            "top_works": [_post_summary(row, _creator(row)) for row in liked],
            "recent_scripts": db.query("SELECT r.id,r.title,r.created_at FROM reports r WHERE r.kind='script' "
                                       "AND " + db.REPORT_OWNER_SQL + "=? ORDER BY r.created_at DESC,r.id DESC LIMIT 3", (owner,))}
    if overview_only:
        return data
    evidence = _analyzed(owner, rows)
    context = profiles.active_context(owner, evidence=evidence)
    return {**data, "profile": context,
            "stats": {"library_count": len({_work_key(row) for row in rows}), "analyzed_count": len(evidence)},
            "recommendations": _topics(context, evidence, saved, own, None)}


def admin_status():
    counts = {"queued": 0, "running": 0, "done": 0, "error": 0}
    for row in db.query("SELECT status, COUNT(*) AS count FROM task_runs GROUP BY status"):
        if row["status"] in counts:
            counts[row["status"]] = row["count"]
    return {"schema": "lct.admin-status.v1", "queue": tasks.queue_status(),
            "task_counts": counts}


def host_contract(role):
    """公开给宿主的接入清单，预留操作只作为描述返回。"""
    operations = [
        ("read_identity", "GET", "/api/workspace/v1/identity", "workspace", "available"),
        ("read_home", "GET", "/api/workspace/v1/home", "workspace", "available"),
        ("read_interests", "GET", "/api/workspace/v1/interests", "workspace", "available"),
        ("read_creator", "GET", "/api/workspace/v1/creator", "workspace", "available"),
        ("read_account_context", "GET", "/api/account-context", "workspace", "available"),
        ("read_topics", "GET", "/api/topics", "workspace", "available"),
        ("read_scripts", "GET", "/api/scripts", "workspace", "available"),
        ("read_reviews", "GET", "/api/reviews", "workspace", "available"),
        ("export_ranking_insight", "GET", "/api/workspace/v1/ranking-insights/{id}/export", "workspace", "available"),
        ("export_script", "GET", "/api/workspace/v1/scripts/{id}/video-import", "workspace", "available"),
        ("submit_task", "POST", "/api/tasks/enqueue", "workspace", "reserved"),
        ("read_task", "GET", "/api/task-runs/{id}", "workspace", "reserved"),
        ("read_task_logs", "GET", "/api/task-runs/{id}/logs", "workspace", "available"),
        ("read_library", "GET", "/api/library", "workspace", "reserved"),
    ]
    if role == "admin":
        operations += [
            ("read_operations", "GET", "/api/workspace/v1/admin/status", "instance", "available"),
            ("read_connections", "GET", "/api/workspace/v1/admin/connections", "instance", "available"),
            ("update_connections", "POST", "/api/workspace/v1/admin/connections", "instance", "available"),
            ("test_model_connection", "POST", "/api/workspace/v1/admin/connections/test-model", "instance", "available"),
            ("list_operational_tasks", "GET", "/api/workspace/v1/admin/tasks", "instance", "available"),
            ("read_operational_task_logs", "GET", "/api/workspace/v1/admin/tasks/{id}/logs", "instance", "available"),
            ("read_operational_task_trace", "GET", "/api/workspace/v1/admin/tasks/{id}/trace", "instance", "available"),
            ("lookup_operational_upstream_call", "GET", "/api/workspace/v1/admin/tasks/{id}/upstream/{span_id}", "instance", "available"),
            ("export_canvas_tasks", "POST", "/api/workspace/v1/admin/tasks/canvas-export", "workspace", "available"),
            ("delete_task_records", "POST", "/api/workspace/v1/admin/tasks/bulk-delete", "instance", "available"),
            ("retry_task", "POST", "/api/workspace/v1/admin/tasks/{id}/retry", "workspace", "reserved"),
            ("read_feature_policy", "GET", "/api/workspace/v1/admin/feature-policy", "instance", "reserved"),
            ("update_feature_policy", "PATCH", "/api/workspace/v1/admin/feature-policy", "instance", "reserved"),
            ("preview_manual_data", "POST", "/api/workspace/v1/admin/manual-data/preview", "workspace", "reserved"),
            ("apply_manual_data", "POST", "/api/workspace/v1/admin/manual-data/apply", "workspace", "reserved"),
            ("list_templates", "GET", "/api/workspace/v1/admin/templates", "instance", "reserved"),
            ("save_template", "PUT", "/api/workspace/v1/admin/templates/{key}", "instance", "reserved"),
        ]
    return {
        "schema": "lct.host-contract.v1",
        "role": role,
        "operations": [
            {"key": key, "method": method, "path": path, "scope": scope, "status": status}
            for key, method, path, scope, status in operations
        ],
    }


def canvas_task_export(owner, ids):
    from . import scriptreport

    items, skipped = [], []
    for run_id in ids:
        task = tasks.task_result(run_id).get("task")
        if not task or task["status"] != "done":
            skipped.append(run_id)
            continue
        data = (task.get("result") or {}).get("data") or {}
        if not isinstance(data, dict):
            skipped.append(run_id)
            continue
        assets = []
        if type(data.get("report_id")) is int:
            row = db.one("SELECT r.* FROM reports r WHERE r.id=? AND " + db.REPORT_OWNER_SQL + "=?",
                         (data["report_id"], owner))
            if row and row["kind"] == "script":
                payload = db.load_report(row)["payload"]
                assets.append({"kind": "script", "data": scriptreport.video_payload(row["title"], payload)})
        if type(data.get("batch_id")) is int:
            batch = db.one("SELECT id,name,kind FROM batches WHERE id=? AND owner_account_id=?",
                           (data["batch_id"], owner))
            if batch and batch["kind"] == "storyboard":
                try:
                    assets.append({"kind": "storyboard", "data": storyboard_export(owner, batch["id"])})
                except LookupError:
                    pass
            elif batch:
                posts = db.query(
                    "SELECT id,title,url,content_type,duration,publish_at,transcript "
                    "FROM posts WHERE batch_id=? ORDER BY id LIMIT 201", (batch["id"],))
                if posts:
                    assets.append({"kind": "works", "data": {"batch_id": batch["id"], "title": batch["name"],
                                                               "posts": posts[:200], "truncated": len(posts) > 200}})
        if assets:
            items.append({"task_id": run_id, "task_key": task["task_key"], "assets": assets})
        else:
            skipped.append(run_id)
    return {"schema": "lct.canvas-import.v1", "workspace_id": owner,
            "items": items, "skipped_ids": skipped}


def capabilities():
    specs = {item["key"]: item for item in tasks.specs()}
    auxiliary = {
        "comment_topics": ("评论区选题", [tasks.F("url", "作品链接", "text"), tasks.F("limit", "选题数量", "number", default=15)]),
        "hot_topics": ("榜单内容机会", [tasks.F("limit", "选题数量", "number", default=10)]),
        "music_videos": ("同曲视频", [tasks.F("title", "曲名", "text"), tasks.F("artist", "歌手", "text"),
                                      tasks.F("music_id", "曲目 ID", "text"), tasks.F("limit", "作品数量", "number", default=20),
                                      tasks.F("music_provider", "数据源", "select", options=["抖音", "数井 Wellbyte（消耗 API 点数）"])]),
        "music_analysis": ("音乐分析", [tasks.F("post_id", "作品 ID", "number")]),
    }
    specs.update({key: {"key": key, "title": name, "fields": fields}
                  for key, (name, fields) in auxiliary.items()})
    # 没有公开参数定义的内部处理器和未开放的功能不进入客户端能力清单。
    return {"version": 1, "identity": "/api/workspace/v1/identity", "assistant": {"connected": False, "context": "/api/workspace/v1/home",
            "submit_task": {"method": "POST", "path": "/api/tasks/enqueue",
                            "body": {"key": "<task key>", "params": {}, "owner_id": "<integer>"}},
            "task_result": "/api/task-runs/{id}",
            "tasks": [specs[key] for key in tasks.HANDLERS if key in specs]},
            "resources": {"content_library": "/api/library", "profile": "/api/account-context",
                          "post": "/api/posts/{id}/detail", "reports": "/api/reports",
                          "report": "/api/reports/{id}", "interests": "/api/workspace/v1/interests"},
            "storyboard": {"schema": "lct.storyboard.v1", "export": "/api/batches/{id}/storyboard-export"},
            "ranking_insight": {"schema": "lct.ranking-insight.v1",
                                "export": "/api/workspace/v1/ranking-insights/{report_id}/export",
                                "formats": ["json", "markdown"]}}


def storyboard_export(owner, batch_id):
    batch = db.one("SELECT id,name,source_url FROM batches WHERE id=? AND owner_account_id=? AND kind='storyboard'",
                   (batch_id, owner))
    data = batches.shot_batch(batch_id) if batch else {}
    video = data.get("video")
    if not video or not data["shots"]:
        raise LookupError("当前批次没有可导出的分镜。")
    report = (data.get("report") or {}).get("payload") or {}
    frames = []
    for row in data["shots"]:
        fields = ("id", "idx", "start", "end", "duration", "framing", "motion", "subtitle",
                  "description", "prompt", "ai_visual")
        shot = {key: row[key] for key in fields if key in row}
        shot["representative_frame_url"] = "/" + quote(row["frame"], safe="/") if row.get("frame") else ""
        shot["clip_url"] = f"/api/batches/{batch_id}/shots/{row['id']}/clip"
        frames.append(shot)
    return {"schema": "lct.storyboard.v1", "batch_id": batch_id, "title": batch["name"],
            "source_url": _http_url(batch["source_url"]),
            "video": {key: video.get(key) for key in ("duration", "fps", "width", "height", "transcript")},
            "analysis": {key: report[key] for key in ("title", "markdown", "overview") if key in report},
            "shots": frames}

