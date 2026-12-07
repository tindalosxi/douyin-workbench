"""PostgreSQL advisory lock leader election.

多 worker 时只允许一个进程跑自动同步、备份、任务队列和采集；其他进程只处理 API。
SQLite 单实例模式不需要这个模块。
"""
from __future__ import annotations

import os
import threading
import time

_LOCK_ID = 0x4C43544C  # "LCTL"
_local = threading.local()
_state = {"leader": False, "connection": None, "thread": None}
_lock = threading.Lock()


def enabled():
    url = (os.environ.get("LCT_DB_URL", "") or "").strip().lower()
    return url.startswith(("postgres://", "postgresql://")) and os.environ.get("LCT_MULTI_WORKER") == "1"


def is_leader():
    return bool(_state["leader"])


def _try_lock():
    import psycopg
    connection = psycopg.connect(os.environ["LCT_DB_URL"], autocommit=True)
    cursor = connection.execute("SELECT pg_try_advisory_lock(%s)", (_LOCK_ID,))
    return connection, bool(cursor.fetchone()[0])


def _loop(start_schedulers):
    while True:
        connection = None
        try:
            connection, got = _try_lock()
            if not got:
                connection.close()
                time.sleep(5)
                continue
            _state["leader"] = True
            _state["connection"] = connection
            start_schedulers()
            # 持有会话级 advisory lock；连接断开时 PostgreSQL 自动释放。
            while True:
                time.sleep(30)
                connection.execute("SELECT 1")
        except Exception:
            _state["leader"] = False
            _state["connection"] = None
            try:
                if connection is not None:
                    connection.close()
            except Exception:
                pass
            time.sleep(5)


def start(start_schedulers):
    """启动 leader 竞争线程；只有拿到锁的进程执行 start_schedulers。"""
    if not enabled():
        start_schedulers()
        return False
    with _lock:
        if _state["thread"] is not None:
            return True
        thread = threading.Thread(target=_loop, args=(start_schedulers,),
                                  name="lct-leader", daemon=True)
        _state["thread"] = thread
        thread.start()
        return True
