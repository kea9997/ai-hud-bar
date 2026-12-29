"""Win32 helper to inspect, dock, hide, show, focus, close, and toggle Always-on-Top for the dashboard window."""
import ctypes
from ctypes import wintypes
import json
import os
import sys

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass

TITLE_NEEDLE = os.environ.get("AI_HUD_TITLE", "AI HUD Dashboard")
CLASS_PREFIX = "Chrome_WidgetWin_"
DEFAULT_WIDTH = 410
DRAWER_WIDTH = 460

GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
HWND_TOPMOST = wintypes.HWND(-1)
HWND_NOTOPMOST = wintypes.HWND(-2)
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SW_HIDE = 0
SW_SHOW = 5
SW_RESTORE = 9
WM_CLOSE = 0x0010
SPI_GETWORKAREA = 0x0030

user32 = ctypes.windll.user32

EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [EnumWindowsProc, wintypes.LPARAM]
user32.EnumWindows.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = ctypes.c_long
user32.SetWindowPos.argtypes = [
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
user32.SetWindowPos.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
user32.SystemParametersInfoW.restype = wintypes.BOOL


def get_work_area():
    rect = wintypes.RECT()
    if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
        return rect.left, rect.top, rect.right, rect.bottom
    return 0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def _window_scale(hwnd):
    try:
        dpi = user32.GetDpiForWindow(hwnd)
        if dpi and dpi > 0:
            return dpi / 96.0
    except Exception:
        pass
    return 1.0


def find_board_hwnd(include_hidden=False, title_needle=None):
    needle = title_needle or TITLE_NEEDLE
    found = []

    def callback(hwnd, _lparam):
        if not include_hidden and not user32.IsWindowVisible(hwnd):
            return True
        cls_buf = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(hwnd, cls_buf, 128)
        if not cls_buf.value.startswith(CLASS_PREFIX):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        title_buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title_buf, length + 1)
        if needle in title_buf.value:
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(EnumWindowsProc(callback), 0)
    return found[0] if found else None


def is_visible(hwnd):
    return bool(hwnd and user32.IsWindowVisible(hwnd))


def is_topmost(hwnd):
    if not hwnd:
        return False
    style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    return bool(style & WS_EX_TOPMOST)


def set_topmost(hwnd, enabled):
    after = HWND_TOPMOST if enabled else HWND_NOTOPMOST
    user32.SetWindowPos(hwnd, after, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
    return is_topmost(hwnd)


def dock_window(hwnd, width=DEFAULT_WIDTH):
    left, top, right, bottom = get_work_area()
    w = min(width, max(320, right - left))
    h = max(480, bottom - top)
    x = right - w
    y = top
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    user32.SetWindowPos(hwnd, None, x, y, w, h, SWP_NOZORDER | SWP_NOACTIVATE)
    return x, y, w, h


def dock_drawer(hwnd, width=DRAWER_WIDTH, top_offset=None):
    left, top, right, bottom = get_work_area()
    scale = _window_scale(hwnd)
    w = min(round(width * scale), max(360, right - left - round(16 * scale)))
    y = (top_offset if top_offset is not None else top) + round(2 * scale)
    h = max(480, bottom - y - round(4 * scale))
    x = right - w - round(6 * scale)
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    user32.SetWindowPos(hwnd, None, x, y, w, h, SWP_NOZORDER | SWP_NOACTIVATE)
    return x, y, w, h


def focus_window(hwnd):
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    user32.SetForegroundWindow(hwnd)


def hide_window(hwnd):
    user32.ShowWindow(hwnd, SW_HIDE)
    return is_visible(hwnd)


def show_window(hwnd, width=DRAWER_WIDTH, top_offset=None):
    dock_drawer(hwnd, width=width, top_offset=top_offset)
    user32.ShowWindow(hwnd, SW_SHOW)
    set_topmost(hwnd, True)
    focus_window(hwnd)
    return is_visible(hwnd), is_topmost(hwnd)


def close_window(hwnd):
    return bool(user32.PostMessageW(hwnd, WM_CLOSE, 0, 0))


def run_action(action, title_needle=None):
    include_hidden = action in ("status", "hide", "show", "close")
    hwnd = find_board_hwnd(include_hidden=include_hidden, title_needle=title_needle)
    if action == "close":
        closed = close_window(hwnd) if hwnd else False
        return {"ok": True, "closed": closed}
    if not hwnd:
        return {"ok": True, "found": False, "visible": False, "topmost": False}
    if action == "status":
        return {"ok": True, "found": True, "visible": is_visible(hwnd), "topmost": is_topmost(hwnd)}
    if action == "hide":
        vis = hide_window(hwnd)
        return {"ok": True, "found": True, "visible": vis, "topmost": is_topmost(hwnd)}
    if action == "show":
        vis, tm = show_window(hwnd)
        return {"ok": True, "found": True, "visible": vis, "topmost": tm}
    if action == "on":
        return {"ok": True, "found": True, "visible": is_visible(hwnd), "topmost": set_topmost(hwnd, True)}
    if action == "off":
        return {"ok": True, "found": True, "visible": is_visible(hwnd), "topmost": set_topmost(hwnd, False)}
    if action == "toggle":
        new_state = set_topmost(hwnd, not is_topmost(hwnd))
        return {"ok": True, "found": True, "visible": is_visible(hwnd), "topmost": new_state}
    if action == "focus":
        focus_window(hwnd)
        return {"ok": True, "found": True, "visible": is_visible(hwnd), "topmost": is_topmost(hwnd)}
    if action == "dock":
        x, y, w, h = dock_window(hwnd)
        return {"ok": True, "found": True, "visible": is_visible(hwnd), "topmost": is_topmost(hwnd), "rect": [x, y, w, h]}
    return {
        "ok": False,
        "found": True,
        "visible": is_visible(hwnd),
        "topmost": is_topmost(hwnd),
        "error": f"unknown action: {action}",
    }


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    result = run_action(cmd)
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(0 if result.get("ok") else 1)
