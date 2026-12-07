"""清理 data/videos 下已经没有任何数据库引用的视频文件。

默认只预览，确认后再加 --apply 删除：

    python tools/cleanup_videos.py
    python tools/cleanup_videos.py --apply
"""
import argparse
import os
import sqlite3

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.abspath(os.environ.get("LCT_DATA_DIR") or os.path.join(ROOT, "data"))
DB = os.path.join(DATA_DIR, "workbench.db")
VIDEO_DIR = os.path.join(DATA_DIR, "videos")
SUFFIXES = (".mp4", ".m4v", ".webm", ".mov")


def referenced_paths(connection):
    refs = set()
    for table, column in (("posts", "video_path"), ("videos", "path")):
        try:
            rows = connection.execute(
                "SELECT %s FROM %s WHERE COALESCE(%s, '') <> ''" % (column, table, column))
        except sqlite3.OperationalError:
            continue
        for (path,) in rows:
            refs.add(os.path.normcase(os.path.abspath(path)))
    return refs


def main():
    parser = argparse.ArgumentParser(description="删除 data/videos 下没有数据库引用的视频")
    parser.add_argument("--apply", action="store_true", help="真正删除（默认只预览）")
    args = parser.parse_args()

    if not os.path.isfile(DB):
        raise SystemExit("找不到数据库：%s" % DB)
    if not os.path.isdir(VIDEO_DIR):
        raise SystemExit("找不到视频目录：%s" % VIDEO_DIR)

    with sqlite3.connect("file:%s?mode=ro" % DB.replace("\\", "/"), uri=True) as connection:
        refs = referenced_paths(connection)

    orphans, total = [], 0
    for name in sorted(os.listdir(VIDEO_DIR)):
        path = os.path.join(VIDEO_DIR, name)
        if not os.path.isfile(path) or not name.lower().endswith(SUFFIXES):
            continue
        if os.path.normcase(os.path.abspath(path)) in refs:
            continue
        orphans.append(path)
        total += os.path.getsize(path)

    print("引用中的视频：%d 个" % len(refs))
    print("无引用视频：%d 个，共 %.1f MB" % (len(orphans), total / 1e6))
    if not orphans:
        return
    if not args.apply:
        for path in orphans[:5]:
            print("  预览：%s" % os.path.basename(path))
        print("未删除。确认后执行：python tools/cleanup_videos.py --apply")
        return

    removed = 0
    for path in orphans:
        try:
            os.remove(path)
            removed += 1
        except OSError as error:
            print("跳过 %s：%s" % (os.path.basename(path), error))
    print("已删除 %d 个文件，释放 %.1f MB" % (removed, total / 1e6))


if __name__ == "__main__":
    main()
