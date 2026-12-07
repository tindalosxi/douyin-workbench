"""夜间后台任务：每天凌晨把当天该做的总结跑一遍（评论补采）。

规则：
- 只在设定时间之后、且当天还没跑过时执行；
- 工作期间（白天）不动，也不阻塞任何请求；
- 每个用户（owner）单独一条记录，失败留痕但不影响别人。
"""

import threading
import time

from . import db

_LOCK = threading.Lock()
_THREAD = None
_STOP = threading.Event()


def enabled():
    return (db.get_setting("nightly_enabled", "1") or "1") == "1"


def hour():
    try:
        return max(0, min(23, int(db.get_setting("nightly_hour", "3") or 3)))
    except ValueError:
        return 3


def due(now=None):
    if not enabled():
        return False, "nightly_disabled"
    now = now or db.now()
    day, clock = now[:10], now[11:16]
    if clock < "%02d:00" % hour():
        return False, "before_window"
    row = db.one("SELECT status FROM nightly_runs WHERE day=? AND owner_account_id=0", (day,))
    if row and row["status"] == "ok":
        return False, "done_today"
    return True, "due"


def run(force=False):
    """执行夜间评论补采。"""
    if not _LOCK.acquire(blocking=False):
        return {"ok": False, "error": "已在执行"}
    try:
        ok, reason = due()
        if not force and not ok:
            return {"ok": True, "skipped": True, "reason": reason}
        comments = backfill_comments()
        db.execute("INSERT INTO nightly_runs(day,owner_account_id,status,detail,created_at) "
                   "VALUES(?,?,?,?,?) ON CONFLICT(day,owner_account_id) DO UPDATE SET "
                   "status=excluded.status,detail=excluded.detail,created_at=excluded.created_at",
                   (db.now()[:10], 0, "ok", "补评论批次 %d 个" % comments,
                    db.now()))
        return {"ok": True, "comment_batches": comments}
    finally:
        _LOCK.release()


def _loop(interval=1800):
    while not _STOP.wait(interval):
        try:
            run()
        except Exception:                          # noqa: BLE001 - 后台线程不能崩
            continue


def start():
    global _THREAD
    if _THREAD and _THREAD.is_alive():
        return _THREAD
    _STOP.clear()
    _THREAD = threading.Thread(target=_loop, name="nightly", daemon=True)
    _THREAD.start()
    return _THREAD


def stop():
    _STOP.set()

def backfill_comments(limit=6):
    """挑「有作品但最近没补过评论」的批次排队，每晚补几个，白天点开就有内容。"""
    from . import db as _db, tasks
    owner_rows = _db.query(
        "SELECT b.id, b.owner_account_id, COUNT(p.id) AS posts, "
        "SUM(CASE WHEN EXISTS (SELECT 1 FROM comments c WHERE c.post_url=p.url) THEN 1 ELSE 0 END) AS with_comments "
        "FROM batches b JOIN posts p ON p.batch_id=b.id "
        "GROUP BY b.id HAVING posts > 0 AND with_comments = 0 "
        "ORDER BY b.id DESC LIMIT ?", (limit,))
    queued = 0
    for row in owner_rows:
        try:
            with _db.task_workspace(row["owner_account_id"]):
                tasks.enqueue("batch_comments", {"batch_id": row["id"],
                                                 "_queued_account_id": row["owner_account_id"]})
            queued += 1
        except Exception:
            continue
    return queued

