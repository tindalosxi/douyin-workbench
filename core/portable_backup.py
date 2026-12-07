"""离线打包 SQLite 和本地素材，在新数据目录中恢复。"""

import json
import os
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path, PurePosixPath

from . import backup, db, instance_lock


FORMAT = "lct.sqlite-media.v1"
MEDIA_DIRS = ("videos", "frames", "clips", "covers", "copy-uploads")
DATABASE = "workbench.db"
MANIFEST = "manifest.json"
PATH_COLUMNS = (("posts", "video_path"), ("videos", "path"), ("shots", "frame"))
DEVICE_NAMES = {"CON", "PRN", "AUX", "NUL"} | {
    prefix + suffix for prefix in ("COM", "LPT") for suffix in "123456789¹²³"
}


def _relative_media(value, data_dir, base_dir):
    if value.startswith("data/frames/"):
        relative = value.removeprefix("data/")
        return relative if _safe_member(relative) else None
    path = Path(os.path.abspath(os.path.join(base_dir, value)))
    if not path.is_relative_to(data_dir):
        return None
    relative = path.relative_to(data_dir)
    if len(relative.parts) > 1 and relative.parts[0] in MEDIA_DIRS:
        return relative.as_posix()
    return None


def create(destination):
    """需要停掉来源实例，保证数据库和媒体来自同一时点。"""
    if db._is_pg():
        raise ValueError("数据库与素材整包需要 SQLite。")
    source = Path(db.DB_PATH).resolve()
    if not source.is_file():
        raise ValueError("数据目录里没有 SQLite 数据库。")
    data_dir = Path(db.DATA_DIR).resolve()
    destination = Path(destination).resolve()
    if destination.is_relative_to(data_dir):
        parts = destination.relative_to(data_dir).parts
        if not parts or parts[0] in MEDIA_DIRS:
            raise ValueError("请将备份包保存到素材目录之外。")
    if destination.exists():
        raise FileExistsError(destination)
    lock = instance_lock.acquire()
    if lock is None:
        raise ValueError("工作台仍在运行。请先结束任务并关闭该数据目录的实例。")
    try:
        with tempfile.TemporaryDirectory(prefix=".lct-bundle-", dir=destination.parent) as folder:
            stage = Path(folder)
            snapshot = stage / DATABASE
            with closing(sqlite3.connect(backup._ro_uri(str(source)), uri=True)) as original, \
                 closing(sqlite3.connect(snapshot)) as copy:
                original.backup(copy)
            backup._integrity(str(snapshot))
            files = []
            for name in MEDIA_DIRS:
                root = data_dir / name
                if root.is_dir() and root.resolve().is_relative_to(data_dir):
                    files.extend(path for path in root.rglob("*") if path.is_file() and not path.is_symlink()
                                 and path.resolve().is_relative_to(root.resolve()))
            bundle = stage / "bundle.zip"
            with zipfile.ZipFile(bundle, "x", compression=zipfile.ZIP_STORED) as archive:
                archive.writestr(MANIFEST, json.dumps({"format": FORMAT,
                    "data_dir": str(data_dir), "base_dir": db.BASE_DIR}, ensure_ascii=False))
                archive.write(snapshot, DATABASE)
                for path in sorted(files):
                    archive.write(path, path.relative_to(data_dir).as_posix())
            if destination.exists():
                raise FileExistsError(destination)
            bundle.rename(destination)
        return {"files": len(files), "archive": str(destination)}
    finally:
        instance_lock.release(lock)


def _safe_member(name):
    path = PurePosixPath(name)
    if (not path.parts or path.as_posix() != name or path.is_absolute()
            or any(part in (".", "..") or part.endswith((".", " "))
                   or any(c in part for c in '\\:*?"<>|') or any(ord(c) < 32 for c in part)
                   or part.split(".", 1)[0].rstrip().upper() in DEVICE_NAMES for part in path.parts)):
        return False
    return name in (MANIFEST, DATABASE) or (len(path.parts) > 1 and path.parts[0] in MEDIA_DIRS)


def restore(archive_path, destination):
    """先在临时目录校验，再发布到全新的目标目录。"""
    target = Path(destination).resolve()
    if target.exists():
        raise FileExistsError(target)
    with tempfile.TemporaryDirectory(prefix=".lct-restore-", dir=target.parent) as folder:
        stage = Path(folder) / "data"
        stage.mkdir()
        with zipfile.ZipFile(archive_path) as archive:
            names = archive.namelist()
            unique = {name.casefold() for name in names}
            if (len(unique) != len(names) or not {MANIFEST, DATABASE} <= set(names)
                    or not all(_safe_member(name) for name in names)
                    or archive.getinfo(MANIFEST).file_size > 16384):
                raise ValueError("备份包包含不支持的路径或重复文件。")
            manifest = json.loads(archive.read(MANIFEST))
            if (not isinstance(manifest, dict) or manifest.get("format") != FORMAT
                    or not all(isinstance(manifest.get(key), str) and Path(manifest[key]).is_absolute()
                               for key in ("data_dir", "base_dir"))):
                raise ValueError("备份包格式无法识别。")
            for name in names:
                if name == MANIFEST:
                    continue
                file = stage / name
                file.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(name) as reader, file.open("xb") as writer:
                    shutil.copyfileobj(reader, writer)
        database = stage / DATABASE
        backup._integrity(str(database))
        old_root, old_base = Path(manifest["data_dir"]), Path(manifest["base_dir"])
        missing = set()
        with closing(sqlite3.connect(database)) as connection, connection:
            for table, column in PATH_COLUMNS:
                values = connection.execute(f"SELECT DISTINCT {column} FROM {table} WHERE {column}<>''").fetchall()
                for (value,) in values:
                    relative = _relative_media(value, old_root, old_base)
                    if not relative or not (stage / relative).is_file():
                        missing.add(value)
                    if not relative:
                        continue
                    replacement = "data/" + relative if column == "frame" else str(target / relative)
                    connection.execute(f"UPDATE {table} SET {column}=? WHERE {column}=?", (replacement, value))
            # 绑定信息和配置保留。另一个目录使用自己的浏览器配置。
            connection.execute("UPDATE settings SET value='' WHERE key='cdp_profile'")
        backup._integrity(str(database))
        if target.exists():
            raise FileExistsError(target)
        stage.rename(target)
    return {"data_dir": str(target), "files": len(names) - 2, "missing_media": len(missing)}
