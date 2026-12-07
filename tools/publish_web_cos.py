"""把 web/ 静态资源发布到腾讯云 COS。

用法：
  python tools/publish_web_cos.py --dry-run
  python tools/publish_web_cos.py

需要先配置 core/object_storage.py 说明里的 LCT_COS_* 环境变量。
默认上传：
  index.html
  web/**.js|css|png|svg|woff...
到 COS 桶根目录；如需子目录，设置 LCT_COS_WEB_PREFIX 或传 --prefix。
静态资源前缀和备份前缀（LCT_COS_PREFIX）互不影响。

注意：COS 只托管静态资源，/api 仍需由云服务器或 CDN 反代回源。
"""
from __future__ import annotations

import argparse
import mimetypes
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
from core import object_storage  # noqa: E402


SKIP_DIRS = {"__pycache__", ".git", "node_modules"}
SKIP_SUFFIXES = (".bak", ".map", ".log", ".tmp", ".pyc")


def content_type(path):
    guessed = mimetypes.guess_type(path)[0] or "application/octet-stream"
    if guessed.startswith("text/") or guessed in ("application/javascript", "application/json"):
        guessed += "; charset=utf-8"
    return guessed


def cache_control(path):
    name = path.lower()
    if name.endswith(".html"):
        return "no-cache"
    if name.endswith((".js", ".css")):
        # 资源 URL 带 ?v=，短缓存足够；更新时改版本号即可。
        return "public,max-age=3600"
    if name.endswith((".png", ".jpg", ".jpeg", ".webp", ".svg", ".woff", ".woff2")):
        return "public,max-age=86400"
    return "public,max-age=3600"


def iter_files():
    index = os.path.join(BASE, "web", "index.html")
    if os.path.isfile(index):
        yield index, "index.html"
    web = os.path.join(BASE, "web")
    for root, dirs, files in os.walk(web):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            lower = name.lower()
            if lower.endswith(SKIP_SUFFIXES) or ".bak" in lower:
                continue
            path = os.path.join(root, name)
            if os.path.normcase(path) == os.path.normcase(index):
                continue
            rel = os.path.relpath(path, BASE).replace(os.sep, "/")
            yield path, rel


def index_bytes(path, prefix):
    html = open(path, encoding="utf-8").read()
    if not prefix:
        return html.encode("utf-8")
    base = "/" + prefix.strip("/") + "/"
    if "<base " not in html[:2000]:
        html = html.replace("<head>", '<head>\n<base href="' + base + '">', 1)
    # 带前缀时把根路径资源改成相对路径，API 仍走站点根 /api。
    html = re.sub(r'(\b(?:src|href)=["\'])/web/', r'\g<1>web/', html)
    return html.encode("utf-8")


def upload_one(path, key, prefix, dry_run):
    if dry_run:
        return key, os.path.getsize(path), "dry-run"
    if key == "index.html":
        body = index_bytes(path, prefix)
        object_storage.put_bytes(key, body, content_type=content_type(path),
                                 cache_control=cache_control(path), prefix=prefix)
        return key, len(body), "ok"
    object_storage.put_file(key, path, content_type=content_type(path),
                            cache_control=cache_control(path), prefix=prefix)
    return key, os.path.getsize(path), "ok"


def verify(prefix):
    """写入、回读、删除一个临时对象，验证真实 COS 连通性。"""
    key = ".lct-healthcheck-%d.txt" % int(time.time())
    body = ("lct cos healthcheck %d" % int(time.time())).encode("utf-8")
    object_storage.put_bytes(key, body, content_type="text/plain; charset=utf-8",
                             cache_control="no-cache", prefix=prefix)
    try:
        got = object_storage.get_bytes(key, prefix=prefix)
        if got != body:
            raise RuntimeError("回读内容与写入不一致")
        print("COS 校验通过：写入 / 回读一致（%s）" % key)
    finally:
        try:
            object_storage.delete(key, prefix=prefix)
        except Exception as error:  # noqa: BLE001 - 临时对象删除失败不影响主流程
            print("COS 临时对象删除失败：%s" % error, file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description="发布 web 静态资源到腾讯云 COS")
    parser.add_argument("--dry-run", action="store_true", help="只列出将上传的文件")
    parser.add_argument("--verify", action="store_true", help="上传前后做一次 COS 写入/回读/删除校验")
    parser.add_argument("--verify-only", action="store_true", help="只做 COS 连通性校验，不发布文件")
    parser.add_argument("--prefix", default=None, help="静态资源前缀；默认 LCT_COS_WEB_PREFIX")
    parser.add_argument("--workers", type=int, default=4, help="并发上传数（默认 4）")
    args = parser.parse_args()

    state = object_storage.status()
    if not state["configured"] and not args.dry_run:
        print("COS 未配置。请设置 LCT_COS_SECRET_ID / LCT_COS_SECRET_KEY / "
              "LCT_COS_BUCKET / LCT_COS_REGION。", file=sys.stderr)
        return 2
    prefix = (args.prefix if args.prefix is not None else state.get("web_prefix") or "").strip().strip("/")
    if args.verify or args.verify_only:
        try:
            verify(prefix)
        except Exception as error:  # noqa: BLE001 - CLI 统一返回失败码
            print("COS 校验失败：%s" % error, file=sys.stderr)
            return 1
        if args.verify_only:
            return 0
    files = list(iter_files())
    if not files:
        print("web/ 下没有可发布文件。", file=sys.stderr)
        return 2
    print("目标：%s / prefix=%s / %d 个文件%s" % (
        state.get("host") or "local", prefix or "(bucket root)", len(files),
        " / dry-run" if args.dry_run else ""))
    failures = []
    total = 0
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {
            pool.submit(upload_one, path, key, prefix, args.dry_run): (path, key)
            for path, key in files
        }
        for future in as_completed(futures):
            path, key = futures[future]
            try:
                uploaded, size, result = future.result()
                total += size
                print("%-5s %8d  %s" % (result, size, uploaded))
            except Exception as error:  # noqa: BLE001 - 汇总所有失败后统一退出
                failures.append((key, str(error)))
                print("FAIL  %s  %s" % (key, error), file=sys.stderr)
    print("完成：%d 个文件，%.1f KB，失败 %d" % (len(files) - len(failures), total / 1024, len(failures)))
    if failures:
        for key, error in failures[:10]:
            print("  %s -> %s" % (key, error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
