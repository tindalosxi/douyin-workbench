"""在后台等待旧进程退出，然后重启工作台（供管理端“重启服务”调用）。"""
import argparse
import os
import socket
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG = os.path.join(ROOT, "data", "restart.log")


def port_open(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.6):
            return True
    except OSError:
        return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--root", default=ROOT)
    args = parser.parse_args()
    os.makedirs(os.path.join(args.root, "data"), exist_ok=True)
    for _ in range(120):
        if not port_open(args.port):
            break
        time.sleep(0.5)
    else:
        with open(LOG, "a", encoding="utf-8") as handle:
            handle.write("%s 旧进程没有释放端口 %d，放弃重启\n" % (time.strftime("%F %T"), args.port))
        return 1
    env = os.environ.copy()
    env["LCT_PORT"] = str(args.port)
    env["LCT_NO_BROWSER"] = "1"
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write("%s 重启工作台（端口 %d）\n" % (time.strftime("%F %T"), args.port))
        subprocess.Popen([sys.executable, "server.py"], cwd=args.root, env=env,
                         stdout=handle, stderr=handle, close_fds=True,
                         creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
                         | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                         | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
