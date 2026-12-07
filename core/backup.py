"""SQLite 自动备份与回退。

- 备份用 SQLite 在线 backup API，数据库写入过程中也能拿到一致快照。
- 备份是单文件，直接放在 data/backups，按时间命名。
- 自动备份每天一次，保留 90 天；回退前会额外做一份安全备份。
- 回退做完整性检查，并复用当前数据库连接写入，避免直接换文件把 WAL 弄坏。
"""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

from . import db, object_storage

BACKUP_DIR = os.path.join(db.DATA_DIR, "backups")
AUTO_KEEP = None            # 兼容旧字段；是否清理改由 RETENTION_DAYS 决定
RETENTION_DAYS = 90         # 自动备份和安全备份保留 3 个月
SAFETY_KEEP = None
AUTO_INTERVAL_SECONDS = 24 * 60 * 60
REQUIRED_TABLES = ("accounts", "batches", "posts", "comments", "task_runs", "reports")

_lock = threading.RLock()
_auto_state = {"started": False}


def _ro_uri(path):
    return "file:%s?mode=ro" % urllib.parse.quote(os.path.abspath(path).replace("\\", "/"), safe="/:")


def _log(message):
    try:
        os.makedirs(BACKUP_DIR, exist_ok=True)
        with open(os.path.join(BACKUP_DIR, "backups.log"), "a", encoding="utf-8") as handle:
            handle.write("%s %s\n" % (db.now(), message))
    except OSError:
        pass


def _backup_path(name):
    name = os.path.basename(str(name or ""))
    if not name.startswith("workbench-") or not name.endswith(".db") or "/" in name or "\\" in name:
        raise ValueError("备份文件名无效。")
    path = os.path.abspath(os.path.join(BACKUP_DIR, name))
    if os.path.dirname(path) != os.path.abspath(BACKUP_DIR):
        raise ValueError("备份文件名无效。")
    return path


def _kind_of(name):
    base = name[:-3]
    if base.endswith("-before-restore"):
        return "before-restore"
    if base.endswith("-auto"):
        return "auto"
    return "manual"


def _info(path):
    stat = os.stat(path)
    return {
        "name": os.path.basename(path),
        "kind": _kind_of(os.path.basename(path)),
        "size": stat.st_size,
        "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
        "at": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
    }


def _pg_tool(name, env_name):
    explicit = os.environ.get(env_name, "").strip()
    if explicit and os.path.isfile(explicit):
        return explicit
    found = shutil.which(name)
    if found:
        return found
    try:
        import pgserver
        candidate = os.path.join(os.path.dirname(pgserver.__file__),
                                 "pginstall", "bin", name + ".exe")
        if os.path.isfile(candidate):
            return candidate
    except Exception:
        pass
    return ""


def _pg_backup_path(name):
    name = os.path.basename(str(name or ""))
    if not name.startswith("pg-") or not name.endswith(".dump") or "/" in name or "\\" in name:
        raise ValueError("PostgreSQL 备份文件名无效。")
    path = os.path.abspath(os.path.join(BACKUP_DIR, name))
    if os.path.dirname(path) != os.path.abspath(BACKUP_DIR):
        raise ValueError("PostgreSQL 备份文件名无效。")
    return path


def _pg_kind(name):
    base = name[:-5]
    if base.endswith("-before-restore"):
        return "before-restore"
    if base.endswith("-auto"):
        return "auto"
    return "manual"


def _pg_info(path):
    stat = os.stat(path)
    return {
        "name": os.path.basename(path), "kind": _pg_kind(os.path.basename(path)),
        "size": stat.st_size, "engine": "postgresql",
        "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
        "at": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
    }


def _pg_list():
    if not os.path.isdir(BACKUP_DIR):
        return []
    rows = []
    for name in os.listdir(BACKUP_DIR):
        if name.startswith("pg-") and name.endswith(".dump"):
            path = os.path.join(BACKUP_DIR, name)
            if os.path.isfile(path):
                try:
                    rows.append(_pg_info(path))
                except OSError:
                    continue
    rows.sort(key=lambda row: row["name"], reverse=True)
    return rows


def pg_create(kind="manual"):
    if not db._is_pg():
        raise ValueError("当前不是 PostgreSQL 模式。")
    tool = _pg_tool("pg_dump", "LCT_PG_DUMP")
    if not tool:
        raise ValueError("找不到 pg_dump，请设置 LCT_PG_DUMP。")
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
    name = "pg-%s-%s.dump" % (stamp, kind)
    target = os.path.join(BACKUP_DIR, name)
    done = subprocess.run(
        [tool, "--format=custom", "--no-owner", "--no-acl", "--file", target,
         db._pg_url()],
        timeout=1800, text=True, capture_output=True, encoding="utf-8",
        errors="replace")
    if done.returncode:
        try:
            os.remove(target)
        except OSError:
            pass
        raise ValueError("pg_dump 失败：%s" % (done.stderr or "")[-400:])
    info = _pg_info(target)
    _prune(kind)
    _queue_cloud(info)
    return info


def pg_restore(name):
    if not db._is_pg():
        raise ValueError("当前不是 PostgreSQL 模式。")
    path = _pg_backup_path(name)
    if not os.path.isfile(path):
        raise ValueError("备份不存在。")
    tool = _pg_tool("pg_restore", "LCT_PG_RESTORE")
    if not tool:
        raise ValueError("找不到 pg_restore，请设置 LCT_PG_RESTORE。")
    with _lock:
        _require_idle_tasks()
        safety = pg_create("before-restore")
        done = subprocess.run(
            [tool, "--clean", "--if-exists", "--no-owner", "--no-acl", "--single-transaction",
             "--dbname", db._pg_url(), path],
            timeout=1800, text=True, capture_output=True, encoding="utf-8",
            errors="replace")
        if done.returncode:
            raise ValueError("pg_restore 失败：%s。安全备份：%s" %
                             ((done.stderr or "")[-400:], safety["name"]))
        return {"restored": _pg_info(path), "safety": safety}


def _pg_drill(name=""):
    rows = _pg_list()
    if not rows:
        raise ValueError("还没有 PostgreSQL 备份，无法演练。")
    name = name or rows[0]["name"]
    path = _pg_backup_path(name)
    tool = _pg_tool("pg_restore", "LCT_PG_RESTORE")
    if not tool:
        raise ValueError("找不到 pg_restore，请设置 LCT_PG_RESTORE。")
    started = time.time()
    done = subprocess.run([tool, "--list", path], timeout=120, text=True,
                          capture_output=True, encoding="utf-8", errors="replace")
    ok = done.returncode == 0 and "TABLE DATA" in (done.stdout or "")
    detail = ("备份可正常解析" if ok else (done.stderr or "备份无法解析")[-300:])
    result = {"ok": ok, "name": name, "at": db.now(), "counts": {},
              "live_counts": {}, "detail": detail,
              "seconds": round(time.time() - started, 2)}
    db.insert("backup_drills", {"name": name, "created_at": result["at"],
                                "ok": 1 if ok else 0, "detail": detail})
    return result


def list_backups():
    if db._is_pg():
        return _pg_list()
    if not os.path.isdir(BACKUP_DIR):
        return []
    rows = []
    for name in os.listdir(BACKUP_DIR):
        if name.startswith("workbench-") and name.endswith(".db"):
            path = os.path.join(BACKUP_DIR, name)
            if os.path.isfile(path):
                try:
                    rows.append(_info(path))
                except OSError:
                    continue
    rows.sort(key=lambda row: row["name"], reverse=True)
    return rows


def _prune(kind):
    """自动备份和安全备份只保留 RETENTION_DAYS 天；手动备份不动。"""
    if kind not in ("auto", "before-restore"):
        return
    cutoff = time.time() - RETENTION_DAYS * 24 * 60 * 60
    for row in list_backups():
        if row["kind"] != kind:
            continue
        if datetime.fromisoformat(row["mtime"]).timestamp() >= cutoff:
            continue
        try:
            os.remove(os.path.join(BACKUP_DIR, row["name"]))
            _log("prune %s" % row["name"])
        except OSError:
            pass


def _integrity(path):
    connection = None
    try:
        connection = sqlite3.connect(_ro_uri(path), uri=True)
        if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("备份文件完整性检查失败。")
        names = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    except sqlite3.Error as error:
        raise ValueError("备份文件无法读取：%s" % error)
    finally:
        if connection is not None:
            connection.close()
    missing = [name for name in REQUIRED_TABLES if name not in names]
    if missing:
        raise ValueError("备份文件缺少数据表：%s" % "、".join(missing))


def upload_to_cloud(name):
    """把一份备份上传到 COS；未配置时返回 skipped，不抛错。"""
    if not object_storage.configured():
        return {"ok": False, "skipped": True, "error": "COS_NOT_CONFIGURED"}
    is_pg = str(name).startswith("pg-")
    path = _pg_backup_path(name) if is_pg else _backup_path(name)
    key = ("backups/postgres/" if is_pg else "backups/") + name
    try:
        object_storage.put_file(key, path,
                                content_type="application/octet-stream",
                                cache_control="private,max-age=0")
        _log("cloud-upload %s" % name)
        return {"ok": True, "key": key}
    except Exception as error:  # noqa: BLE001 - 云端失败不能影响本地备份
        _log("cloud-upload failed %s: %s" % (name, error))
        return {"ok": False, "error": str(error)[:200]}


def _queue_cloud(info):
    if not object_storage.configured() or os.environ.get("LCT_COS_BACKUP_UPLOAD") == "0":
        return
    threading.Thread(target=upload_to_cloud, args=(info["name"],), daemon=True).start()


def create(kind="manual"):
    """生成一份备份，返回备份信息。kind: auto / manual / before-restore。"""
    if db._is_pg():
        return pg_create(kind)
    if not os.path.isfile(db.DB_PATH):
        raise ValueError("数据库不存在，无法备份。")
    with _lock:
        os.makedirs(BACKUP_DIR, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
        name = "workbench-%s-%s.db" % (stamp, kind)
        target = os.path.abspath(os.path.join(BACKUP_DIR, name))
        counter = 2
        while os.path.exists(target):
            name = "workbench-%s-%d-%s.db" % (stamp, counter, kind)
            target = os.path.abspath(os.path.join(BACKUP_DIR, name))
            counter += 1
        temp = target + ".tmp"
        source = sqlite3.connect(_ro_uri(db.DB_PATH), uri=True)
        try:
            try:
                destination = sqlite3.connect(temp)
                try:
                    source.backup(destination)
                    destination.execute("PRAGMA journal_mode=DELETE")
                    destination.commit()
                finally:
                    destination.close()
            except sqlite3.Error as error:
                raise ValueError("备份失败：%s" % error)
            if not os.path.isfile(temp) or os.path.getsize(temp) < 4096:
                raise ValueError("备份写入失败。")
            os.replace(temp, target)
            _log("create %s (%d bytes)" % (name, os.path.getsize(target)))
        finally:
            source.close()
            if os.path.exists(temp):
                try:
                    os.remove(temp)
                except OSError:
                    pass
        info = _info(target)
        _prune(kind)
        _queue_cloud(info)
        return info


def active_tasks():
    return db.one("SELECT COUNT(*) AS n FROM task_runs WHERE status IN ('queued','running')")["n"]


def _require_idle_tasks():
    running = active_tasks()
    if running:
        raise ValueError("还有 %d 个任务在排队或运行，等任务结束后再回退。" % running)


def restore(name):
    """把数据库回退到指定备份；返回 {restored, safety}。"""
    if db._is_pg():
        return pg_restore(name)
    path = _backup_path(name)
    if not os.path.isfile(path):
        raise ValueError("备份不存在。")
    _integrity(path)
    with _lock:
        _require_idle_tasks()
        safety = create("before-restore")
        source = sqlite3.connect(_ro_uri(path), uri=True)
        try:
            with db.conn() as connection:
                try:
                    source.backup(connection)
                    connection.commit()
                except sqlite3.Error as error:
                    raise ValueError("回退失败：%s。安全备份：%s" % (error, safety["name"]))
        finally:
            source.close()
        check = sqlite3.connect(_ro_uri(db.DB_PATH), uri=True)
        try:
            if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("回退后数据库完整性检查失败，已保留安全备份 %s。" % safety["name"])
        finally:
            check.close()
        _log("restore %s" % name)
        return {"restored": _info(path), "safety": safety}


def auto_due():
    if not list_backups():
        return True
    auto = [row for row in list_backups() if row["kind"] == "auto"]
    if not auto:
        return True
    newest = datetime.fromisoformat(auto[0]["mtime"]).timestamp()
    return (time.time() - newest) >= AUTO_INTERVAL_SECONDS - 600


def copy_status():
    directory = db.get_setting("backup_copy_directory", "")
    if not directory:
        return {"directory": "", "copied_at": "", "name": "", "error": ""}
    try:
        saved = json.loads(db.get_setting("backup_copy_status", "{}"))
    except (TypeError, ValueError):
        saved = {}
    if not isinstance(saved, dict) or saved.get("directory") != directory:
        saved = {}
    return {"directory": directory, "copied_at": saved.get("copied_at", ""),
            "name": saved.get("name", ""), "error": saved.get("error", "")}


def _copy_directory(value):
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("请填写副本文件夹的完整路径。")
    path = path.resolve()
    if path == Path(path.anchor):
        raise ValueError("请填写独立磁盘上的备份文件夹。")
    if path.is_relative_to(Path(db.DATA_DIR).resolve()) or path.is_relative_to(Path(BACKUP_DIR).resolve()):
        raise ValueError("副本文件夹需要放在工作台数据目录之外。")
    return path


def _file_sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.digest()


def _copy_backup(source, target):
    if target.is_symlink():
        raise ValueError("副本文件夹中有同名链接。")
    if target.exists():
        if not target.is_file() or _file_sha256(target) != _file_sha256(source):
            raise ValueError("副本文件夹中有同名文件，内容与备份不同。")
        return
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".lct-copy-",
                                         suffix=".tmp", delete=False) as temp:
            temp_path = Path(temp.name)
            with source.open("rb") as file:
                shutil.copyfileobj(file, temp)
            temp.flush()
            os.fsync(temp.fileno())
        if _file_sha256(temp_path) != _file_sha256(source):
            raise ValueError("副本校验失败。")
        if os.name == "nt":
            temp_path.rename(target)
        else:
            os.link(temp_path, target)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def copy_latest_auto():
    """核对最近一份自动备份，磁盘恢复后下一次检查会继续复制。"""
    with _lock:
        status = copy_status()
        if not status["directory"]:
            return status
        try:
            directory = _copy_directory(status["directory"])
            if not directory.is_dir():
                raise ValueError("找不到副本文件夹，请检查磁盘是否已连接。")
            device = db.get_setting("backup_copy_device", "")
            if device and str(directory.stat().st_dev) != device:
                raise ValueError("这个路径现在位于另一块磁盘，请重新选择副本文件夹。")
            latest = next((row for row in list_backups() if row["kind"] == "auto"), None)
            if not latest:
                return status
            name = latest["name"]
            target = directory / name
            if status["name"] == name and not status["error"] and not target.is_symlink() and target.is_file():
                return status
            source = Path(_pg_backup_path(name) if db._is_pg() else _backup_path(name))
            _copy_backup(source, target)
            status.update(copied_at=db.now(), name=name, error="")
        except ValueError as error:
            status["error"] = str(error)
        except OSError:
            status["error"] = "无法写入备份副本，请检查磁盘连接、可用空间和写入权限。"
        if status != copy_status():
            db.set_settings({"backup_copy_status": json.dumps(status, ensure_ascii=False)})
        return status


def configure_copy(value):
    if not isinstance(value, str):
        raise ValueError("副本文件夹无效。")
    value = value.strip()
    directory = device = ""
    if value:
        path = _copy_directory(value)
        path.mkdir(parents=True, exist_ok=True)
        if not path.is_dir():
            raise ValueError("请选择可以存放副本的文件夹。")
        directory = str(path)
        device = str(path.stat().st_dev)
    with _lock:
        if (directory != db.get_setting("backup_copy_directory", "")
                or device != db.get_setting("backup_copy_device", "")):
            db.set_settings({"backup_copy_directory": directory, "backup_copy_device": device,
                             "backup_copy_status": "{}"})
        return copy_latest_auto()


def drills(limit=20):
    return db.query("SELECT id,name,created_at AS at,ok,detail FROM backup_drills ORDER BY id DESC LIMIT ?",
                    (max(1, min(100, int(limit))),))


def drill(name=""):
    """恢复演练：在只读连接里打开备份，校验结构并统计数量，不动线上数据。"""
    if db._is_pg():
        return _pg_drill(name)
    rows = list_backups()
    if not rows:
        raise ValueError("还没有备份，无法演练。")
    name = name or rows[0]["name"]
    path = _backup_path(name)
    if not os.path.isfile(path):
        raise ValueError("备份不存在。")
    started = time.time()
    try:
        _integrity(path)
        connection = sqlite3.connect(_ro_uri(path), uri=True)
        try:
            counts = {table: connection.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
                      for table in ("accounts", "batches", "posts", "comments", "reports")}
            sample = connection.execute("SELECT title FROM posts ORDER BY id DESC LIMIT 1").fetchone()
        finally:
            connection.close()
        live = {table: db.one("SELECT COUNT(*) AS n FROM %s" % table)["n"]
                for table in ("accounts", "batches", "posts", "comments", "reports")}
        detail = "备份可正常打开：%s；最近作品：%s" % (
            "，".join("%s %d" % (key, value) for key, value in counts.items()),
            (sample[0] if sample else "无"))
        result = {"ok": True, "name": name, "at": db.now(), "counts": counts,
                  "live_counts": live, "detail": detail,
                  "seconds": round(time.time() - started, 2)}
    except (ValueError, sqlite3.Error) as error:
        result = {"ok": False, "name": name, "at": db.now(), "counts": {},
                  "live_counts": {}, "detail": str(error)[:300],
                  "seconds": round(time.time() - started, 2)}
    db.insert("backup_drills", {"name": name, "created_at": result["at"],
                                "ok": 1 if result["ok"] else 0, "detail": result["detail"]})
    _log("drill %s %s" % (name, "ok" if result["ok"] else "failed"))
    return result


def auto_drill_due():
    last = db.one("SELECT created_at AS at FROM backup_drills ORDER BY id DESC LIMIT 1")
    if not last:
        return True
    try:
        return (time.time() - datetime.fromisoformat(last["at"]).timestamp()) >= 7 * 24 * 60 * 60
    except (TypeError, ValueError):
        return True


def run_auto_once():
    info = create("auto") if auto_due() else None
    copy_latest_auto()
    return info


def start_auto():
    """启动每日自动备份线程（幂等）。PostgreSQL 模式用 pg_dump。"""
    with _lock:
        if _auto_state["started"]:
            return
        _auto_state["started"] = True

    def loop():
        while True:
            try:
                info = run_auto_once()
                if info:
                    _log("auto %s" % info["name"])
                if auto_drill_due():
                    drill()
            except Exception as error:                       # noqa: BLE001
                _log("auto failed: %s" % str(error)[:200])
            time.sleep(3600)

    threading.Thread(target=loop, name="lct-backup", daemon=True).start()
