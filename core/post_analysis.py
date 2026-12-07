"""入库视频的后台文案分析与改写。"""
import threading
import time

from . import batches, db, tasks, workspace_home

_wake = threading.Event()
_priority = None
_worker = None


def detail(owner, post):
    global _priority
    if batches.guess_type(post) != "video":
        return None
    job = db.one("SELECT status,detail FROM post_analysis_jobs WHERE post_id=?", (post["id"],))
    if not job or job["status"] == "queued":
        _priority = (owner, post["id"])
        _wake.set()
    return job or {"status": "queued", "detail": ""}


def _next_post(owner, preferred=0):
    return db.one(
        "SELECT p.id FROM posts p JOIN batches b ON b.id=p.batch_id "
        "LEFT JOIN post_analysis_jobs j ON j.post_id=p.id "
        "WHERE b.owner_account_id=? AND (p.content_type='video' OR "
        "(COALESCE(p.content_type,'')='' AND (p.url LIKE '%/video/%' OR "
        "((p.duration>0 OR COALESCE(p.url,'')<>'' OR COALESCE(p.video_path,'')<>'') AND "
        "COALESCE(p.url,'') NOT LIKE '%/note/%' AND COALESCE(p.url,'') NOT LIKE '%xiaohongshu%' "
        "AND COALESCE(p.url,'') NOT LIKE '%xhslink%')))) "
        "AND (j.post_id IS NULL OR (j.status IN ('queued','failed') AND j.retry_at<=?)) "
        "ORDER BY (p.id=?) DESC, (TRIM(COALESCE(p.transcript,''))<>'') DESC, p.likes DESC, p.id DESC LIMIT 1",
        (owner, int(time.time()), preferred))


def _set(post_id, status, message="", retry_delay=0):
    db.execute(
        "INSERT INTO post_analysis_jobs(post_id,status,detail,retry_at) "
        "SELECT id,?,?,? FROM posts WHERE id=? "
        "ON CONFLICT(post_id) DO UPDATE SET status=excluded.status,detail=excluded.detail,retry_at=excluded.retry_at",
        (status, message, int(time.time()) + retry_delay if retry_delay else 0, post_id))


def process_one(owner, preferred=0):
    """处理一条当前工作区的作品。已经保存的成果可在重试时继续使用。"""
    with db.task_workspace(owner):
        next_post = _next_post(owner, preferred)
        if not next_post:
            return False
        pid = next_post["id"]
        _set(pid, "running", "正在读取视频字幕与口播")
        try:
            rows = workspace_home.workspace_rows(owner, pid)
            if not rows:
                _set(pid, "skipped")
                return True
            row = rows[0]
            reports = batches.post_copy_reports(pid)
            analysis = (reports.get("copy_analysis") or {}).get("payload", {})
            transcript = (row.get("transcript") or "").strip()
            if transcript.casefold() == (row.get("title") or "").strip().casefold() or "\ufffd" in transcript:
                transcript = ""
            source = analysis.get("source")
            if not transcript and isinstance(source, dict) and source.get("type") != "manual":
                transcript = analysis.get("transcript") or ""
            params = {"post_id": pid, "_automatic_post_analysis": True, "with_comments": True}
            if not analysis or (not transcript and "copy_rewrite" not in reports):
                analysis, _, _ = tasks.h_copy_analysis({**params, "source_mode": "video"})
                if analysis.get("task_failed"):
                    _set(pid, "failed", analysis["body"], retry_delay=24 * 3600)
                    return True
                transcript = analysis.get("transcript") or transcript
            if "copy_rewrite" not in reports:
                _set(pid, "running", "正在生成改写文案")
                rewrite, _, _ = tasks.h_copy_rewrite({**params, "text": transcript})
                if not rewrite.get("body") or rewrite.get("view") != "script":
                    _set(pid, "failed", "没有可用于改写的字幕或口播。", retry_delay=24 * 3600)
                    return True
            _set(pid, "ready")
        except Exception:
            _set(pid, "failed", "本次自动处理未完成，稍后会重试。也可手动处理这条作品。", retry_delay=24 * 3600)
        return True


def _run():
    while True:
        try:
            owner = db.active_owner()
            priority = _priority
            preferred = priority[1] if priority and priority[0] == owner else 0
            if process_one(owner, preferred):
                continue
        except Exception:
            db.close_connection()
        _wake.wait(3)
        _wake.clear()


def start():
    global _worker
    if _worker and _worker.is_alive():
        return
    db.execute("UPDATE post_analysis_jobs SET status='queued',detail='' WHERE status='running'")
    _worker = threading.Thread(target=_run, name="workbench-post-analysis", daemon=True)
    _worker.start()
