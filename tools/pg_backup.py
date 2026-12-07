"""PostgreSQL 备份/恢复（pg_dump/pg_restore）。

内置的 data/backups 只适用于 SQLite；切到 PostgreSQL 后用本工具或云数据库快照。
用法：
  python tools/pg_backup.py --out data/backups/pg-YYYYmmdd.dump
  python tools/pg_backup.py --restore data/backups/pg-YYYYmmdd.dump --yes
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from datetime import datetime

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
from core import db, object_storage  # noqa: E402


def find_tool(name, env_name):
    explicit = os.environ.get(env_name, "").strip()
    if explicit and os.path.isfile(explicit):
        return explicit
    found = shutil.which(name)
    if found:
        return found
    try:
        import pgserver
        candidate = os.path.join(os.path.dirname(pgserver.__file__), "pginstall", "bin", name + ".exe")
        if os.path.isfile(candidate):
            return candidate
    except Exception:
        pass
    return ""


def run(command, timeout=600):
    print(" ".join(command))
    return subprocess.run(command, timeout=timeout, text=True,
                          capture_output=True, encoding="utf-8", errors="replace")


def main():
    parser = argparse.ArgumentParser(description="PostgreSQL 备份/恢复")
    parser.add_argument("--pg-url", default=os.environ.get("LCT_PG_URL", ""))
    parser.add_argument("--out", default="")
    parser.add_argument("--restore", default="")
    parser.add_argument("--yes", action="store_true", help="恢复前确认")
    parser.add_argument("--upload-cos", action="store_true", help="备份成功后上传 COS")
    args = parser.parse_args()
    url = (args.pg_url or os.environ.get("LCT_DB_URL", "")).strip()
    if not url.lower().startswith(("postgres://", "postgresql://")):
        print("需要 PostgreSQL DSN（--pg-url 或 LCT_DB_URL）。", file=sys.stderr)
        return 2

    if args.restore:
        if not args.yes:
            print("恢复会覆盖目标库，确认后加 --yes。", file=sys.stderr)
            return 2
        tool = find_tool("pg_restore", "LCT_PG_RESTORE")
        if not tool:
            print("找不到 pg_restore，请设置 LCT_PG_RESTORE。", file=sys.stderr)
            return 2
        done = run([tool, "--clean", "--if-exists", "--no-owner", "--no-acl",
                    "--dbname", url, args.restore])
        if done.returncode:
            print(done.stderr[-1000:], file=sys.stderr)
            return done.returncode
        print("恢复完成。")
        return 0

    out = args.out or os.path.join(db.DATA_DIR, "backups",
                                   "pg-%s.dump" % datetime.now().strftime("%Y%m%d-%H%M%S"))
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    tool = find_tool("pg_dump", "LCT_PG_DUMP")
    if not tool:
        print("找不到 pg_dump，请设置 LCT_PG_DUMP。", file=sys.stderr)
        return 2
    done = run([tool, "--format=custom", "--no-owner", "--no-acl", "--file", out, url])
    if done.returncode:
        print(done.stderr[-1000:], file=sys.stderr)
        return done.returncode
    size = os.path.getsize(out)
    print("备份完成：%s（%d bytes）" % (out, size))
    if args.upload_cos:
        if not object_storage.configured():
            print("COS 未配置，跳过上传。", file=sys.stderr)
            return 1
        key = "backups/postgres/" + os.path.basename(out)
        object_storage.put_file(key, out, content_type="application/octet-stream",
                                cache_control="private,max-age=0")
        print("已上传：" + key)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
