"""抖音热搜榜实时同步。

每次同步写一批 hot_items，读的时候取最近一次同步的整批，保证「第几名」是同一时刻的。
"""
import datetime
import time

from . import accounts, db

SENSITIVE = accounts.HOT_BLOCK


def _clean(word):
    w = (word or "").strip()
    if not w:
        return False
    return not any(k in w for k in SENSITIVE)


def sync(limit=30):
    from . import tasks

    started = time.time()
    words, source, error = tasks._hot_words()
    items = [x for x in words if _clean(x.get("word"))]
    if not items:
        return {"ok": False, "error": "NO_HOT_PAYLOAD", "hint": error or "本次热搜来源未返回可用数据。"}
    # 同一批里可能重复（平台首条会置顶），按热度去重后重新排名
    seen, uniq = set(), []
    for x in sorted(items, key=lambda i: -int(i.get("hot_value") or 0)):
        w = x["word"]
        if w in seen:
            continue
        seen.add(w)
        uniq.append(x)
    at = db.now()
    for i, x in enumerate(uniq[:limit], 1):
        db.insert("hot_items", {
            "at": at, "rank": i, "word": x["word"][:120],
            "hot_value": int(x.get("hot_value") or 0),
            "label": str(x.get("label") or ""), "source": source,
        })
    db.set_settings({"hot_synced_at": at})
    return {"ok": True, "at": at, "count": min(len(uniq), limit),
            "elapsed_ms": int((time.time() - started) * 1000),
            "rows": latest(limit)["rows"]}


def latest(limit=30):
    last = db.one("SELECT at FROM hot_items ORDER BY id DESC LIMIT 1")
    if not last:
        return {"rows": [], "at": "", "age": "", "count": 0,
                "note": "还没同步过热搜，点「同步热搜」从抖音拉一次。"}
    rows = db.query("SELECT * FROM hot_items WHERE at=? ORDER BY rank LIMIT ?",
                    (last["at"], limit))
    return {"rows": rows, "at": last["at"],
            "age": accounts._age_text(last["at"]), "count": len(rows),
            "note": "%s · 同步于 %s" % ((rows[0]["source"] if rows and rows[0]["source"] != "douyin" else "抖音热搜"),
                                       last["at"].replace("T", " ")[:19])}


def stale_minutes():
    last = db.one("SELECT at FROM hot_items ORDER BY id DESC LIMIT 1")
    if not last:
        return 99999
    try:
        t = datetime.datetime.fromisoformat(last["at"].replace("Z", "+00:00"))
        return int((datetime.datetime.now(t.tzinfo) - t).total_seconds() // 60)
    except ValueError:
        return 99999
