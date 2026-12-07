"""使用当前账号的近期行为与内容证据生成可解释的方向权重。"""
import json
import re
import unicodedata
from functools import lru_cache
from collections import Counter, defaultdict
from hashlib import sha256

from . import db

TOPICS = {
    "AI知识": ("ai", "人工智能", "大模型", "chatgpt", "codex", "deepseek", "claude", "workbuddy", "提示词", "智能体"),
    "服装穿搭": ("穿搭", "服装", "女装", "男装", "羽绒服", "面料", "显瘦", "衣服", "羊绒"),
    "电商运营": ("电商", "直播带货", "商品运营", "抖店", "选品", "店铺", "商品详情", "投流"),
    "视频剪辑": ("剪辑", "剪映", "达芬奇", "运镜", "视频调色", "视频转场"),
    "咖啡": ("咖啡", "手冲", "意式浓缩", "咖啡豆"),
    "家居": ("家居", "装修", "收纳", "软装", "全屋定制"),
    "美食": ("美食", "食谱", "做菜", "烹饪", "家常菜"),
    "旅行": ("旅行", "旅游", "攻略", "景点", "自驾"),
    "职业技能": ("职场", "求职", "简历", "面试", "办公技巧"),
    "摄影": ("摄影", "拍摄教程", "人像摄影", "相机", "镜头参数"),
    "运动健身": ("健身", "增肌", "力量训练", "跑步", "瑜伽"),
}
GENERIC = {"抖音", "热门", "上热门", "抖音小助手", "推荐", "日常", "原创", "分享", "学习", "工作台", "视频",
           "今日热点", "抖音热搜", "文案分析", "新手", "教程", "干货", "测试"}


_AFFINITY_CACHE = {}


@lru_cache(maxsize=8192)


def _fold_cached(value):
    return unicodedata.normalize("NFKC", value).casefold()


def _fold(value):
    text = "" if value is None else str(value)
    return _fold_cached(text)


def matches(term, value):
    return _matches_folded(_fold(term).strip(), _fold(value))


def _matches_folded(term, value):
    if not term:
        return False
    if term.isascii() and term.isalnum():
        return bool(re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", value))
    return term in value


def _topics(value):
    value = _fold(value)
    return [topic for topic, aliases in TOPICS.items() if any(_matches_folded(alias, value) for alias in aliases)]


def preference_overrides(owner):
    return {row["topic_key"]: row["replacement"] for row in db.query(
        "SELECT topic_key,replacement FROM workspace_preference_overrides WHERE owner_account_id=?", (owner,))}


def apply_keyword_overrides(terms, overrides):
    """更新由运营资料和作品标签衍生的默认关键词。"""
    out = []
    for term in terms:
        key = _fold(term).strip()
        topic = next((topic for topic, aliases in TOPICS.items() if key in aliases), "")
        label = overrides.get(key, overrides.get(_fold(topic), term))
        if label:
            out.append(label)
    return list(dict.fromkeys(out))


def affinity(context, value):
    """相关性用于默认排序，原指标保留为同分时的次级排序规则。"""
    key = _affinity_key(context, value)
    cached = _AFFINITY_CACHE.get(key)
    if cached is not None:
        return cached
    score = _affinity_uncached(context, value)
    if len(_AFFINITY_CACHE) > 20000:
        _AFFINITY_CACHE.clear()
    _AFFINITY_CACHE[key] = score
    return score


def _affinity_key(context, value):
    prefs = context.get("preferences") or []
    return (db.DB_PATH, str(value or ""), tuple(context.get("keywords") or ()),
            tuple((item["topic"], item["weight"], tuple(item.get("aliases", ()))) for item in prefs))


def _affinity_uncached(context, value):
    value = _fold(value)
    total = sum(12 for term in context.get("keywords", []) if _matches_folded(_fold(term).strip(), value))
    for item in context.get("preferences", []):
        topic = item["topic"]
        aliases = item.get("aliases", TOPICS.get(topic, ()))
        if _matches_folded(_fold(topic), value) or any(_matches_folded(_fold(alias), value) for alias in aliases):
            total += min(item["weight"], 40)
    return total


def _object(raw):
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _signal_topics(text):
    tags = {tag for tag in re.findall(r"#([^\s#]+)", text) if not _topics(tag)}
    return set(_topics(text)) | tags


def _report_activity(owner, workspace_home, work_rows):
    rows = {row["id"]: row for row in work_rows}
    reports = db.query(
        "SELECT r.kind,r.ref_id,r.payload FROM reports r WHERE "
        "r.kind IN ('copy_analysis','copy_rewrite','shot_rewrite','shot_report') AND " +
        db.REPORT_OWNER_SQL + "=? AND CASE WHEN json_valid(r.payload) "
        "THEN LOWER(COALESCE(json_extract(r.payload,'$.automatic'),'0')) NOT IN ('1','true') ELSE true END "
        "ORDER BY r.id DESC LIMIT 120", (owner,))
    seen = set()
    for item in reports:
        kind, ref_id = item["kind"], item["ref_id"]
        payload = _object(item["payload"])
        details = payload.get("source")
        details = details if isinstance(details, dict) else {}
        if kind in {"shot_report", "shot_rewrite"}:
            if kind == "shot_report":
                batch_id = ref_id
            else:
                shot = db.one("SELECT v.batch_id FROM shots s JOIN videos v ON s.video_id=v.id WHERE s.id=?", (ref_id,))
                if not shot:
                    continue
                batch_id = shot["batch_id"]
            batch = db.one("SELECT source_url FROM batches WHERE id=? AND owner_account_id=?", (batch_id, owner))
            if not batch:
                continue
            pid = payload.get("source_post")
            row = rows.get(pid, {}) if type(pid) is int else {}
            video = db.one("SELECT name,transcript FROM videos WHERE batch_id=? ORDER BY id DESC LIMIT 1", (batch_id,)) or {}
            url = batch["source_url"] or row.get("url") or ""
            identity = workspace_home._work_key({"url": url, "id": "shot:" + str(batch_id)})
            signal = " ".join([row.get("title") or video.get("name") or "",
                               (row.get("transcript") or video.get("transcript") or "")[:1200]])
            feature = "分镜分析" if kind == "shot_report" else "文案改写"
        else:
            row = rows.get(ref_id, {})
            if ref_id and not row:
                continue
            url = row.get("url") or details.get("url") or ""
            transcript = row.get("transcript") or payload.get("transcript") or ""
            title = row.get("title") or details.get("title") or ""
            if not row and not url and not transcript:
                continue
            identity = workspace_home._work_key({"url": url, "id": ref_id}) if row or url else (
                "text:" + sha256(_fold(transcript).strip().encode()).hexdigest())
            signal = title + " " + transcript[:1200]
            feature = "内容分析" if kind == "copy_analysis" else "文案改写"
        key = (feature, identity)
        if key not in seen:
            seen.add(key)
            yield feature, identity, signal


def learn(owner, position, explicit, works, evidence=None, *, overrides=None):
    if not owner:
        return []
    overrides = preference_overrides(owner) if overrides is None else overrides
    manual = [{"tag_key": key, "topic": title, "weight": 24, "sources": ["手动修改"],
               "contributions": {"手动修改": 24}} for key, title in overrides.items() if title]
    names = {_fold(item["topic"]) for item in manual}
    ai = db.one("SELECT confirmed FROM workspace_preference_ai WHERE owner_account_id=?", (owner,))
    if ai and ai["confirmed"] is not None:
        items = _object(ai["confirmed"]).get("tags", [])
        return (manual + [item for item in items
                          if item["tag_key"] not in overrides and item["tag_key"] not in names])[:6]
    from . import workspace_home

    work_rows = workspace_home.workspace_rows(owner)
    if evidence is None:
        evidence = workspace_home._analyzed(owner, work_rows)

    scores = defaultdict(Counter)
    labels = {}

    def add(value, weight, source, literal=False):
        topics = _topics(value)
        cleaned = str(value or "").strip()
        key = _fold(cleaned)
        if not topics and literal and 2 <= len(cleaned) <= 24 and key not in GENERIC and not key.isdigit():
            topic = labels.setdefault(key, cleaned)
            topics = [topic]
        for topic in topics:
            scores[topic][source] += weight

    add(position, 22, "账号定位")
    for term in explicit:
        add(term, 24, "运营资料", literal=True)
    for index, title in enumerate(works[:20]):
        weight = 7 if index < 6 else 4
        known = _topics(title)
        add(title, weight, "本人作品")
        for tag in sorted(set(re.findall(r"#([^\s#]+)", title))):
            if not known or not _topics(tag):
                add(tag, 3, "本人作品", literal=True)

    # 批次报告可能引用几百条作品。每份报告每个方向只算一次。
    seen = set()
    for row, report in sorted(evidence.values(), key=lambda item: item[1]["id"], reverse=True)[:300]:
        if report["kind"] not in {"account_batch", "batch_insight"}:
            continue
        signal = " ".join([row.get("title") or "", (row.get("transcript") or "")[:900], row.get("batch_name") or ""])
        for topic in sorted(_signal_topics(signal)):
            key = (report["id"], _fold(topic))
            if key not in seen:
                seen.add(key)
                add(topic, 2, "批次分析", literal=True)

    # 各功能使用同一计分口径，按功能和实际来源分别去重。
    recorded = set()

    def activity(feature, identity, value):
        topics = _signal_topics(value)
        if not topics:
            return
        for topic in sorted(topics):
            key = (feature, identity, _fold(topic))
            if key not in recorded:
                recorded.add(key)
                add(topic, 5, feature, literal=True)

    for feature, identity, signal in _report_activity(owner, workspace_home, work_rows):
        activity(feature, identity, signal)

    if db.column_exists("reviews", "owner_account_id"):
        for row in db.query("SELECT title,topic_tag FROM reviews WHERE owner_account_id=? "
                            "GROUP BY title,topic_tag ORDER BY MAX(id) DESC LIMIT 30", (owner,)):
            title, tag = row["title"] or "", row["topic_tag"] or ""
            activity("发布复盘", _fold(title or tag), title + " #" + tag)

    interest_table = db.table_exists("workspace_interests")
    if work_rows and interest_table:
        saved = workspace_home.interest_lists(owner, work_rows)
        for work in saved["works"][:30]:
            add(work.get("title"), 9, "收藏作品")
        following = {creator["key"] for creator in saved["creators"][:20]}
        seen_creators = set()
        for work in work_rows[:350] if following else ():
            creator = workspace_home._creator(work)
            if creator and creator["key"] in following:
                for topic in _topics(work["title"]):
                    pair = (creator["key"], topic)
                    if pair not in seen_creators:
                        seen_creators.add(pair)
                        add(topic, 7, "关注创作者", literal=True)

    runs = db.query("SELECT t.id,t.task_key,t.params_json" + db.TASK_OWNER_JOIN +
                    " WHERE t.status='done' AND " + db.TASK_OWNER_SQL +
                    "=? ORDER BY t.id DESC LIMIT 240", (owner,))
    from .tasks import SPECS
    labels_by_task = {spec["key"]: spec["title"] for spec in SPECS}
    labels_by_task.update({"comment_topics": "评论区选题", "music_videos": "同曲视频", "music_analysis": "音乐分析"})
    by_id = {row["id"]: row for row in work_rows}
    by_url = {workspace_home._work_key(row): row for row in work_rows}
    queries = Counter()
    for run in runs:
        params = _object(run["params_json"])
        key = run["task_key"]
        feature = labels_by_task.get(key, key)
        if key in {"copy_analysis", "shot_analysis"}:
            continue  # 成功分析已有报告，按来源去重。
        if key in {"keyword_search", "find_creator", "content_category", "find_topic"}:
            words = [str(params.get("keyword") or "")]
            if key == "keyword_search":
                words.extend(re.split(r"[,，;；\n]+", str(params.get("keywords") or "")))
            chosen = {_fold(word).strip(): word.strip() for word in words if word.strip()}
            for topic in sorted({topic for word in chosen.values() for topic in (_topics(word) or [word])}):
                item = (key, _fold(topic))
                if queries[item] < 3:
                    queries[item] += 1
                    add(topic, 5, feature, literal=queries[item] >= 2)
            if chosen:
                continue

        # 固定输入类任务从作品、对标账号或用户给出的主题学习。无主题的操作不改变偏好。
        pid = str(params.get("post_id") or params.get("source_post") or "")
        url = str(params.get("url") or "")
        url_identity = workspace_home._work_key({"url": url, "id": 0})
        row = (by_id.get(int(pid)) if pid.isdigit() else None) or by_url.get(url_identity)
        if key == "copy_rewrite" and (params.get("post_id") or params.get("shot_id")):
            continue
        if row:
            activity(feature, workspace_home._work_key(row), " ".join([
                row.get("title") or "", (row.get("transcript") or "")[:1200]]))
        if key in {"write_by_topic", "copy_rewrite", "music_videos"}:
            value = str(params.get({"write_by_topic": "topic", "copy_rewrite": "text",
                                    "music_videos": "title"}[key]) or "").strip()[:1500]
            if value:
                activity(feature, _fold(value), value)
        if key in {"account_posts", "account_breakdown", "find_topic"}:
            aid = str(params.get("account") or "")
            home = str(params.get("homepage") or "")
            account_rows = [r for r in work_rows if (aid.isdigit() and int(aid) > 0 and r.get("account_id") == int(aid))
                            or (home and r.get("creator_sec") and r["creator_sec"] in home)]
            if account_rows:
                first = account_rows[0]
                activity(feature, "creator:" + str(first.get("creator_sec") or first.get("account_id")),
                         " ".join((r.get("title") or "") for r in account_rows[:12]))

    caps = {"批次分析": 8, "收藏作品": 20, "关注创作者": 20, "本人作品": 30}
    ranked = []
    for topic, signals in scores.items():
        key = _fold(topic)
        if key in overrides:
            continue
        contributions = {key: min(value, caps.get(key, value if key in {"账号定位", "运营资料"} else 30)) for key, value in signals.items()}
        weight = sum(contributions.values())
        if weight >= 3:
            ranked.append({"tag_key": key, "topic": topic, "weight": weight, "sources": sorted(contributions),
                           "contributions": contributions})
    ranked.sort(key=lambda item: (any(s in item["sources"] for s in ("账号定位", "运营资料")), item["weight"]),
                reverse=True)
    return (manual + [item for item in ranked if _fold(item["topic"]) not in names])[:6]
