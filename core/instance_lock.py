"""同一个数据目录只允许一个写实例。

SQLite + 进程内任务队列不支持两个写实例共享同一个 data 目录：
两个队列会重复消费任务，采集也会互相覆盖。这个锁在进程存活期间持有，
进程退出（包括重启 helper 杀掉旧进程）后由操作系统自动释放。
"""
import os

try:
    import msvcrt
except ImportError:            # Unix
    msvcrt = None
    import fcntl
else:
    fcntl = None


def _path():
    from . import db
    return os.path.join(db.DATA_DIR, "server.lock")


def acquire():
    path = _path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    handle = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        if msvcrt is not None:
            msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(handle)
        return None
    os.ftruncate(handle, 0)
    os.write(handle, str(os.getpid()).encode("ascii"))
    return handle


def release(handle):
    if handle is None:
        return
    try:
        if msvcrt is not None:
            msvcrt.locking(handle, msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(handle, fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        os.close(handle)
    except OSError:
        pass
