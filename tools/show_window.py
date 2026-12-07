"""把指定进程的主窗口显示出来并尽量切到前台。"""
import ctypes
import ctypes.wintypes as wintypes
import sys
import time

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.SetWindowPos.restype = wintypes.BOOL
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.BringWindowToTop.argtypes = [wintypes.HWND]
user32.SetFocus.argtypes = [wintypes.HWND]
user32.SwitchToThisWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
SW_RESTORE = 9
SWP_SHOWWINDOW = 0x0040
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
HWND_TOP = 0
HWND_NOTOPMOST = -2
IGNORED_TITLES = {"MSCTFIME UI", "Default IME", "Microsoft Text Input Application"}


def _pick_window(pid):
    best = (0, 0)  # (area, hwnd)
    buffer = ctypes.create_unicode_buffer(512)

    def callback(hwnd, _):
        nonlocal best
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value != pid:
            return True
        user32.GetWindowTextW(hwnd, buffer, 512)
        title = (buffer.value or "").strip()
        if not title or title in IGNORED_TITLES:
            return True
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return True
        width = max(0, rect.right - rect.left)
        height = max(0, rect.bottom - rect.top)
        # 浏览器主窗口面积最大；IME/浮动提示窗口会被过滤掉。
        if width * height > best[0]:
            best = (width * height, hwnd)
        return True

    user32.EnumWindows(EnumWindowsProc(callback), 0)
    return best[1]


def hide_text_input_overlay():
    """Windows 触摸键盘的透明全屏窗口会挡住点击，显示浏览器前先收起来。"""
    buffer = ctypes.create_unicode_buffer(512)

    def callback(hwnd, _):
        user32.GetWindowTextW(hwnd, buffer, 512)
        if (buffer.value or "").strip() == "Microsoft Text Input Application":
            user32.ShowWindow(hwnd, 0)
        return True

    user32.EnumWindows(EnumWindowsProc(callback), 0)


def close_restore_windows(pid):
    """关掉 Edge 的「还原页面」小窗口；它会抢焦点，导致主窗口点不动。"""
    buffer = ctypes.create_unicode_buffer(512)

    def callback(hwnd, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value != pid:
            return True
        user32.GetWindowTextW(hwnd, buffer, 512)
        title = (buffer.value or "").strip()
        if "还原页面" in title or "Restore pages" in title:
            user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        return True

    user32.EnumWindows(EnumWindowsProc(callback), 0)


def show_windows(pid):
    hide_text_input_overlay()
    hwnd = _pick_window(pid)
    if not hwnd:
        return []
    # 模拟一次 Alt，解锁 Windows 的前台限制；随后再收一次触摸键盘透明层。
    user32.keybd_event(0x12, 0, 0, 0)
    user32.keybd_event(0x12, 0, 2, 0)
    screen_w = user32.GetSystemMetrics(0)
    screen_h = user32.GetSystemMetrics(1)
    width = min(1280, max(800, screen_w - 160))
    height = min(900, max(600, screen_h - 160))
    x = max(20, (screen_w - width) // 2)
    y = max(20, (screen_h - height) // 2)

    foreground = user32.GetForegroundWindow()
    fg_thread = user32.GetWindowThreadProcessId(foreground, None)
    current_thread = kernel32.GetCurrentThreadId()
    attached = False
    if fg_thread and fg_thread != current_thread:
        attached = bool(user32.AttachThreadInput(current_thread, fg_thread, True))
    try:
        user32.ShowWindow(hwnd, SW_RESTORE)
        user32.ShowWindow(hwnd, 1)  # SW_SHOWNORMAL，最小化状态有时只靠 RESTORE 不生效
        # 只前置到普通层，不置顶；用户点别的窗口时它可以正常退到下一层。
        user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE)
        user32.SetWindowPos(hwnd, HWND_TOP, x, y, width, height, SWP_SHOWWINDOW)
        user32.ShowWindow(hwnd, 1)
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.SetFocus(hwnd)
        user32.SwitchToThisWindow(hwnd, True)
    finally:
        if attached:
            user32.AttachThreadInput(current_thread, fg_thread, False)
    time.sleep(0.2)
    hide_text_input_overlay()
    return [hwnd]


def main():
    if len(sys.argv) < 2:
        return 2
    try:
        pid = int(sys.argv[1])
    except ValueError:
        return 2
    for _ in range(30):
        if show_windows(pid):
            return 0
        time.sleep(0.2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
