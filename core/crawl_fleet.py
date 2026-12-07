"""按需求并发采集：把一次采集拆成若干分片，每个分片换一个出口地址同时跑。

原来的关键词搜索是「一个地址、一个关键词、一个标签页，一页一页滚」，
所以想要几百条就得等很久，而且同一个 IP 连续请求很快就会被要求滑块验证。
这里把「要什么」和「怎么跑」分开：

    需求 = 关键词 × 排序 × 标签页 × 筛选条件 × 目标条数
    跑法 = 每个分片挑一个出口地址（地址池），几个分片同时跑，凑够目标就收工

并发只发生在「分片」这一层：同一个地址不会被两个分片同时用，
每个地址的请求间隔由 browser 层按地址单独控制，被拦就换地址重试。
"""
import os
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import addresspool, browser, db

_WORK_ID = re.compile(r"/(?:video|note)/(\d+)")
# 一个采集浏览器（含渲染进程）大约吃多少内存：按这个估「同时开几台」
BROWSER_FOOTPRINT_MB = 700
MAX_PARALLEL = 8


def work_id(row):
    """作品唯一标识：抖音作品 id（链接里取），没有链接就退化成标题。"""
    url = str((row or {}).get("链接") or (row or {}).get("url") or "")
    match = _WORK_ID.search(url)
    if match:
        return match.group(1)
    title = str((row or {}).get("标题") or (row or {}).get("title") or "").strip()
    return "t:" + title if title else ""


def free_memory_mb():
    """可用物理内存（MB）。读不到就返回 0，让调用方退回保守值。"""
    try:
        if os.name == "nt":
            import ctypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            status = MemoryStatus()
            status.dwLength = ctypes.sizeof(MemoryStatus)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return 0
            return int(status.ullAvailPhys / (1024 * 1024))
        with open("/proc/meminfo", "r", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except Exception:
        return 0
    return 0


def capacity(requested=None):
    """同时能开几台采集浏览器：受当前可用内存和硬上限约束。

    500 条这种量级靠的是「分片多、每个分片深」，不是无限堆浏览器：
    16 台无头 Edge 在 16G 机器上就会把内存吃满、互相拖慢，反而更容易超时。
    配置里的并发上限由调用方（tasks）自己先收一遍，这里只负责别把机器压死。
    """
    wanted = int(requested if requested is not None else MAX_PARALLEL)
    free = free_memory_mb()
    by_memory = MAX_PARALLEL if not free else max(1, int(free / BROWSER_FOOTPRINT_MB))
    return max(1, min(int(wanted or 1), by_memory, MAX_PARALLEL))


def plan(keyword, sorts, per_shard=20, extra_queries=(), extra=None, tabs=None):
    """把用户需求拆成分片。

    - 多个关键词：每个关键词一个分片（各用各的关键词过滤，互不干扰）；
    - 单个关键词：按排序各来一个分片。抖音不同排序返回的是不同的候选池，
      并行扫两个排序比在一个排序里死命翻页更快，也不会更惹眼；
    - tabs：同一排序下「视频 / 综合」两个标签页也是不同的候选池，
      要冲大数量时可以把两个标签页都排进去。
    """
    keyword = " ".join(str(keyword or "").split())
    queries = []
    for word in [keyword] + [str(q).strip() for q in (extra_queries or [])]:
        if word and word not in [q["keyword"] for q in queries]:
            queries.append({"keyword": word})
    if not queries:
        return []
    # tabs 里的 None/"" 都表示「默认标签页」，不能因为过滤掉 None 就一个分片都不排
    tab_list = [tab or "" for tab in (tabs if tabs else [""])] or [""]
    if len(queries) > 1:
        for query in queries:
            query["sort"] = (sorts or ["综合排序"])[0] if sorts else "综合排序"
        return queries
    chosen = [s for s in (sorts or ["综合排序"]) if s]
    if not chosen:
        chosen = ["综合排序"]
    out = []
    for sort in chosen:
        for tab in tab_list:
            out.append({"keyword": queries[0]["keyword"], "sort": sort, "tab": tab})
    return out


def run_details(urls, workers=2, attempts=2, timeout=None, on_progress=None):
    """多链接详情并发采集：链接切成几份，每份换一个出口地址同时跑。

    单条 12 秒左右的详情页等待是串行的主要成本；地址池有 N 个地址就大约快 N 倍。
    返回合并去重后的行、失败明细，以及每个分片用了哪些地址。
    """
    urls = [str(u).strip() for u in (urls or []) if str(u).strip()]
    if not urls:
        return {"ok": False, "rows": [], "failures": [], "shards": [], "stopped": "no_url"}
    workers = max(1, min(int(workers or 1), capacity(), len(urls)))
    chunks = [urls[index::workers] for index in range(workers)]
    rows, seen, failures, shards = [], set(), [], []
    lock = threading.Lock()

    def run_one(chunk):
        try:
            result = browser.collect_pooled(
                mode="batch_details", limit=len(chunk),
                timeout=timeout or max(60, len(chunk) * 15 + 30),
                do_ingest=False, extra={"urls": chunk})
            with lock:
                for row in result.get("raw_rows") or []:
                    key = work_id(row) or str(row.get("链接") or "")
                    if key and key not in seen:
                        seen.add(key)
                        rows.append(row)
                failures.extend(result.get("failures") or [])
                shards.append({"urls": len(chunk), "rows": int(result.get("rows") or 0),
                               "error": str(result.get("error") or ""),
                               "attempts": result.get("pool_attempts") or []})
                done, kept = len(shards), len(rows)
        finally:
            db.close_connection()
        if on_progress:
            try:
                on_progress(done, len(chunks), kept)
            except Exception:
                pass
        return result

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="detail-shard") as pool:
        from . import trace
        futures = [trace.submit(pool, run_one, chunk) for chunk in chunks]
        for future in futures:
            try:
                future.result()
            except Exception as exc:
                with lock:
                    shards.append({"urls": 0, "rows": 0,
                                   "error": "%s: %s" % (type(exc).__name__, exc)})
    return {"ok": bool(rows), "rows": rows, "failures": failures, "shards": shards,
            "requested": len(urls), "stopped": "done", "workers": workers,
            "pool": addresspool.stats()}


def run(queries, target=20, workers=2, attempts=2, timeout=180, limit_per_shard=20,
        base_extra=None, accept=None, on_progress=None):
    """并发跑完这些分片，返回去重后的候选行。

    on_progress(done, total, kept) 会被每个分片结束时调用一次，任务进度页据此显示进度。
    """
    queries = [q for q in (queries or []) if str(q.get("keyword") or "").strip()]
    target = max(1, int(target or 20))
    limit_per_shard = max(1, min(int(limit_per_shard or 20), 400))
    if not queries:
        return {"ok": False, "rows": [], "shards": [], "stopped": "no_query",
                "notes": ["没有可执行的关键词"]}
    # 同时开几台浏览器：地址够多也不该超过内存允许的数量
    workers = max(1, min(int(workers or 1), capacity(), len(queries)))
    stop = threading.Event()
    lock = threading.Lock()
    rows, seen, shards = [], set(), []
    started = {}

    def run_one(index, query):
        if stop.is_set():
            return None
        started[index] = db.now()
        try:
            if index:
                # 十几台浏览器同一毫秒弹起来会把 CPU 和连接数顶满，错开一点，
                # 顺带也让请求节奏不那么像脚本。
                time.sleep(random.uniform(0.2, 2.0))
            return _run_shard(index, query)
        finally:
            db.close_connection()   # 分片线程用完就释放库连接

    def _run_shard(index, query):
        extra = {**(base_extra or {}), "sort": query.get("sort") or (base_extra or {}).get("sort") or "综合排序"}
        if query.get("tab"):
            extra["force_tab"] = query["tab"]
        result = browser.collect_pooled(
            mode="keyword_search", attempts=attempts, keyword=query["keyword"],
            limit=limit_per_shard, timeout=max(60, int(timeout or 180)),
            do_ingest=False, extra=extra)
        raw = result.get("raw_rows") or []
        added = 0
        with lock:
            dedupe = set(seen)
            for row in raw:
                if stop.is_set():
                    break
                if accept and not accept(row):
                    continue
                key = work_id(row)
                if not key or key in dedupe:
                    continue
                dedupe.add(key)
                seen.add(key)
                rows.append({**row, "_query": query["keyword"], "_sort": extra["sort"]})
                added += 1
                if len(rows) >= target:
                    stop.set()
                    break
            shards.append({
                "keyword": query["keyword"], "sort": extra["sort"],
                "tab": query.get("tab") or "", "rows": added,
                "received": len(raw), "at": started.get(index),
                "pages": result.get("search_pages"),
                "seen": result.get("search_seen"),
                "stop": result.get("search_stop") or "",
                "error": str(result.get("error") or ""),
                "attempts": result.get("pool_attempts") or [],
                "addresses": [item.get("address") for item in (result.get("pool_attempts") or [])],
            })
            done = len(shards)
            kept = len(rows)
        if on_progress:
            try:
                on_progress(done, len(queries), kept)
            except Exception:  # 进度显示失败不能影响采集本身
                pass
        return result

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="crawl-shard") as pool:
        from . import trace
        futures = [trace.submit(pool, run_one, index, query) for index, query in enumerate(queries)]
        for future in futures:
            try:
                future.result()
            except Exception as exc:  # 单个分片炸了只影响它自己
                with lock:
                    shards.append({"keyword": "", "error": "%s: %s" % (type(exc).__name__, exc),
                                   "rows": 0, "received": 0})

    rows = rows[:target]
    notes = []
    blocked = sum(1 for item in shards if item.get("error") in ("RISK_RESPONSE", "CAPTCHA_REQUIRED")
                  or any(a.get("verdict") == "risk" for a in item.get("attempts") or []))
    if blocked:
        notes.append("%d 个分片遇到风控拦截（已冷却对应地址）" % blocked)
    if stop.is_set():
        notes.append("已凑到目标条数，提前收工")
    return {"ok": bool(rows), "rows": rows, "shards": shards,
            "stopped": "target_reached" if stop.is_set() else "queries_done",
            "notes": notes, "target": target,
            "workers": workers, "pool": addresspool.stats()}
