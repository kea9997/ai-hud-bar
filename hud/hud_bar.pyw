"""Ultra-slim Windows AppBar / floating overlay HUD for local & remote AI models.

Features:
- Pure Python stdlib (tkinter + Win32 ctypes). Zero third-party packages.
- Docks to Top or Bottom as a Windows AppBar (left/right vertical taskbar aware) or floats freely.
- Global hotkeys: Ctrl+Alt+B toggles bar (releases AppBar space), Ctrl+Alt+G toggles detail drawer (Esc hides).
- Monitors OpenAI-compatible LLM endpoints, GPU VRAM/temp/power, CPU/RAM/temp, subscription quotas, and downloads.
- Auto-adapts when display resolution or taskbar edge changes; preferences saved to %LOCALAPPDATA%/AiHudBar.
"""
import atexit
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.request

HUD_DIR = Path(__file__).resolve().parent
REPO_ROOT = HUD_DIR.parent
SERVER_MJS = REPO_ROOT / "server" / "server.mjs"
CONFIG_FILE = REPO_ROOT / "config.json"
CONFIG_EXAMPLE = REPO_ROOT / "config.example.json"
DATA_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "AiHudBar"
PROFILE_DIR = DATA_DIR / "browser-profile"
STATE_FILE = DATA_DIR / "hud-state.json"
PREFS_FILE = DATA_DIR / "hud-prefs.json"

sys.path.insert(0, str(HUD_DIR))
import window_helper  # noqa: E402

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass


def load_config():
    cfg_path = Path(os.environ.get("AI_HUD_CONFIG", "")) if os.environ.get("AI_HUD_CONFIG") else None
    if cfg_path and cfg_path.is_file():
        target = cfg_path
    elif CONFIG_FILE.is_file():
        target = CONFIG_FILE
    elif CONFIG_EXAMPLE.is_file():
        target = CONFIG_EXAMPLE
    else:
        return {"port": 18865, "title": "AI HUD Dashboard", "barTitle": "AI HUD Bar"}
    try:
        return json.loads(target.read_text(encoding="utf-8-sig"))
    except Exception:
        return {"port": 18865, "title": "AI HUD Dashboard", "barTitle": "AI HUD Bar"}


CONFIG = load_config()
PORT = int(os.environ.get("AI_HUD_PORT") or CONFIG.get("port") or 18865)
DASH_TITLE = str(CONFIG.get("title") or "AI HUD Dashboard")
BAR_TITLE = str(CONFIG.get("barTitle") or "AI HUD Bar")
BASE_URL = f"http://127.0.0.1:{PORT}"
os.environ.setdefault("AI_HUD_TITLE", DASH_TITLE)


def find_node_exe():
    override = os.environ.get("AI_HUD_NODE", "").strip()
    if override and Path(override).is_file():
        return override
    found = shutil.which("node")
    return found or ""


def find_app_browser():
    override = os.environ.get("AI_HUD_BROWSER", "").strip()
    if override and Path(override).is_file():
        return override
    candidates = [
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    ]
    for p in candidates:
        if p.is_file():
            return str(p)
    return ""


# Win32 constants
ABM_NEW = 0x00000000
ABM_REMOVE = 0x00000001
ABM_QUERYPOS = 0x00000002
ABM_SETPOS = 0x00000003
ABE_TOP = 1
ABE_BOTTOM = 3
GA_ROOT = 2
WM_USER = 0x0400
APPBAR_CALLBACK = WM_USER + 101

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
HOTKEY_DETAIL = 1  # Ctrl+Alt+G
HOTKEY_BAR = 2     # Ctrl+Alt+B

CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
ERROR_ALREADY_EXISTS = 183
EVENT_MODIFY_STATE = 0x0002
WAIT_OBJECT_0 = 0x00000000
SHOW_EVENT_NAME = "Local\\AiHudBarShow"
MUTEX_NAME = "Local\\AiHudBarSingleton"

user32 = ctypes.windll.user32
shell32 = ctypes.windll.shell32
kernel32 = ctypes.windll.kernel32


class APPBARDATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uCallbackMessage", wintypes.UINT),
        ("uEdge", wintypes.UINT),
        ("rc", wintypes.RECT),
        ("lParam", wintypes.LPARAM),
    ]


shell32.SHAppBarMessage.argtypes = [wintypes.DWORD, ctypes.POINTER(APPBARDATA)]
shell32.SHAppBarMessage.restype = ctypes.c_size_t
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.RegisterHotKey.restype = wintypes.BOOL
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wintypes.BOOL
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateEventW.restype = wintypes.HANDLE
kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.OpenEventW.restype = wintypes.HANDLE
kernel32.SetEvent.argtypes = [wintypes.HANDLE]
kernel32.SetEvent.restype = wintypes.BOOL
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.GetLastError.restype = wintypes.DWORD


def load_prefs():
    default = {"dock": "top", "floatX": None, "floatY": None}
    try:
        if not PREFS_FILE.is_file():
            return default
        data = json.loads(PREFS_FILE.read_text(encoding="utf-8"))
        dock = data.get("dock")
        if dock not in ("top", "bottom", "float"):
            dock = "top"
        fx = data.get("floatX")
        fy = data.get("floatY")
        return {
            "dock": dock,
            "floatX": int(fx) if isinstance(fx, (int, float)) else None,
            "floatY": int(fy) if isinstance(fy, (int, float)) else None,
        }
    except Exception:
        return default


def save_prefs(prefs):
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = PREFS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(prefs), encoding="utf-8")
        tmp.replace(PREFS_FILE)
    except Exception:
        pass


def acquire_singleton():
    mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        return None
    return mutex


def signal_existing_show():
    evt = kernel32.OpenEventW(EVENT_MODIFY_STATE, False, SHOW_EVENT_NAME)
    if evt:
        try:
            kernel32.SetEvent(evt)
            return True
        finally:
            kernel32.CloseHandle(evt)
    return False


def server_healthy():
    try:
        with urllib.request.urlopen(f"{BASE_URL}/healthz", timeout=0.8) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read(1024).decode("utf-8"))
            return bool(data.get("ok"))
    except Exception:
        return False


def ensure_server():
    if server_healthy():
        return True
    node_exe = find_node_exe()
    if not node_exe or not SERVER_MJS.is_file():
        return False
    env = os.environ.copy()
    env["AI_HUD_PORT"] = str(PORT)
    env["AI_HUD_TITLE"] = DASH_TITLE
    try:
        subprocess.Popen(
            [node_exe, str(SERVER_MJS)],
            cwd=str(SERVER_MJS.parent),
            env=env,
            creationflags=CREATE_NO_WINDOW | DETACHED_PROCESS,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    except Exception:
        return False
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if server_healthy():
            return True
        time.sleep(0.15)
    return False


def fetch_json(endpoint, timeout=3.0):
    try:
        with urllib.request.urlopen(f"{BASE_URL}{endpoint}", timeout=timeout) as resp:
            if resp.status != 200:
                return None
            return json.loads(resp.read(512 * 1024).decode("utf-8"))
    except Exception:
        return None


def fmt_gb(mb):
    val = (mb or 0) / 1024.0
    return f"{val:.1f}" if val < 10 else f"{val:.0f}"


def fmt_bytes(n):
    v = max(0, float(n or 0))
    if v >= 1073741824:
        return f"{v / 1073741824:.1f}GB"
    if v >= 1048576:
        return f"{v / 1048576:.1f}MB"
    if v >= 1024:
        return f"{v / 1024:.0f}KB"
    return f"{int(v)}B"


def pct_color(rem, normal="#3fb950"):
    if rem <= 10:
        return "#f85149"
    if rem <= 30:
        return "#d29922"
    return normal


def fmt_reset_short(reset_ms, now_ms):
    if not reset_ms or not isinstance(reset_ms, (int, float)):
        return ""
    diff = reset_ms - now_ms
    if diff <= 0:
        return ""
    mins = int(diff // 60000)
    if mins < 60:
        return f"R{max(1, mins)}m"
    hours = mins // 60
    if hours < 48:
        return f"R{hours}h"
    return f"R{hours // 24}d"


def fmt_eta_short(sec):
    if sec is None:
        return ""
    s = max(0, int(sec))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m{s % 60:02d}s"
    return f"{s // 3600}h{(s % 3600) // 60}m"


class Tooltip:
    """Lightweight hover tooltip anchored near a widget."""

    def __init__(self, widget, text, scale=1.0):
        self.widget = widget
        self.text = text
        self.scale = scale
        self.tip = None
        self.after_id = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        widget.bind("<Destroy>", self._hide, add="+")

    def set_text(self, text):
        self.text = text

    def _schedule(self, _event=None):
        self._cancel()
        self.after_id = self.widget.after(350, self._show)

    def _cancel(self):
        if self.after_id:
            try:
                self.widget.after_cancel(self.after_id)
            except Exception:
                pass
            self.after_id = None

    def _show(self):
        if self.tip or not self.widget.winfo_exists():
            return
        tw = tk.Toplevel(self.widget)
        tw.overrideredirect(True)
        tw.wm_attributes("-topmost", True)
        tw.configure(bg="#374151")
        lbl = tk.Label(
            tw,
            text=self.text,
            font=("Segoe UI", -round(10.5 * self.scale)),
            fg="#e5eaf2",
            bg="#1c2333",
            padx=round(8 * self.scale),
            pady=round(4 * self.scale),
            justify="left",
        )
        lbl.pack(padx=1, pady=1)
        tw.update_idletasks()
        sw = user32.GetSystemMetrics(0)
        sh = user32.GetSystemMetrics(1)
        x = self.widget.winfo_rootx()
        wy = self.widget.winfo_rooty()
        wh = self.widget.winfo_height()
        w = tw.winfo_reqwidth()
        h = tw.winfo_reqheight()
        y = wy + wh + round(4 * self.scale)
        if y + h + 8 > sh:
            y = max(8, wy - h - round(4 * self.scale))
        if x + w + 8 > sw:
            x = max(8, sw - w - 8)
        tw.geometry(f"+{x}+{y}")
        self.tip = tw

    def _hide(self, _event=None):
        self._cancel()
        if self.tip:
            try:
                self.tip.destroy()
            except Exception:
                pass
            self.tip = None


class HudBarApp:
    def __init__(self, root):
        self.root = root
        self.closed = False
        self.bar_visible = True
        self.appbar_registered = False
        self.appbar_hwnd = None
        self.toggle_busy = False
        self.refresh_busy = False
        self.hotkey_detail_ok = False
        self.hotkey_bar_ok = False
        self.hotkey_thread_id = None
        self.show_event = kernel32.CreateEventW(None, False, False, SHOW_EVENT_NAME)

        self.prefs = load_prefs()
        save_prefs(self.prefs)
        self.screen_size = (user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))
        wa_l, wa_t, wa_r, wa_b = window_helper.get_work_area()
        self._layout_sig = (*self.screen_size, wa_l, wa_r)

        self._drag_origin = None
        self._drag_moved = False

        self._prev_dls = None
        self._alert_text = ""
        self._alert_color = "#3fb950"
        self._alert_until = 0.0

        self.bg = "#0d1117"
        self.border = "#212a38"
        self.fg = "#e6edf3"
        self.dim = "#8b949e"
        self.pill_bg = "#1b2230"
        self.mint = "#3fb950"
        self.sky = "#58a6ff"
        self.amber = "#d29922"
        self.red = "#f85149"

        root.title(BAR_TITLE)
        root.configure(bg=self.border)
        root.overrideredirect(True)
        root.wm_attributes("-topmost", True)

        self.scale = max(1.0, root.winfo_fpixels("1i") / 96.0)
        self.bar_height = max(30, round(32 * self.scale))

        self._build_ui()
        self._build_menu()
        self._apply_layout()
        atexit.register(self.cleanup)

        root.protocol("WM_DELETE_WINDOW", self.quit_app)
        self._write_state()
        self._start_hotkey_thread()
        self._start_show_event_thread()
        self._start_poll_loop()

    def _font(self, size, bold=False, mono=False):
        fam = "Consolas" if mono else "Segoe UI"
        return (fam, -round(size * self.scale), "bold" if bold else "normal")

    def _build_ui(self):
        inner = tk.Frame(self.root, bg=self.bg)
        inner.pack(fill="both", expand=True, pady=(0, 1))
        self.inner = inner

        pad_xs = round(4 * self.scale)
        pad_sm = round(6 * self.scale)

        # 1. Left: Status dot + label + LLM endpoint summary
        left = tk.Frame(inner, bg=self.bg, cursor="hand2")
        left.pack(side="left", fill="y", padx=(round(8 * self.scale), pad_xs))

        self.dot = tk.Label(left, text="●", font=self._font(9.5, True), fg=self.dim, bg=self.bg, cursor="hand2")
        self.dot.pack(side="left", padx=(0, pad_xs))
        lbl_brand = tk.Label(left, text="AI HUD", font=self._font(10.5, True), fg=self.fg, bg=self.bg, cursor="hand2")
        lbl_brand.pack(side="left", padx=(0, pad_sm))

        self.endpoints_lbl = tk.Label(left, text="LLM …", font=self._font(9.5, True, mono=True), fg=self.dim, bg=self.bg, cursor="hand2")
        self.endpoints_lbl.pack(side="left")
        self.endpoints_tip = Tooltip(left, "OpenAI-compatible LLM endpoints & routers", self.scale)

        self._sep(inner, "left")

        # 2. Hardware telemetry
        sys_f = tk.Frame(inner, bg=self.bg, cursor="hand2")
        sys_f.pack(side="left", fill="y", padx=pad_xs)
        self.gpu_lbl = tk.Label(sys_f, text="VRAM -", font=self._font(9.5, mono=True), fg=self.fg, bg=self.bg, cursor="hand2")
        self.gpu_lbl.pack(side="left", padx=(0, pad_sm))
        self.ram_lbl = tk.Label(sys_f, text="RAM -", font=self._font(9.5, mono=True), fg=self.dim, bg=self.bg, cursor="hand2")
        self.ram_lbl.pack(side="left", padx=(0, pad_sm))
        self.cpu_lbl = tk.Label(sys_f, text="CPU -", font=self._font(9.5, mono=True), fg=self.dim, bg=self.bg, cursor="hand2")
        self.cpu_lbl.pack(side="left")

        self._sep(inner, "left")

        # 3. Optional KV / throughput telemetry
        kv_f = tk.Frame(inner, bg=self.bg, cursor="hand2")
        kv_f.pack(side="left", fill="y", padx=pad_xs)
        self.kv_lbl = tk.Label(kv_f, text="KV -", font=self._font(9.5, mono=True), fg=self.dim, bg=self.bg, cursor="hand2")
        self.kv_lbl.pack(side="left")
        Tooltip(kv_f, "Optional local LLM KV cache & decode speed", self.scale)

        self._sep(inner, "left")

        # 4. Subscription remaining quotas
        subs_f = tk.Frame(inner, bg=self.bg, cursor="hand2")
        subs_f.pack(side="left", fill="y", padx=pad_xs)
        self.subs_lbl = tk.Label(subs_f, text="Quotas -", font=self._font(9.5, mono=True), fg=self.dim, bg=self.bg, cursor="hand2")
        self.subs_lbl.pack(side="left")
        self.subs_tip = Tooltip(subs_f, "Subscription remaining quotas & daily pace", self.scale)

        self._sep(inner, "left")

        # 5. Right controls
        right = tk.Frame(inner, bg=self.bg)
        right.pack(side="right", fill="y", padx=(pad_xs, round(5 * self.scale)))

        self.close_btn = tk.Button(
            right, text="✕", command=self.quit_app, font=self._font(10), fg=self.dim, bg=self.bg,
            activebackground="#3b1d24", activeforeground=self.red, relief="flat", bd=0,
            padx=round(6 * self.scale), cursor="hand2", highlightthickness=0,
        )
        self.close_btn.pack(side="right", fill="y")
        Tooltip(self.close_btn, "Quit (releases AppBar space)", self.scale)

        self.hide_btn = tk.Button(
            right, text="Hide", command=self.hide_bar, font=self._font(9.5), fg=self.dim, bg=self.bg,
            activebackground=self.pill_bg, activeforeground=self.fg, relief="flat", bd=0,
            padx=round(6 * self.scale), cursor="hand2", highlightthickness=0,
        )
        self.hide_btn.pack(side="right", fill="y")
        Tooltip(self.hide_btn, "Toggle bar (Ctrl+Alt+B) · Right-click to dock/float", self.scale)

        self.refresh_btn = tk.Button(
            right, text="↻", command=self.refresh_subs, font=self._font(11), fg=self.dim, bg=self.bg,
            activebackground=self.pill_bg, activeforeground=self.fg, relief="flat", bd=0,
            padx=round(6 * self.scale), cursor="hand2", highlightthickness=0,
        )
        self.refresh_btn.pack(side="right", fill="y")
        Tooltip(self.refresh_btn, "Refresh subscription quotas", self.scale)

        self.detail_btn = tk.Button(
            right, text="Panel ▾", command=self.toggle_detail, font=self._font(9.5, True), fg=self.sky, bg=self.pill_bg,
            activebackground="#26334a", activeforeground=self.fg, relief="flat", bd=0,
            padx=round(8 * self.scale), pady=0, cursor="hand2", highlightthickness=0,
        )
        self.detail_btn.pack(side="right", fill="y", pady=round(4 * self.scale), padx=(pad_xs, round(3 * self.scale)))
        Tooltip(self.detail_btn, "Toggle detail drawer (Ctrl+Alt+G · Esc)", self.scale)

        self.clock_lbl = tk.Label(right, text="--:--", font=self._font(9.5, mono=True), fg="#6e7681", bg=self.bg, cursor="hand2")
        self.clock_lbl.pack(side="right", padx=(pad_xs, pad_sm))
        Tooltip(self.clock_lbl, "Local time · Right-click for dock options", self.scale)

        # 6. Center live slot: alerts > downloads > idle
        live_f = tk.Frame(inner, bg=self.bg, cursor="hand2")
        live_f.pack(side="left", fill="x", expand=True, padx=(pad_xs, pad_xs))
        self.live_lbl = tk.Label(live_f, text="Ready", font=self._font(9.5), fg=self.dim, bg=self.bg, anchor="w", cursor="hand2")
        self.live_lbl.pack(side="left", fill="x", expand=True)
        self.live_tip = Tooltip(live_f, "Active downloads & alerts", self.scale)

        body_widgets = (
            inner, left, self.dot, lbl_brand, self.endpoints_lbl,
            sys_f, self.gpu_lbl, self.ram_lbl, self.cpu_lbl,
            kv_f, self.kv_lbl, subs_f, self.subs_lbl,
            live_f, self.live_lbl, self.clock_lbl,
        )
        for w in body_widgets:
            w.bind("<ButtonPress-1>", self._on_bar_press)
            w.bind("<B1-Motion>", self._on_bar_drag)
            w.bind("<ButtonRelease-1>", self._on_bar_release)
            w.bind("<Button-3>", self._show_menu)

    def _build_menu(self):
        self.menu = tk.Menu(self.root, tearoff=0, bg="#1c2333", fg=self.fg, activebackground="#26334a", activeforeground="#ffffff")
        self.menu.add_command(label="Dock Top (AppBar)", command=lambda: self.set_dock("top"))
        self.menu.add_command(label="Dock Bottom (AppBar)", command=lambda: self.set_dock("bottom"))
        self.menu.add_command(label="Free Drag Overlay", command=lambda: self.set_dock("float"))
        self.menu.add_command(label="Reset Position", command=self.reset_position)
        self.menu.add_separator()
        self.menu.add_command(label="Detail Panel (Ctrl+Alt+G)", command=self.toggle_detail)
        self.menu.add_command(label="Hide Bar (Ctrl+Alt+B)", command=self.hide_bar)
        self.menu.add_separator()
        self.menu.add_command(label="Quit", command=self.quit_app)

    def _show_menu(self, event):
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    def _on_bar_press(self, event):
        self._drag_moved = False
        if self.prefs.get("dock") == "float":
            self._drag_origin = (event.x_root, event.y_root, self.root.winfo_x(), self.root.winfo_y())
        else:
            self._drag_origin = None

    def _on_bar_drag(self, event):
        if not self._drag_origin:
            return
        sx, sy, wx, wy = self._drag_origin
        dx = event.x_root - sx
        dy = event.y_root - sy
        if not self._drag_moved and abs(dx) < 6 and abs(dy) < 6:
            return
        self._drag_moved = True
        wa_l, wa_t, wa_r, wa_b = window_helper.get_work_area()
        w = self.root.winfo_width()
        h = self.root.winfo_height()
        nx = max(wa_l, min(wa_r - w, wx + dx))
        ny = max(wa_t, min(wa_b - h, wy + dy))
        self.root.geometry(f"+{nx}+{ny}")

    def _on_bar_release(self, _event):
        if self._drag_moved and self.prefs.get("dock") == "float":
            self.prefs["floatX"] = self.root.winfo_x()
            self.prefs["floatY"] = self.root.winfo_y()
            save_prefs(self.prefs)
            self._drag_origin = None
            self._drag_moved = False
            return
        self._drag_origin = None
        self._drag_moved = False
        self.toggle_detail()

    def set_dock(self, dock_mode):
        if dock_mode not in ("top", "bottom", "float"):
            return
        self.prefs["dock"] = dock_mode
        if dock_mode == "float" and (self.prefs.get("floatX") is None or self.prefs.get("floatY") is None):
            wa_l, wa_t, wa_r, _wa_b = window_helper.get_work_area()
            avail_w = max(640, wa_r - wa_l)
            fw = min(avail_w - 40, round(1540 * self.scale))
            self.prefs["floatX"] = wa_l + max(0, (avail_w - fw) // 2)
            self.prefs["floatY"] = wa_t + round(16 * self.scale)
        save_prefs(self.prefs)
        if self.bar_visible:
            self._apply_layout()

    def reset_position(self):
        self.prefs = {"dock": "top", "floatX": None, "floatY": None}
        save_prefs(self.prefs)
        if self.bar_visible:
            self._apply_layout()

    def _sep(self, parent, side):
        sep = tk.Frame(parent, bg=self.border, width=1)
        sep.pack(side=side, fill="y", pady=round(7 * self.scale), padx=round(6 * self.scale))

    def _get_hwnd(self):
        wid = self.root.winfo_id()
        top = user32.GetAncestor(wid, GA_ROOT)
        return top if top else wid

    def _apply_layout(self):
        self._unregister_appbar()
        sw, sh = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        wa_left, wa_top, wa_right, wa_bottom = window_helper.get_work_area()
        self.screen_size = (sw, sh)
        self._layout_sig = (sw, sh, wa_left, wa_right)
        dock = self.prefs.get("dock", "top")
        self.bar_height = max(30, round(32 * self.scale))

        if dock == "float":
            avail_w = max(640, wa_right - wa_left)
            fw = min(max(640, avail_w - 40), round(1540 * self.scale))
            fx = self.prefs.get("floatX")
            fy = self.prefs.get("floatY")
            if fx is None or fy is None:
                fx = wa_left + max(0, (avail_w - fw) // 2)
                fy = wa_top + round(16 * self.scale)
            fx = max(wa_left, min(wa_right - fw, fx))
            fy = max(wa_top, min(wa_bottom - self.bar_height, fy))
            self.prefs["floatX"], self.prefs["floatY"] = fx, fy
            save_prefs(self.prefs)
            self.root.geometry(f"{fw}x{self.bar_height}+{fx}+{fy}")
            self.root.update_idletasks()
            hwnd = self._get_hwnd()
            window_helper.user32.SetWindowPos(
                hwnd, window_helper.HWND_TOPMOST, fx, fy, fw, self.bar_height, window_helper.SWP_NOACTIVATE
            )
            self.root.lift()
            return

        edge = ABE_BOTTOM if dock == "bottom" else ABE_TOP
        init_w = max(400, wa_right - wa_left)
        init_y = wa_bottom - self.bar_height if edge == ABE_BOTTOM else wa_top
        self.root.geometry(f"{init_w}x{self.bar_height}+{wa_left}+{init_y}")
        self.root.update_idletasks()

        hwnd = self._get_hwnd()
        self.appbar_hwnd = hwnd
        abd = APPBARDATA()
        abd.cbSize = ctypes.sizeof(APPBARDATA)
        abd.hWnd = hwnd
        abd.uCallbackMessage = APPBAR_CALLBACK
        abd.uEdge = edge
        shell32.SHAppBarMessage(ABM_NEW, ctypes.byref(abd))

        abd.rc.left = wa_left
        abd.rc.right = wa_right
        if edge == ABE_BOTTOM:
            abd.rc.top = wa_bottom - self.bar_height
            abd.rc.bottom = wa_bottom
        else:
            abd.rc.top = wa_top
            abd.rc.bottom = wa_top + self.bar_height
        shell32.SHAppBarMessage(ABM_QUERYPOS, ctypes.byref(abd))
        if edge == ABE_BOTTOM:
            abd.rc.top = abd.rc.bottom - self.bar_height
        else:
            abd.rc.bottom = abd.rc.top + self.bar_height
        shell32.SHAppBarMessage(ABM_SETPOS, ctypes.byref(abd))

        x = max(abd.rc.left, wa_left)
        r = min(abd.rc.right, wa_right)
        w = max(400, r - x)
        y = abd.rc.top
        h = max(24, abd.rc.bottom - abd.rc.top)
        self.bar_height = h
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self.root.update_idletasks()
        window_helper.user32.SetWindowPos(
            hwnd, window_helper.HWND_TOPMOST, x, y, w, h, window_helper.SWP_NOACTIVATE
        )
        self.appbar_registered = True

    def _unregister_appbar(self):
        if not self.appbar_registered or not self.appbar_hwnd:
            return
        try:
            abd = APPBARDATA()
            abd.cbSize = ctypes.sizeof(APPBARDATA)
            abd.hWnd = self.appbar_hwnd
            shell32.SHAppBarMessage(ABM_REMOVE, ctypes.byref(abd))
        except Exception:
            pass
        self.appbar_registered = False

    def _write_state(self):
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            payload = {
                "pid": os.getpid(),
                "barVisible": self.bar_visible,
                "dock": self.prefs.get("dock", "top"),
                "hotkeyBarOk": self.hotkey_bar_ok,
                "hotkeyDetailOk": self.hotkey_detail_ok,
                "updatedAt": int(time.time() * 1000),
            }
            tmp = STATE_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            tmp.replace(STATE_FILE)
        except Exception:
            pass

    def hide_bar(self):
        if self.closed or not self.bar_visible:
            return
        self.bar_visible = False
        self._unregister_appbar()
        self.root.withdraw()
        try:
            hwnd = window_helper.find_board_hwnd(include_hidden=True, title_needle=DASH_TITLE)
            if hwnd and window_helper.is_visible(hwnd):
                window_helper.hide_window(hwnd)
        except Exception:
            pass
        self._write_state()

    def show_bar(self):
        if self.closed:
            return
        if not self.bar_visible:
            self.bar_visible = True
            self.root.deiconify()
            self.root.update_idletasks()
            self._apply_layout()
            self._write_state()
        self.root.wm_attributes("-topmost", True)
        self.root.lift()

    def toggle_bar(self):
        if self.bar_visible:
            self.hide_bar()
        else:
            self.show_bar()

    def _start_hotkey_thread(self):
        def loop():
            self.hotkey_thread_id = kernel32.GetCurrentThreadId()
            self.hotkey_detail_ok = bool(
                user32.RegisterHotKey(None, HOTKEY_DETAIL, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("G"))
            )
            self.hotkey_bar_ok = bool(
                user32.RegisterHotKey(None, HOTKEY_BAR, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("B"))
            )
            self._write_state()
            if not (self.hotkey_detail_ok or self.hotkey_bar_ok):
                return
            msg = wintypes.MSG()
            while not self.closed:
                res = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if res <= 0:
                    break
                if msg.message == WM_HOTKEY:
                    if msg.wParam == HOTKEY_DETAIL:
                        self.root.after(0, self.toggle_detail)
                    elif msg.wParam == HOTKEY_BAR:
                        self.root.after(0, self.toggle_bar)
            for hk_id, ok in ((HOTKEY_DETAIL, self.hotkey_detail_ok), (HOTKEY_BAR, self.hotkey_bar_ok)):
                if ok:
                    try:
                        user32.UnregisterHotKey(None, hk_id)
                    except Exception:
                        pass

        threading.Thread(target=loop, daemon=True).start()

    def _start_show_event_thread(self):
        if not self.show_event:
            return

        def waiter():
            while not self.closed:
                if kernel32.WaitForSingleObject(self.show_event, 500) == WAIT_OBJECT_0:
                    if not self.closed:
                        self.root.after(0, self.show_bar)

        threading.Thread(target=waiter, daemon=True).start()

    def _start_poll_loop(self):
        def worker():
            ensure_server()
            while not self.closed:
                data = fetch_json("/api/status", timeout=2.5)
                if data is None:
                    ensure_server()
                hwnd = window_helper.find_board_hwnd(include_hidden=True, title_needle=DASH_TITLE)
                drawer_vis = window_helper.is_visible(hwnd) if hwnd else False
                if not self.closed:
                    self.root.after(0, lambda d=data, v=drawer_vis: self._apply_status(d, v))
                time.sleep(2.5)

        threading.Thread(target=worker, daemon=True).start()

    def _detect_alerts(self, data):
        now_m = time.monotonic()
        dls = data.get("downloads") or []
        cur_dls = {d.get("key"): d.get("name") or "file" for d in dls if d.get("key")}
        if self._prev_dls is not None and now_m >= self._alert_until:
            for k, name in self._prev_dls.items():
                if k not in cur_dls:
                    self._alert_text = f"✓ Downloaded: {name[:24]}"
                    self._alert_color = self.mint
                    self._alert_until = now_m + 6.0
                    break
        self._prev_dls = cur_dls

    def _apply_status(self, data, drawer_vis):
        if self.closed:
            return

        cur_wa_l, _wa_t, cur_wa_r, _wa_b = window_helper.get_work_area()
        cur_sig = (user32.GetSystemMetrics(0), user32.GetSystemMetrics(1), cur_wa_l, cur_wa_r)
        if cur_sig != self._layout_sig and self.bar_visible:
            self._apply_layout()

        self.detail_btn.configure(
            text="Panel ▴" if drawer_vis else "Panel ▾",
            bg="#26334a" if drawer_vis else self.pill_bg,
            fg=self.mint if drawer_vis else self.sky,
        )
        self.clock_lbl.configure(text=time.strftime("%H:%M"))

        if not data:
            self.dot.configure(fg=self.red)
            self.endpoints_lbl.configure(text="Server offline", fg=self.dim)
            return

        self._detect_alerts(data)

        # Endpoints summary
        eps = data.get("endpoints") or []
        online_eps = [e for e in eps if e.get("online")]
        chips = []
        tip_lines = []
        for ep in eps:
            label = ep.get("label") or ep.get("id") or "LLM"
            if ep.get("online"):
                if ep.get("availableSlots") is not None and ep.get("totalSlots") is not None:
                    chips.append(f"{label} {ep['availableSlots']}/{ep['totalSlots']}")
                    tip_lines.append(f"• {label}: online ({ep['availableSlots']}/{ep['totalSlots']} slots)")
                else:
                    chips.append(f"{label} ON")
                    tip_lines.append(f"• {label}: online")
            else:
                chips.append(f"{label} OFF")
                tip_lines.append(f"• {label}: offline")
        for r in data.get("routers") or []:
            rlabel = r.get("label") or r.get("id") or "Router"
            if r.get("online"):
                tip_lines.append(f"• {rlabel}: online (last {r.get('last') or '-'}, {r.get('completed', 0)} req)")
            else:
                tip_lines.append(f"• {rlabel}: offline")

        self.endpoints_lbl.configure(
            text=" → ".join(chips[:2]) if chips else "No endpoints",
            fg=self.mint if online_eps else self.dim,
        )
        self.dot.configure(fg=self.mint if online_eps else self.dim)
        self.endpoints_tip.set_text("\n".join(tip_lines) if tip_lines else "Configure endpoints in config.json")

        # GPU VRAM + temp + power
        gpu = data.get("gpu") or {}
        if gpu.get("ok"):
            temp = f"·{int(round(gpu['tempC']))}°C" if gpu.get("tempC") is not None else ""
            pwr = f"·{int(round(gpu['powerW']))}W" if gpu.get("powerW") is not None else ""
            util = int(round(gpu.get("util") or 0))
            self.gpu_lbl.configure(
                text=f"VRAM {fmt_gb(gpu.get('usedMb'))}/{fmt_gb(gpu.get('totalMb'))}G ({util}%{temp}{pwr})",
                fg=self.amber if util >= 80 else self.fg,
            )
            if util >= 20:
                self.dot.configure(fg=self.amber)
        else:
            self.gpu_lbl.configure(text="VRAM -", fg=self.dim)

        # RAM + CPU
        host = data.get("host") or {}
        if host.get("ramTotalMb"):
            self.ram_lbl.configure(text=f"RAM {fmt_gb(host.get('ramUsedMb'))}/{fmt_gb(host.get('ramTotalMb'))}G")
        else:
            self.ram_lbl.configure(text="RAM -")
        cpu = host.get("cpuPct")
        cpu_temp = host.get("cpuTempC")
        if cpu is not None:
            t_txt = f"·{int(round(cpu_temp))}°C" if cpu_temp is not None else ""
            col = self.red if (cpu_temp is not None and cpu_temp >= 95) else (
                self.amber if (cpu >= 85 or (cpu_temp is not None and cpu_temp >= 85)) else self.dim
            )
            self.cpu_lbl.configure(text=f"CPU {int(round(cpu))}%{t_txt}", fg=col)
        else:
            self.cpu_lbl.configure(text=f"CPU {int(round(cpu_temp))}°C" if cpu_temp is not None else "CPU -", fg=self.dim)

        # Optional KV cache / throughput telemetry
        qt = data.get("llmTelemetry")
        if qt:
            kv_pct = int(round(qt.get("ctxUsedPct") or 0))
            cum = qt.get("cumulative") or {}
            if (cum.get("count") or 0) > 0:
                dec = int(round(cum.get("decodeTokS") or 0))
                hit = int(round(cum.get("cacheHitPct") or 0))
                self.kv_lbl.configure(text=f"KV {kv_pct}%·{dec}t/s·c{hit}%", fg=self.fg)
            else:
                self.kv_lbl.configure(text=f"KV {kv_pct}%", fg=self.dim)
        else:
            self.kv_lbl.configure(text="KV -", fg=self.dim)

        # Subscriptions
        now_ms = data.get("now") or int(time.time() * 1000)
        subs = (data.get("subscriptions") or {}).get("items") or []
        sub_chips = []
        sub_tips = []
        min_rem = 100
        for item in subs[:3]:
            if not item.get("ok") or not item.get("buckets"):
                continue
            name = str(item.get("label") or "")[:6]
            b_parts = []
            soonest = None
            for b in item["buckets"][:2]:
                rem = int(round(b.get("remainingPct", 100 - (b.get("usedPct") or 0))))
                min_rem = min(min_rem, rem)
                b_parts.append(str(rem))
                if rem < 95 and b.get("resetAtMs") and b["resetAtMs"] > now_ms:
                    if soonest is None or b["resetAtMs"] < soonest:
                        soonest = b["resetAtMs"]
            rtxt = f"({fmt_reset_short(soonest, now_ms)})" if soonest else ""
            sub_chips.append(f"{name} {'·'.join(b_parts)}%{rtxt}")
            tr = item.get("trend") or {}
            if tr.get("dailyBudgetPct") is not None:
                sub_tips.append(f"• {item.get('label')}: {tr['dailyBudgetPct']}%/day · today -{tr.get('usedTodayPct', 0)}% ({tr.get('pace', 'measuring')})")
            else:
                sub_tips.append(f"• {item.get('label')}: {'/'.join(b_parts)}% left")

        if sub_chips:
            self.subs_lbl.configure(text=" · ".join(sub_chips), fg=pct_color(min_rem, normal=self.mint))
            self.subs_tip.set_text("\n".join(sub_tips))
        else:
            self.subs_lbl.configure(text="Quotas -", fg=self.dim)
            self.subs_tip.set_text("No active subscription quota sources configured.")

        # Center live slot
        dls = data.get("downloads") or []
        if time.monotonic() < self._alert_until and self._alert_text:
            self.live_lbl.configure(text=self._alert_text, fg=self._alert_color)
            self.live_tip.set_text(self._alert_text)
        elif dls:
            d = dls[0]
            name = str(d.get("name") or "Download")
            if len(name) > 22:
                name = name[:21] + "…"
            spd = f"{fmt_bytes(d.get('speedBps'))}/s" if (d.get("speedBps") or 0) > 0 else "measuring"
            pct = f" {int(round(d['pct']))}%" if d.get("pct") is not None else f" {fmt_bytes(d.get('receivedBytes'))}"
            eta = f" · {fmt_eta_short(d['etaSec'])}" if d.get("etaSec") is not None else ""
            more = f" +{len(dls) - 1}" if len(dls) > 1 else ""
            self.live_lbl.configure(text=f"↓ {name}{pct} · {spd}{eta}{more}", fg=self.sky)
            self.live_tip.set_text(
                "\n".join(f"• [{x.get('source')}] {x.get('name')} ({fmt_bytes(x.get('receivedBytes'))})" for x in dls)
            )
        else:
            self.live_lbl.configure(text="Ready", fg=self.dim)
            self.live_tip.set_text(f"Server: {BASE_URL} · Click bar to open panel")

    def refresh_subs(self):
        if self.refresh_busy:
            return
        self.refresh_busy = True
        self.refresh_btn.configure(fg=self.sky)

        def job():
            fetch_json("/api/subscriptions", timeout=20.0)
            data = fetch_json("/api/status", timeout=3.0)
            if not self.closed:
                hwnd = window_helper.find_board_hwnd(include_hidden=True, title_needle=DASH_TITLE)
                vis = window_helper.is_visible(hwnd) if hwnd else False
                self.root.after(0, lambda: self._finish_refresh(data, vis))

        threading.Thread(target=job, daemon=True).start()

    def _finish_refresh(self, data, vis):
        self.refresh_busy = False
        if not self.closed:
            self.refresh_btn.configure(fg=self.dim)
            if data:
                self._apply_status(data, vis)

    def toggle_detail(self):
        if self.toggle_busy or self.closed:
            return
        self.toggle_busy = True

        def job():
            try:
                hwnd = window_helper.find_board_hwnd(include_hidden=True, title_needle=DASH_TITLE)
                if hwnd and window_helper.is_visible(hwnd):
                    window_helper.hide_window(hwnd)
                    vis = False
                elif hwnd:
                    top_off = self.bar_height if (self.bar_visible and self.prefs.get("dock") == "top") else 0
                    vis, _tm = window_helper.show_window(hwnd, top_offset=top_off)
                else:
                    vis = self._launch_drawer()
                if not self.closed:
                    self.root.after(0, lambda v=vis: self.detail_btn.configure(
                        text="Panel ▴" if v else "Panel ▾",
                        bg="#26334a" if v else self.pill_bg,
                        fg=self.mint if v else self.sky,
                    ))
            finally:
                self.toggle_busy = False

        threading.Thread(target=job, daemon=True).start()

    def _launch_drawer(self):
        browser_exe = find_app_browser()
        if not ensure_server() or not browser_exe:
            return False
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        left, top, right, bottom = window_helper.get_work_area()
        top_off = self.bar_height if (self.bar_visible and self.prefs.get("dock") == "top") else 0
        w = min(round(window_helper.DRAWER_WIDTH * self.scale), max(360, right - left - round(16 * self.scale)))
        y = max(top, top_off) + round(2 * self.scale)
        h = max(480, bottom - y - round(4 * self.scale))
        x = right - w - round(6 * self.scale)
        subprocess.Popen(
            [
                browser_exe,
                f"--app={BASE_URL}/",
                f"--user-data-dir={PROFILE_DIR}",
                f"--window-size={w},{h}",
                f"--window-position={x},{y}",
            ],
            creationflags=DETACHED_PROCESS,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            hwnd = window_helper.find_board_hwnd(include_hidden=True, title_needle=DASH_TITLE)
            if hwnd:
                window_helper.dock_drawer(hwnd, top_offset=top_off)
                window_helper.set_topmost(hwnd, True)
                return True
            time.sleep(0.15)
        return False

    def cleanup(self):
        if self.closed:
            return
        self.closed = True
        self._unregister_appbar()
        if self.hotkey_thread_id:
            try:
                user32.PostThreadMessageW(self.hotkey_thread_id, 0x0012, 0, 0)
            except Exception:
                pass
        if self.show_event:
            try:
                kernel32.CloseHandle(self.show_event)
            except Exception:
                pass
            self.show_event = None
        try:
            window_helper.run_action("close", title_needle=DASH_TITLE)
        except Exception:
            pass

    def quit_app(self):
        self.cleanup()
        try:
            self.root.destroy()
        except Exception:
            pass


def main():
    mutex = acquire_singleton()
    if not mutex:
        if not signal_existing_show():
            window_helper.run_action("show", title_needle=DASH_TITLE)
        return 0
    root = tk.Tk()
    HudBarApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
