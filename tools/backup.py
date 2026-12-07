"""命令行备份/回退（适合管理员在终端或计划任务里用）。

    python tools/backup.py list
    python tools/backup.py create
    python tools/backup.py restore workbench-20261128-135501-123-auto.db
    python tools/backup.py auto          # 到点才备，可放进计划任务
"""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import backup, portable_backup  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description="工作台数据库备份与回退")
    parser.add_argument("command", choices=("list", "create", "restore", "auto", "bundle-create", "bundle-restore"))
    parser.add_argument("name", nargs="?", help="数据库备份文件名或整包路径")
    parser.add_argument("--to", help="整包恢复使用的新数据目录")
    args = parser.parse_args()

    if args.command == "bundle-create":
        if not args.name:
            parser.error("bundle-create 需要输出 ZIP 路径")
        info = portable_backup.create(args.name)
        print("已备份数据库和 %d 个素材文件。%s" % (info["files"], info["archive"]))
        return
    if args.command == "bundle-restore":
        if not args.name or not args.to:
            parser.error("bundle-restore 需要 ZIP 路径和 --to 新数据目录")
        info = portable_backup.restore(args.name, args.to)
        print("已恢复数据库和 %d 个素材文件。%s" % (info["files"], info["data_dir"]))
        if info["missing_media"]:
            print("有 %d 个素材引用不在包内或原文件已缺失。" % info["missing_media"])
        return

    if args.command == "list":
        rows = backup.list_backups()
        if not rows:
            print("还没有备份。执行 python tools/backup.py create 生成第一份。")
            return
        print("%-46s %-14s %10s  %s" % ("文件名", "类型", "大小", "时间"))
        for row in rows:
            print("%-46s %-14s %8.1f MB  %s" % (
                row["name"], row["kind"], row["size"] / 1024 / 1024, row["at"]))
        return

    if args.command == "create":
        info = backup.create("manual")
        print("已备份：%s（%.1f MB）" % (info["name"], info["size"] / 1024 / 1024))
        return

    if args.command == "auto":
        info = backup.run_auto_once()
        print("已自动备份：%s" % info["name"] if info else "今天已有自动备份，跳过。")
        return

    if not args.name:
        raise SystemExit("restore 需要备份文件名，例如 workbench-20261128-135501-123-auto.db")
    result = backup.restore(args.name)
    print("已回退到：%s" % result["restored"]["name"])
    print("回退前数据已保存为：%s" % result["safety"]["name"])


if __name__ == "__main__":
    main()
