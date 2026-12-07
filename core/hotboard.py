"""今日热点总览: reads the most recently saved local batch only.

Per the reference UI: "每天取最近一次已采集的榜单，只读已保存的数据，不会自动采集。"
No live requests are made here; when no ranking batch exists we derive from the
local sample pool and label it honestly.
"""
import datetime
import statistics

from . import analyzers, batches, dashboard, db

CARD_DEFS = [
    {"key": "hot", "title": "大家在搜什么", "tag": "热搜", "action": "hot_topics",
     "cta": "看完整热搜"},
    {"key": "topic", "title": "发进去容易被看到", "tag": "话题榜", "action": "trend_rank",
     "cta": "看完整话题榜"},
    {"key": "lowfan", "title": "小号也能爆", "tag": "低粉爆款", "action": "low_fan",
     "cta": "看完整低粉爆款"},
]


def _ranking_batch(owner):
    return db.one(
        "SELECT * FROM batches WHERE owner_account_id=? AND (name LIKE '%热%' OR name LIKE '%榜%' "
        "OR name LIKE '%趋势%' OR name LIKE '%搜索%') ORDER BY id DESC LIMIT 1", (owner,))


def build():
    owner = db.active_owner()
    batch = _ranking_batch(owner)
    if batch:
        rows = batches.batch_posts(batch["id"], limit=200)
        raw = batch.get("created_at") or ""
        captured = raw[5:16].replace("T", " ").replace("-", "/", 1)
        source = "本地已保存榜单"
    else:
        rows = db.query("SELECT p.* FROM posts p JOIN batches b ON b.id=p.batch_id "
                        "WHERE b.owner_account_id=? LIMIT 200", (owner,))
        last = db.one("SELECT created_at FROM batches WHERE owner_account_id=? ORDER BY id DESC LIMIT 1", (owner,))
        raw = (last or {}).get("created_at", "") or ""
        captured = raw[5:16].replace("T", " ").replace("-", "/", 1)
        source = "本地已保存作品"
    if not captured:
        captured = datetime.datetime.now().strftime("%m/%d %H:%M")
    today = datetime.date.today().strftime("%m/%d")
    is_today = captured[:5] == today
    note = "%s 采集 · %s" % (captured, "今天的数据" if is_today else "不是今天的数据")

    # 抖音网页版不公开播放量：没有播放量就按点赞排，别把整榜显示成 0
    play_available = any(float(r.get("plays", 0) or 0) > 0 for r in rows)
    key = "plays" if play_available else "likes"
    label = "播放量" if play_available else "点赞量"
    rows = sorted(rows, key=lambda r: float(r.get(key, 0) or 0), reverse=True)

    vals = [float(r.get(key, 0) or 0) for r in rows if float(r.get(key, 0) or 0) > 0]
    median = statistics.median(vals) if vals else 0

    hot = [{"text": (r.get("title") or "未命名作品")[:40],
            "value": dashboard.short(r.get(key, 0)), "id": r["id"]}
           for r in rows[:5]]

    topic_items = []
    for word in analyzers.keywords([r.get("title", "") for r in rows], 8):
        hits = [r for r in rows if word in (r.get("title") or "")]
        if not hits:
            continue
        avg = statistics.mean([float(r.get(key, 0) or 0) for r in hits])
        topic_items.append({"text": word, "value": "平均 %s/条" % dashboard.short(avg),
                            "id": hits[0]["id"]})
        if len(topic_items) >= 3:
            break

    lowfan = []
    for r in rows:
        p = float(r.get(key, 0) or 0)
        if p <= 0:
            continue
        ratio = p / median if median else 0
        lowfan.append({"text": (r.get("title") or "未命名作品")[:40],
                       "value": "%.0f倍" % ratio,
                       "id": r["id"], "ratio": ratio})
    lowfan.sort(key=lambda x: x["ratio"], reverse=True)
    lowfan = lowfan[:3]

    payload = {
        "cards": CARD_DEFS,
        "data": {"hot": hot, "topic": topic_items, "lowfan": lowfan},
        "note": note, "source": source, "captured": captured,
        "metric": label,
        "disclaimer": ("只读已采集并保存的作品，按%s排序，不会自动采集；非平台实时榜。" % label),
        "sample_size": len(rows),
    }
    return payload
