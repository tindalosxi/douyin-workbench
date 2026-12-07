"""宿主模式账号管理。

    python tools/host_admin.py create-admin admin
    python tools/host_admin.py create-user editor1 --role editor
    python tools/host_admin.py list
    python tools/host_admin.py reset-password editor1
    python tools/host_admin.py disable editor1
    python tools/host_admin.py enable editor1

密码也可以临时用 --password 传入（不推荐，留在历史里）。
"""
import argparse
import getpass
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import db, host_auth  # noqa: E402


def ask_password():
    first = getpass.getpass("密码（至少 8 位）：")
    second = getpass.getpass("再输一次：")
    if first != second:
        raise SystemExit("两次密码不一致。")
    return first


def main():
    parser = argparse.ArgumentParser(description="工作台宿主账号管理")
    parser.add_argument("command", choices=("create-admin", "create-user", "list",
                                            "reset-password", "disable", "enable"))
    parser.add_argument("username", nargs="?")
    parser.add_argument("--role", default="editor", choices=("editor", "viewer"))
    parser.add_argument("--password", default="")
    args = parser.parse_args()
    db.init()
    host_auth.ensure_tables()

    if args.command == "list":
        users = host_auth.list_users()
        if not users:
            print("还没有宿主账号。先运行 create-admin。")
            return
        print("%-4s %-20s %-8s %-8s %s" % ("ID", "用户名", "角色", "状态", "创建时间"))
        for user in users:
            print("%-4s %-20s %-8s %-8s %s" % (
                user["id"], user["username"], user["role"],
                "停用" if user["disabled"] else "正常", user["created_at"]))
        return

    if not args.username:
        raise SystemExit("需要用户名。")
    password = args.password or ask_password()

    if args.command == "create-admin":
        host_auth.create_user(args.username, password, "admin", "管理员")
        print("已创建管理员：%s" % args.username)
    elif args.command == "create-user":
        host_auth.create_user(args.username, password, args.role, args.username)
        print("已创建用户：%s（%s）" % (args.username, args.role))
    elif args.command == "reset-password":
        host_auth.set_password(args.username, password)
        print("已重置密码：%s（该用户已登录的会话已失效）" % args.username)
    elif args.command in ("disable", "enable"):
        host_auth.set_disabled(args.username, args.command == "disable")
        print("已%s：%s" % ("停用" if args.command == "disable" else "启用", args.username))


if __name__ == "__main__":
    main()
