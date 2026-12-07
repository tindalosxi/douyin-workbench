"""健康指标、阈值告警和 Webhook 通知。"""
import json
import os
import shutil
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from . import backup, db

STARTED = time.time()
_lock = threading.Lock()
_state = {"started": False}


def _age_hours(value):
    try:
        parsed = datetime.fromisoformat(str(value))
        local_tz = datetime.now().astimezone().tzinfo
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=local_tz)
        return round((datetime.now(local_tz) - parsed).total_seconds() / 3600, 1)
    except (TypeError, ValueError):
        return None


def _file_mb(path):
    try:
        return round(os.path.getsize(path) / 1024 / 1024, 1)
    except OSError:
        return 0


def snapshot():
    os.makedirs(db.DATA_DIR, exist_ok=True)
    disk = shutil.disk_usage(db.DATA_DIR)
    backups = backup.list_backups()
    newest_backup = backups[0]["mtime"] if backups else ""
    queue = {row["status"]: row["n"] for row in db.query(
        "SELECT status, COUNT(*) AS n FROM task_runs WHERE status IN ('queued','running') GROUP BY status")}
    oldest = db.one(
        "SELECT MIN(created_at) AS at FROM task_runs WHERE status IN ('queued','running')")
    cutoff = (datetime.now().astimezone() - timedelta(hours=24)).isoformat(timespec="seconds")
    errors = db.one("SELECT COUNT(*) AS n FROM task_runs WHERE status='error' AND created_at>=?",
                     (cutoff,))["n"]
    ci = None
    try:
        with open(os.path.join(db.DATA_DIR, "ci", "last.json"), encoding="utf-8") as handle:
            ci = json.load(handle)
    except (OSError, ValueError):
        pass
    total, used, free = disk
    return {
        "at": db.now(),
        "uptime_hours": round((time.time() - STARTED) / 3600, 1),
        "mode": "host" if os.environ.get("LCT_HOST_MODE") == "1" else "local",
        "disk": {"total_gb": round(total / 1e9, 1), "used_gb": round(used / 1e9, 1),
                 "free_gb": round(free / 1e9, 1)},
        "database": {"size_mb": _file_mb(db.DB_PATH),
                     "wal_mb": _file_mb(db.DB_PATH + "-wal")},
        "backups": {"count": len(backups), "newest_at": newest_backup,
                    "newest_age_hours": _age_hours(newest_backup)},
        "queue": {"queued": queue.get("queued", 0), "running": queue.get("running", 0),
                  "oldest_at": (oldest or {}).get("at") or "",
                  "oldest_age_hours": _age_hours((oldest or {}).get("at"))},
        "errors_24h": errors,
        "data": {
            "accounts": db.one("SELECT COUNT(*) AS n FROM accounts")["n"],
            "batches": db.one("SELECT COUNT(*) AS n FROM batches")["n"],
            "posts": db.one("SELECT COUNT(*) AS n FROM posts")["n"],
        },
        "ci": ci,
    }


def config():
    return {
        "webhook": db.get_setting("alert_webhook", ""),
        "type": db.get_setting("alert_webhook_type", "generic"),
        "disk_gb": db.get_setting("alert_disk_gb", "10"),
        "backup_hours": db.get_setting("alert_backup_hours", "48"),
    }


def save_config(webhook="", kind="generic", disk_gb="10", backup_hours="48"):
    webhook = str(webhook or "").strip()
    if webhook and (not webhook.startswith(("http://", "https://"))
                    or not urllib.parse.urlsplit(webhook).netloc):
        raise ValueError("Webhook 必须是 http(s) 地址。")
    if kind not in ("generic", "wecom", "dingtalk", "feishu"):
        raise ValueError("Webhook 类型无效。")
    try:
        disk_value = max(1, int(float(disk_gb)))
        backup_value = max(1, int(float(backup_hours)))
    except (TypeError, ValueError):
        raise ValueError("阈值必须是数字。")
    db.set_settings({"alert_webhook": webhook, "alert_webhook_type": kind,
                     "alert_disk_gb": str(disk_value), "alert_backup_hours": str(backup_value)})
    return config()


def evaluate(snap=None):
    snap = snap or snapshot()
    issues = []
    try:
        disk_limit = float(db.get_setting("alert_disk_gb", "10"))
    except ValueError:
        disk_limit = 10
    if snap["disk"]["free_gb"] < disk_limit:
        issues.append(("disk", "磁盘可用空间只剩 %.1f GB（阈值 %.0f GB）"
                       % (snap["disk"]["free_gb"], disk_limit)))
    try:
        backup_limit = float(db.get_setting("alert_backup_hours", "48"))
    except ValueError:
        backup_limit = 48
    age = snap["backups"]["newest_age_hours"]
    if age is None or age > backup_limit:
        issues.append(("backup", "最近一次备份已 %.1f 小时（阈值 %.0f 小时）" % ((age or 999), backup_limit)))
    if (snap["queue"]["oldest_age_hours"] or 0) > 1:
        issues.append(("queue", "有任务排队/运行超过 %.1f 小时"
                       % snap["queue"]["oldest_age_hours"]))
    if snap["errors_24h"] >= 5:
        issues.append(("errors", "最近 24 小时有 %d 个失败任务" % snap["errors_24h"]))
    return issues


def _recent(kind, hours=6):
    cutoff = (datetime.now().astimezone() - timedelta(hours=hours)).isoformat(timespec="seconds")
    return db.one("SELECT id FROM system_alerts WHERE kind=? AND created_at>=? LIMIT 1",
                  (kind, cutoff))


def send_webhook(message):
    settings = config()
    url = settings["webhook"]
    if not url:
        return {"ok": True, "skipped": True, "detail": "未配置 Webhook"}
    kind = settings["type"]
    if kind == "wecom":
        payload = {"msgtype": "text", "text": {"content": message}}
    elif kind in ("dingtalk", "feishu"):
        key = "msgtype" if kind == "dingtalk" else "msg_type"
        content = {"content": message} if kind == "dingtalk" else {"text": message}
        payload = {key: "text", "text": content}
    else:
        payload = {"text": message, "source": "工作台"}
    request = urllib.request.Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            body = response.read(300).decode("utf-8", "replace")
        return {"ok": True, "detail": body}
    except Exception as error:                       # noqa: BLE001
        return {"ok": False, "detail": str(error)[:200]}


def check_once():
    issues = evaluate()
    sent = []
    for kind, message in issues:
        if _recent(kind):
            continue
        result = send_webhook("[工作台] " + message)
        db.insert("system_alerts", {"kind": kind, "message": message, "created_at": db.now(),
                                    "sent": 1 if result.get("ok") and not result.get("skipped") else 0})
        sent.append({"kind": kind, "message": message, "result": result})
    return sent


def recent(limit=50):
    return db.query("SELECT id,kind,message,created_at,sent FROM system_alerts "
                    "ORDER BY id DESC LIMIT ?", (max(1, min(200, int(limit))),))


def start_monitor(interval=300):
    with _lock:
        if _state["started"]:
            return
        _state["started"] = True

    def loop():
        while True:
            try:
                check_once()
            except Exception:                        # noqa: BLE001
                pass
            time.sleep(interval)

    threading.Thread(target=loop, name="lct-health", daemon=True).start()
