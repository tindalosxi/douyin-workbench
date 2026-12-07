"""把指定进程的顶层窗口隐藏（不是最小化）。

抖音对 headless 更容易弹验证，所以同步用有头浏览器；启动后立刻隐藏窗口，
既保留有头环境，又不会出现在任务栏/Alt-Tab 里。
"""
import ctypes
import ctypes.wintypes as wintypes
import sys
import time

user32 = ctypes.windll.user32
EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)


def hide_windows(pid):
    found = []

    def callback(hwnd, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            user32.ShowWindow(hwnd, 0)          # SW_HIDE
            found.append(hwnd)
        return True

    user32.EnumWindows(EnumWindowsProc(callback), 0)
    return found


def main():
    if len(sys.argv) < 2:
        return 2
    try:
        pid = int(sys.argv[1])
    except ValueError:
        return 2
    # 浏览器窗口可能在 DevTools 就绪后一两秒才真正显示，短时间内反复隐藏。
    for _ in range(40):
        hide_windows(pid)
        time.sleep(0.15)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
