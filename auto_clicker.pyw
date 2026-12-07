# -*- coding: utf-8 -*-
"""Auto Clicker - a small Windows auto-clicker with cursor color sampling.

No third-party packages are required. Run with Python 3.14 (tkinter included):
    pyw -3.14 auto_clicker.pyw
"""

from __future__ import annotations

import csv
import ctypes
import json
import os
import queue
import threading
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog


APP_NAME = "Auto Clicker"
BASE_DIR = Path(__file__).resolve().parent
SAMPLES_FILE = BASE_DIR / "samples.csv"
CONFIG_FILE = BASE_DIR / "config.json"
SCRIPT_FILE = BASE_DIR / "script.json"
FONT = "Microsoft YaHei UI"

# ---------------------------------------------------------------------------
# Windows / DPI / mouse helpers
# ---------------------------------------------------------------------------

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", POINT),
    ]


user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.ReleaseDC.restype = ctypes.c_int
gdi32.GetPixel.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.GetPixel.restype = wintypes.DWORD
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.SetCursorPos.restype = wintypes.BOOL
user32.mouse_event.argtypes = [
    wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
    ctypes.c_size_t,
]
user32.mouse_event.restype = None
user32.RegisterHotKey.argtypes = [
    wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT
]
user32.RegisterHotKey.restype = wintypes.BOOL
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wintypes.BOOL
user32.GetMessageW.argtypes = [
    ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT
]
user32.GetMessageW.restype = ctypes.c_int
user32.PostThreadMessageW.argtypes = [
    wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
]
user32.PostThreadMessageW.restype = wintypes.BOOL
kernel32.GetCurrentThreadId.restype = wintypes.DWORD


def enable_dpi_awareness() -> None:
    """Make cursor coordinates match physical screen pixels."""
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        shcore = ctypes.windll.shcore
        if shcore.SetProcessDpiAwareness(2) == 0:
            return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


def get_cursor_pos() -> tuple[int, int] | None:
    pt = POINT()
    if user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return None


def get_pixel_color(x: int, y: int) -> tuple[int, int, int] | None:
    hdc = user32.GetDC(None)
    if not hdc:
        return None
    try:
        value = int(gdi32.GetPixel(hdc, int(x), int(y)))
    finally:
        user32.ReleaseDC(None, hdc)
    if value == 0xFFFFFFFF:
        return None
    # COLORREF = 0x00BBGGRR
    return value & 0xFF, (value >> 8) & 0xFF, (value >> 16) & 0xFF


def rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return "#{:02X}{:02X}{:02X}".format(*rgb)


# MOUSEEVENTF_* flags
MOUSE_FLAGS = {
    ("left", "single"): (0x0002, 0x0004),
    ("right", "single"): (0x0008, 0x0010),
    ("middle", "single"): (0x0020, 0x0040),
}


def send_click(button: str, click_type: str) -> None:
    down, up = MOUSE_FLAGS[(button, "single")]
    repetitions = 2 if click_type == "double" else 1
    for index in range(repetitions):
        user32.mouse_event(down, 0, 0, 0, 0)
        user32.mouse_event(up, 0, 0, 0, 0)
        if index == 0 and repetitions == 2:
            time.sleep(0.055)


class ScriptStopped(Exception):
    """Raised internally when a script run is stopped by the user."""


# ---------------------------------------------------------------------------
# Script action primitives
# ---------------------------------------------------------------------------

user32.keybd_event.argtypes = [
    wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t,
]
user32.keybd_event.restype = None


SPECIAL_KEY_VKS = {
    "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, "tab": 0x09, "backspace": 0x08,
    "delete": 0x2E, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
}


def key_name_to_vk(name: str) -> int:
    value = name.strip().lower()
    if not value:
        raise ValueError("按键不能为空")
    if value.startswith("f") and value[1:].isdigit():
        return 0x70 + int(value[1:])
    if value in SPECIAL_KEY_VKS:
        return SPECIAL_KEY_VKS[value]
    if len(value) == 1:
        if "a" <= value <= "z":
            return ord(value.upper())
        if "0" <= value <= "9":
            return ord(value)
    raise ValueError(f"不支持的按键：{name}")


def send_key(key_name: str) -> None:
    virtual_key = key_name_to_vk(key_name)
    user32.keybd_event(virtual_key, 0, 0, 0)
    time.sleep(0.012)
    user32.keybd_event(virtual_key, 0, 0x0002, 0)


def smooth_move(x1: int, y1: int, x2: int, y2: int,
                duration_ms: int, stop_event: threading.Event) -> None:
    duration = max(0, duration_ms) / 1000.0
    steps = max(1, int(duration / 0.008))
    for index in range(steps + 1):
        if stop_event.is_set():
            raise ScriptStopped()
        ratio = index / steps
        x = int(x1 + (x2 - x1) * ratio)
        y = int(y1 + (y2 - y1) * ratio)
        user32.SetCursorPos(x, y)
        if index < steps and stop_event.wait(duration / steps):
            raise ScriptStopped()


def smooth_drag(x1: int, y1: int, x2: int, y2: int,
                duration_ms: int, button: str,
                stop_event: threading.Event) -> None:
    down, up = MOUSE_FLAGS[(button, "single")]
    if stop_event.is_set():
        raise ScriptStopped()
    user32.SetCursorPos(x1, y1)
    user32.mouse_event(down, 0, 0, 0, 0)
    try:
        smooth_move(x1, y1, x2, y2, duration_ms, stop_event)
    finally:
        if not stop_event.is_set():
            user32.mouse_event(up, 0, 0, 0, 0)


def execute_script_step(step: dict, stop_event: threading.Event) -> None:
    kind = step["type"]
    if kind == "key":
        send_key(step["key"])
    elif kind == "move":
        smooth_move(
            int(step["x1"]), int(step["y1"]), int(step["x2"]),
            int(step["y2"]), int(step.get("duration_ms", 500)), stop_event,
        )
    elif kind == "drag":
        smooth_drag(
            int(step["x1"]), int(step["y1"]), int(step["x2"]),
            int(step["y2"]), int(step.get("duration_ms", 500)),
            step.get("button", "left"), stop_event,
        )
    elif kind == "click":
        user32.SetCursorPos(int(step["x"]), int(step["y"]))
        send_click(step.get("button", "left"), step.get("click_type", "single"))
    else:
        raise ValueError(f"未知脚本动作：{kind}")


class ScriptEngine:
    """Runs a simple list of keyboard / mouse script steps."""

    def __init__(self, emit):
        self.emit = emit
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._last_completed = 0

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, steps: list[dict]) -> bool:
        if self.running or not steps:
            return False
        self._stop = threading.Event()
        self._last_completed = 0
        self._thread = threading.Thread(
            target=self._run, args=(steps,), name="script-engine",
            daemon=True,
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()

    def _run(self, steps: list[dict]) -> None:
        try:
            self._run_impl(steps)
        except Exception as exc:
            self.emit(("script", "finished", {
                "step": self._last_completed,
                "reason": f"错误：{exc}",
            }))

    def _run_impl(self, steps: list[dict]) -> None:
        self.emit(("script", "started", len(steps)))
        reason = "已完成"
        try:
            for index, step in enumerate(steps):
                if self._stop.is_set():
                    reason = "已停止"
                    break
                self._last_completed = index
                self.emit(("script", "progress", index + 1))
                try:
                    execute_script_step(step, self._stop)
                except ScriptStopped:
                    reason = "已停止"
                    break
                except Exception as exc:
                    reason = f"错误：{exc}"
                    break
                self._last_completed = index + 1

                delay_ms = int(step.get("delay_ms", 100))
                if delay_ms > 0 and self._stop.wait(delay_ms / 1000.0):
                    reason = "已停止"
                    break
        except Exception as exc:
            reason = f"错误：{exc}"
        finally:
            self.emit(("script", "finished", {
                "step": self._last_completed,
                "reason": reason,
            }))


# ---------------------------------------------------------------------------
# Global hotkeys:
#   start             F6 -> F10 -> Ctrl+Alt+A
#   stop              F7 -> F11 -> Ctrl+Alt+S
#   record            F8 -> Ctrl+Alt+R
#   record after 3s   F9 -> Ctrl+Alt+T
# ---------------------------------------------------------------------------

HOTKEY_START = 10
HOTKEY_STOP = 11
HOTKEY_RECORD = 12
HOTKEY_RECORD_DELAY = 13

VK_F6 = 0x75
VK_F7 = 0x76
VK_F8 = 0x77
VK_F9 = 0x78
VK_F10 = 0x79
VK_F11 = 0x7A
VK_A = 0x41
VK_S = 0x53
VK_R = 0x52
VK_T = 0x54
VK_F12 = 0x7B
VK_E = 0x45

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000

HOTKEY_ALTERNATIVES = (
    (
        "start",
        (
            (HOTKEY_START, "F6", VK_F6, MOD_NOREPEAT),
            (HOTKEY_START + 1, "F10", VK_F10, MOD_NOREPEAT),
            (HOTKEY_START + 2, "Ctrl+Alt+A", VK_A,
             MOD_CONTROL | MOD_ALT | MOD_NOREPEAT),
        ),
    ),
    (
        "stop",
        (
            (HOTKEY_STOP, "F7", VK_F7, MOD_NOREPEAT),
            (HOTKEY_STOP + 1, "F11", VK_F11, MOD_NOREPEAT),
            (HOTKEY_STOP + 2, "Ctrl+Alt+S", VK_S,
             MOD_CONTROL | MOD_ALT | MOD_NOREPEAT),
        ),
    ),
    (
        "record",
        (
            (HOTKEY_RECORD, "F8", VK_F8, MOD_NOREPEAT),
            (HOTKEY_RECORD + 1, "Ctrl+Alt+R", VK_R,
             MOD_CONTROL | MOD_ALT | MOD_NOREPEAT),
        ),
    ),
    (
        "record_delay",
        (
            (HOTKEY_RECORD_DELAY, "F9", VK_F9, MOD_NOREPEAT),
            (HOTKEY_RECORD_DELAY + 1, "Ctrl+Alt+T", VK_T,
             MOD_CONTROL | MOD_ALT | MOD_NOREPEAT),
        ),
    ),
    (
        "run_script",
        (
            (HOTKEY_RECORD_DELAY + 2, "F12", VK_F12, MOD_NOREPEAT),
            (HOTKEY_RECORD_DELAY + 3, "Ctrl+Alt+E", VK_E,
             MOD_CONTROL | MOD_ALT | MOD_NOREPEAT),
        ),
    ),
)

HOTKEY_ACTIONS = {
    hotkey_id: action
    for action, alternatives in HOTKEY_ALTERNATIVES
    for hotkey_id, *_rest in alternatives
}

ACTION_LABELS = {
    "start": "启动",
    "stop": "停止",
    "record": "记录",
    "record_delay": "3秒后记录",
    "run_script": "执行脚本",
}


class GlobalHotkeys(threading.Thread):
    """Register hotkeys and forward presses through a callback."""

    def __init__(self, on_event):
        super().__init__(name="global-hotkeys", daemon=True)
        self.on_event = on_event
        self.thread_id: int | None = None
        self.ready = threading.Event()
        self.registered = False
        self.registered_ids: set[int] = set()
        self.active_keys: dict[str, str] = {}
        self._stopping = False

    def run(self) -> None:
        self.thread_id = int(kernel32.GetCurrentThreadId())
        self.registered_ids = set()
        self.active_keys = {}
        unavailable: list[str] = []

        for action, alternatives in HOTKEY_ALTERNATIVES:
            chosen = False
            for hotkey_id, label, virtual_key, modifiers in alternatives:
                if user32.RegisterHotKey(
                    None, hotkey_id, modifiers, virtual_key
                ):
                    self.registered_ids.add(hotkey_id)
                    self.active_keys[action] = label
                    chosen = True
                    break
                unavailable.append(label)
            if not chosen:
                unavailable.append(ACTION_LABELS[action] + "（无可用按键）")

        self.registered = len(self.active_keys) == len(HOTKEY_ALTERNATIVES)
        self.ready.set()

        if not self.registered_ids:
            self.on_event(("hotkey_status", "全局热键被占用，请用界面按钮"))
            return

        if self.registered:
            detail = "、".join(
                f"{ACTION_LABELS[action]} {label}"
                for action, label in self.active_keys.items()
            )
            self.on_event((
                "hotkey_status", f"全局热键已就绪：{detail}"
            ))
        else:
            detail = "、".join(
                f"{ACTION_LABELS[action]} {label}"
                for action, label in self.active_keys.items()
            )
            self.on_event((
                "hotkey_status",
                f"部分热键可用：{detail}；占用：{'/'.join(unavailable)}",
            ))

        msg = MSG()
        try:
            while not self._stopping:
                result = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if result <= 0:
                    break
                if msg.message == WM_HOTKEY:
                    hotkey_id = int(msg.wParam)
                    if hotkey_id in HOTKEY_ACTIONS:
                        action = HOTKEY_ACTIONS[hotkey_id]
                        self.on_event(("hotkey", action))
        finally:
            for hotkey_id in self.registered_ids:
                user32.UnregisterHotKey(None, hotkey_id)
            self.registered_ids.clear()
            self.active_keys.clear()
            self.registered = False

    def stop(self) -> None:
        self._stopping = True
        # Wait briefly so the thread has created its message queue.
        self.ready.wait(timeout=1.0)
        if self.thread_id:
            user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)
        if self.is_alive():
            self.join(timeout=1.5)


# ---------------------------------------------------------------------------
# Clicking engine
# ---------------------------------------------------------------------------

class ClickEngine:
    def __init__(self, emit):
        self.emit = emit
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._last_clicked = 0

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, settings: dict) -> bool:
        if self.running:
            return False
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, args=(settings,), name="click-engine", daemon=True
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()

    def _run(self, settings: dict) -> None:
        self._last_clicked = 0
        try:
            self._run_impl(settings)
        except Exception as exc:
            self.emit(("engine", "finished", {
                "clicked": self._last_clicked,
                "reason": f"错误：{exc}",
            }))

    def _run_impl(self, settings: dict) -> None:
        interval = settings["interval_ms"] / 1000.0
        button = settings["button"]
        click_type = settings["click_type"]
        repeat = settings["repeat"]
        countdown = settings["countdown"]
        fixed = settings["fixed"]
        fx, fy = settings["fixed_x"], settings["fixed_y"]

        clicked = 0
        stop_reason = "已完成"
        self.emit(("engine", "started", {
            "countdown": countdown, "repeat": repeat
        }))

        if countdown > 0:
            deadline = time.perf_counter() + countdown
            while True:
                remaining = deadline - time.perf_counter()
                if remaining <= 0:
                    break
                self.emit(("countdown", max(1, int(remaining + 0.999))))
                if self._stop.wait(min(0.2, remaining)):
                    stop_reason = "已停止"
                    break
            if self._stop.is_set():
                self.emit(("engine", "finished", {
                    "clicked": clicked, "reason": stop_reason
                }))
                return

        last_progress = 0.0
        while not self._stop.is_set():
            if repeat and clicked >= repeat:
                stop_reason = "已完成"
                break
            if fixed:
                user32.SetCursorPos(fx, fy)
            send_click(button, click_type)
            clicked += 1
            self._last_clicked = clicked

            now = time.perf_counter()
            if now - last_progress >= 0.1:
                last_progress = now
                self.emit(("progress", clicked))

            if repeat and clicked >= repeat:
                stop_reason = "已完成"
                break
            if self._stop.wait(interval):
                stop_reason = "已停止"
                break
        else:
            stop_reason = "已停止"

        self.emit(("engine", "finished", {
            "clicked": clicked,
            "reason": stop_reason,
        }))


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

BUTTON_LABELS = {"左键": "left", "右键": "right", "中键": "middle"}
BUTTON_REVERSE = {v: k for k, v in BUTTON_LABELS.items()}
TYPE_LABELS = {"单击": "single", "双击": "double"}
TYPE_REVERSE = {v: k for k, v in TYPE_LABELS.items()}

SAMPLE_HEADERS = ["时间", "X", "Y", "颜色HEX", "R", "G", "B"]
DEFAULT_CONFIG = {
    "interval_ms": 100,
    "button": "left",
    "click_type": "single",
    "repeat": 0,
    "countdown": 2,
    "fixed": False,
    "fixed_x": 0,
    "fixed_y": 0,
}


class AutoClickerApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(APP_NAME)
        self.root.minsize(960, 740)
        self.root.geometry("1120x840")
        self.root.configure(bg="#f3f5f7")

        self.events: queue.Queue = queue.Queue()
        self.engine = ClickEngine(self.events.put)
        self.script_engine = ScriptEngine(self.events.put)
        self.hotkeys = GlobalHotkeys(self.events.put)
        self._closing = False
        self._records: list[dict] = []
        self._script_steps: list[dict] = []
        self._running = False
        self._script_running = False
        self._last_live_color: str | None = None
        self._param_widgets: list[tk.Widget] = []

        self._make_style()
        self._make_vars()
        self._build_ui()
        self._load_config()
        self._load_samples()
        self._load_script()
        self._start_live_preview()
        self._start_hotkeys()
        self.root.after(60, self._drain_events)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---- styling ---------------------------------------------------------
    def _make_style(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", font=(FONT, 10), background="#f3f5f7")
        style.configure("TFrame", background="#f3f5f7")
        style.configure("Card.TFrame", background="#ffffff")
        style.configure(
            "TLabelframe", background="#ffffff", bordercolor="#dfe5eb",
            relief="solid", borderwidth=1,
        )
        style.configure(
            "TLabelframe.Label", background="#ffffff", foreground="#334155",
            font=(FONT, 10, "bold"),
        )
        style.configure("TLabel", background="#ffffff", foreground="#334155")
        style.configure(
            "Muted.TLabel", background="#ffffff", foreground="#7b8794",
            font=(FONT, 9),
        )
        style.configure(
            "Live.TLabel", background="#ffffff", foreground="#0f172a",
            font=("Consolas", 18, "bold"),
        )
        style.configure(
            "Hex.TLabel", background="#ffffff", foreground="#0f172a",
            font=("Consolas", 13, "bold"),
        )
        style.configure(
            "TButton", padding=(10, 6), font=(FONT, 10),
        )
        style.configure("Accent.TButton", font=(FONT, 11, "bold"))
        style.configure(
            "Treeview", rowheight=27, font=(FONT, 9),
            background="#ffffff", fieldbackground="#ffffff",
        )
        style.configure(
            "Treeview.Heading", font=(FONT, 9, "bold"),
            background="#edf1f5", foreground="#334155",
        )
        style.map("Treeview", background=[("selected", "#dbeafe")])
        style.configure("TEntry", padding=4)
        style.configure("TCombobox", padding=4)
        style.configure("TSpinbox", padding=4)

    def _make_vars(self) -> None:
        self.interval_var = tk.StringVar(value="100")
        self.button_var = tk.StringVar(value="左键")
        self.type_var = tk.StringVar(value="单击")
        self.repeat_var = tk.StringVar(value="0")
        self.countdown_var = tk.StringVar(value="2")
        self.fixed_var = tk.BooleanVar(value=False)
        self.fixed_x_var = tk.StringVar(value="0")
        self.fixed_y_var = tk.StringVar(value="0")

        self.live_xy_var = tk.StringVar(value="X --    Y --")
        self.live_hex_var = tk.StringVar(value="--")
        self.live_rgb_var = tk.StringVar(value="RGB --, --, --")
        self.status_var = tk.StringVar(value="就绪")
        self.hotkey_var = tk.StringVar(value="正在注册热键…")
        self.hotkey_hint_var = tk.StringVar(
            value="热键：F6 启动 | F7 停止 | F8 记录 | F9 3秒后记录 | F12 脚本"
        )
        self.progress_var = tk.StringVar(value="等待启动")
        self.sample_count_var = tk.StringVar(value="已记录 0 个点")
        self.script_count_var = tk.StringVar(value="脚本步骤 0")

    # ---- layout ----------------------------------------------------------
    def _build_ui(self) -> None:
        # Header
        header = tk.Frame(self.root, bg="#10233b", height=76)
        header.pack(side="top", fill="x")
        header.pack_propagate(False)
        tk.Label(
            header, text="AUTO CLICKER", bg="#10233b", fg="#f8fafc",
            font=("Segoe UI", 20, "bold"), anchor="w",
        ).pack(side="left", padx=(22, 0))
        tk.Label(
            header, text="自动连点 + 鼠标取色", bg="#10233b", fg="#93c5fd",
            font=(FONT, 10), anchor="w",
        ).pack(side="left", padx=(14, 0), pady=(12, 0))
        tk.Label(
            header, textvariable=self.hotkey_var, bg="#10233b",
            fg="#cbd5e1", font=(FONT, 9), anchor="e",
        ).pack(side="right", padx=22)

        # Status bar at the bottom, so it can never be squeezed out.
        status_bar = ttk.Frame(self.root, padding=(18, 7))
        status_bar.pack(side="bottom", fill="x")
        ttk.Label(
            status_bar, textvariable=self.status_var, foreground="#64748b"
        ).pack(side="left")
        ttk.Label(
            status_bar, textvariable=self.hotkey_hint_var,
            foreground="#94a3b8", font=(FONT, 9),
        ).pack(side="right")

        body = ttk.Frame(self.root, padding=(14, 12, 14, 8))
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, minsize=360)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        # Left: click parameters
        left = ttk.LabelFrame(body, text="点击参数", padding=12)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        left.columnconfigure(1, weight=1)

        def add_row(row: int, label: str) -> None:
            ttk.Label(left, text=label).grid(
                row=row, column=0, sticky="w", pady=(0, 6)
            )

        add_row(0, "点击间隔")
        interval_box = ttk.Frame(left)
        interval_box.grid(row=0, column=1, sticky="ew", pady=(0, 6))
        interval_box.columnconfigure(0, weight=1)
        self.interval_spin = ttk.Spinbox(
            interval_box, from_=10, to=3600000, increment=10,
            textvariable=self.interval_var, width=10,
        )
        self.interval_spin.grid(row=0, column=0, sticky="ew")
        ttk.Label(interval_box, text="毫秒").grid(row=0, column=1, padx=(5, 0))

        add_row(1, "鼠标按键")
        self.button_combo = ttk.Combobox(
            left, state="readonly", textvariable=self.button_var,
            values=list(BUTTON_LABELS), width=10,
        )
        self.button_combo.grid(row=1, column=1, sticky="ew", pady=(0, 6))

        add_row(2, "点击方式")
        self.type_combo = ttk.Combobox(
            left, state="readonly", textvariable=self.type_var,
            values=list(TYPE_LABELS), width=10,
        )
        self.type_combo.grid(row=2, column=1, sticky="ew", pady=(0, 6))

        add_row(3, "点击次数")
        repeat_box = ttk.Frame(left)
        repeat_box.grid(row=3, column=1, sticky="ew", pady=(0, 6))
        repeat_box.columnconfigure(0, weight=1)
        self.repeat_spin = ttk.Spinbox(
            repeat_box, from_=0, to=99999999, increment=1,
            textvariable=self.repeat_var, width=10,
        )
        self.repeat_spin.grid(row=0, column=0, sticky="ew")
        ttk.Label(repeat_box, text="0 = 无限").grid(row=0, column=1, padx=(5, 0))

        add_row(4, "启动倒计时")
        countdown_box = ttk.Frame(left)
        countdown_box.grid(row=4, column=1, sticky="ew", pady=(0, 6))
        countdown_box.columnconfigure(0, weight=1)
        self.countdown_spin = ttk.Spinbox(
            countdown_box, from_=0, to=60, increment=1,
            textvariable=self.countdown_var, width=10,
        )
        self.countdown_spin.grid(row=0, column=0, sticky="ew")
        ttk.Label(countdown_box, text="秒").grid(row=0, column=1, padx=(5, 0))

        ttk.Separator(left, orient="horizontal").grid(
            row=5, column=0, columnspan=2, sticky="ew", pady=(3, 8)
        )
        self.fixed_check = ttk.Checkbutton(
            left, text="固定点击坐标（勾选后 X/Y 生效）",
            variable=self.fixed_var, command=self._sync_fixed_state,
        )
        self.fixed_check.grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(0, 6)
        )

        target = ttk.Frame(left)
        target.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(0, 7))
        target.columnconfigure(0, weight=1)
        target.columnconfigure(1, weight=1)
        self.fixed_x_entry = ttk.Entry(
            target, textvariable=self.fixed_x_var, width=8
        )
        self.fixed_x_entry.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.fixed_y_entry = ttk.Entry(
            target, textvariable=self.fixed_y_var, width=8
        )
        self.fixed_y_entry.grid(row=0, column=1, sticky="ew", padx=(4, 0))
        ttk.Label(
            left, text="左侧 X，右侧 Y", style="Muted.TLabel"
        ).grid(row=8, column=0, columnspan=2, sticky="w", pady=(0, 6))
        self.pick_fixed_btn = ttk.Button(
            left, text="把当前坐标设为固定点", command=self._set_fixed_to_current
        )
        self.pick_fixed_btn.grid(
            row=9, column=0, columnspan=2, sticky="ew", pady=(0, 9)
        )

        button_row = ttk.Frame(left)
        button_row.grid(row=10, column=0, columnspan=2, sticky="ew")
        button_row.columnconfigure(0, weight=1)
        button_row.columnconfigure(1, weight=1)
        self.start_btn = tk.Button(
            button_row, text="▶  开始", command=self.start_clicking,
            bg="#2563eb", fg="white", activebackground="#1d4ed8",
            activeforeground="white", relief="flat", bd=0,
            font=(FONT, 11, "bold"), cursor="hand2", pady=7,
        )
        self.start_btn.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.stop_btn = tk.Button(
            button_row, text="■  停止", command=self.stop_clicking,
            bg="#e2e8f0", fg="#475569", activebackground="#cbd5e1",
            activeforeground="#334155", relief="flat", bd=0,
            font=(FONT, 11, "bold"), cursor="hand2", pady=7,
            state="disabled",
        )
        self.stop_btn.grid(row=0, column=1, sticky="ew", padx=(4, 0))
        ttk.Label(
            left, textvariable=self.progress_var, style="Muted.TLabel"
        ).grid(row=11, column=0, columnspan=2, pady=(8, 0))

        left.rowconfigure(12, weight=1)
        ttk.Label(
            left,
            text=(
                "提示\n"
                "• 不勾选固定坐标时，在鼠标当前位置点击。\n"
                "• 记录目标点：窗口内按 F8，或点“3 秒后记录”再移回目标。\n"
                "• 无限点击时，F7 可随时停止。"
            ),
            style="Muted.TLabel", justify="left",
        ).grid(row=12, column=0, columnspan=2, sticky="sw", pady=(16, 0))

        self._param_widgets = [
            self.interval_spin, self.button_combo, self.type_combo,
            self.repeat_spin, self.countdown_spin, self.fixed_check,
            self.fixed_x_entry, self.fixed_y_entry, self.pick_fixed_btn,
        ]

        # Right: live mouse position/color on top, saved records below.
        right = ttk.Frame(body)
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(2, weight=1)

        live_card = ttk.LabelFrame(
            right, text="鼠标位置与颜色（实时）", padding=12
        )
        live_card.grid(row=0, column=0, sticky="ew")
        live_card.columnconfigure(0, weight=1)

        live = ttk.Frame(live_card, style="Card.TFrame")
        live.grid(row=0, column=0, sticky="ew")
        live.columnconfigure(0, weight=1)

        ttk.Label(
            live, textvariable=self.live_xy_var, style="Live.TLabel"
        ).grid(row=0, column=0, sticky="w", padx=2)
        self.swatch = tk.Canvas(
            live, width=68, height=46, highlightthickness=1,
            highlightbackground="#cbd5e1", bg="#FFFFFF",
        )
        self.swatch.grid(row=0, column=1, rowspan=2, padx=(10, 2), sticky="e")
        self.swatch.create_rectangle(
            0, 0, 68, 46, fill="#FFFFFF", outline="", tags="fill"
        )
        ttk.Label(
            live, textvariable=self.live_hex_var, style="Hex.TLabel"
        ).grid(row=1, column=0, sticky="w", padx=2, pady=(5, 0))
        ttk.Label(
            live, textvariable=self.live_rgb_var, style="Muted.TLabel"
        ).grid(row=2, column=0, columnspan=2, sticky="w", padx=2, pady=(2, 0))

        actions = ttk.Frame(live_card)
        actions.grid(row=1, column=0, sticky="ew", pady=(12, 0))
        for column in range(3):
            actions.columnconfigure(column, weight=1, uniform="live_actions")
        ttk.Button(
            actions, text="记录当前点",
            command=self.record_current_point,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        ttk.Button(
            actions, text="3 秒后记录", command=self.record_after_delay
        ).grid(row=0, column=1, sticky="ew", padx=4)
        ttk.Button(
            actions, text="复制颜色", command=self.copy_live_color
        ).grid(row=0, column=2, sticky="ew", padx=(4, 0))
        ttk.Label(
            live_card,
            text="鼠标移动时实时刷新；记录会立即追加保存到 samples.csv。",
            style="Muted.TLabel", wraplength=540, justify="left",
        ).grid(row=2, column=0, sticky="w", pady=(8, 0))

        script_card = ttk.LabelFrame(
            right,
            text="脚本动作（按键 / 移动 / 拖拽 / 点击）",
            padding=10,
        )
        script_card.grid(row=1, column=0, sticky="ew", pady=(12, 0))
        script_card.columnconfigure(0, weight=1)
        script_card.rowconfigure(1, weight=1)

        script_toolbar = ttk.Frame(script_card)
        script_toolbar.grid(
            row=0, column=0, columnspan=2, sticky="ew", pady=(0, 7)
        )
        ttk.Label(
            script_toolbar, textvariable=self.script_count_var,
            background="#ffffff", foreground="#334155",
            font=(FONT, 10, "bold"),
        ).pack(side="left")
        script_btn_box = ttk.Frame(script_toolbar)
        script_btn_box.pack(side="right")
        for index, (label, command) in enumerate((
            ("添加按键", self.add_key_step),
            ("添加移动", self.add_move_step),
            ("添加拖拽", self.add_drag_step),
            ("添加点击", self.add_click_step),
            ("删除", self.delete_script_step),
            ("清空", self.clear_script),
        )):
            ttk.Button(
                script_btn_box, text=label, command=command
            ).grid(
                row=index // 2, column=index % 2, padx=(5, 0), pady=1
            )

        script_columns = ("type", "params", "delay")
        self.script_tree = ttk.Treeview(
            script_card, columns=script_columns, show="headings",
            height=4, selectmode="extended",
        )
        script_headings = {
            "type": ("类型", 72), "params": ("参数", 410),
            "delay": ("步后延迟", 90),
        }
        for key, (title, width) in script_headings.items():
            self.script_tree.heading(key, text=title)
            self.script_tree.column(
                key, width=width,
                anchor="w" if key != "delay" else "center",
            )
        self.script_tree.grid(row=1, column=0, sticky="nsew")
        script_scroll = ttk.Scrollbar(
            script_card, orient="vertical", command=self.script_tree.yview
        )
        script_scroll.grid(row=1, column=1, sticky="ns")
        self.script_tree.configure(yscrollcommand=script_scroll.set)

        script_actions = ttk.Frame(script_card)
        script_actions.grid(row=2, column=0, columnspan=2, sticky="ew")
        script_actions.columnconfigure(0, weight=1)
        script_actions.columnconfigure(1, weight=1)
        self.script_run_btn = tk.Button(
            script_actions, text="▶  执行脚本", command=self.run_script,
            bg="#2563eb", fg="white", activebackground="#1d4ed8",
            activeforeground="white", relief="flat", bd=0,
            font=(FONT, 11, "bold"), cursor="hand2", pady=6,
        )
        self.script_run_btn.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.script_stop_btn = tk.Button(
            script_actions, text="■  停止脚本", command=self.stop_script,
            bg="#e2e8f0", fg="#475569", activebackground="#cbd5e1",
            activeforeground="#334155", relief="flat", bd=0,
            font=(FONT, 11, "bold"), cursor="hand2", pady=6,
            state="disabled",
        )
        self.script_stop_btn.grid(row=0, column=1, sticky="ew", padx=(4, 0))
        ttk.Label(
            script_card,
            text="可执行全局热键：F12，冲突时为 Ctrl+Alt+E；步骤按顺序运行，每步后可设延迟。",
            style="Muted.TLabel", wraplength=540, justify="left",
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(8, 0))

        samples = ttk.LabelFrame(
            right, text="已保存的鼠标位置与颜色", padding=10
        )
        samples.grid(row=2, column=0, sticky="nsew", pady=(12, 0))
        samples.columnconfigure(0, weight=1)
        samples.rowconfigure(1, weight=1)

        toolbar = ttk.Frame(samples)
        toolbar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 7))
        ttk.Label(
            toolbar, textvariable=self.sample_count_var,
            background="#ffffff", foreground="#334155",
            font=(FONT, 10, "bold"),
        ).pack(side="left")
        btn_box = ttk.Frame(toolbar)
        btn_box.pack(side="right")
        for index, (label, command) in enumerate((
            ("设为固定点", self.use_selected_as_fixed),
            ("删除", self.delete_selected),
            ("清空", self.clear_samples),
            ("保存 CSV", self.save_samples),
            ("打开目录", self.open_folder),
        )):
            ttk.Button(btn_box, text=label, command=command).grid(
                row=index // 2, column=index % 2, padx=(5, 0), pady=1
            )

        columns = ("time", "x", "y", "hex", "rgb")
        self.tree = ttk.Treeview(
            samples, columns=columns, show="headings", height=8,
            selectmode="extended",
        )
        headings = {
            "time": ("时间", 158), "x": ("X", 50), "y": ("Y", 50),
            "hex": ("颜色 HEX", 88), "rgb": ("RGB", 100),
        }
        for key, (title, width) in headings.items():
            self.tree.heading(key, text=title)
            self.tree.column(
                key, width=width,
                anchor="w" if key == "time" else "center",
            )
        self.tree.grid(row=1, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(
            samples, orient="vertical", command=self.tree.yview
        )
        scroll.grid(row=1, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.bind("<Double-1>", lambda _event: self.copy_selected_hex())

        self._sync_fixed_state()

    # ---- live cursor/color ----------------------------------------------
    def _start_live_preview(self) -> None:
        self.root.after(100, self._poll_live)

    def _poll_live(self) -> None:
        if self._closing:
            return
        pos = get_cursor_pos()
        if pos:
            x, y = pos
            self.live_xy_var.set(f"X {x:<6}  Y {y}")
            rgb = get_pixel_color(x, y)
            if rgb:
                hex_value = rgb_to_hex(rgb)
                self.live_hex_var.set(hex_value)
                self.live_rgb_var.set(f"RGB {rgb[0]}, {rgb[1]}, {rgb[2]}")
                if hex_value != self._last_live_color:
                    self.swatch.itemconfigure("fill", fill=hex_value)
                    self._last_live_color = hex_value
        self.root.after(100, self._poll_live)

    def _set_fixed_to_current(self) -> None:
        pos = get_cursor_pos()
        if not pos:
            messagebox.showerror(APP_NAME, "读取当前鼠标位置失败。")
            return
        self.fixed_x_var.set(str(pos[0]))
        self.fixed_y_var.set(str(pos[1]))
        self.fixed_var.set(True)
        self._sync_fixed_state()
        self.status_var.set(f"固定点已设为 ({pos[0]}, {pos[1]})")

    def _sync_fixed_state(self) -> None:
        state = "normal" if self.fixed_var.get() else "disabled"
        try:
            self.fixed_x_entry.configure(state=state)
            self.fixed_y_entry.configure(state=state)
        except Exception:
            pass

    # ---- sample persistence ---------------------------------------------
    def _sample_values(self, record: dict) -> tuple:
        return (
            record["time"], record["x"], record["y"],
            record["hex"], f'{record["r"]}, {record["g"]}, {record["b"]}',
        )

    def _insert_tree_row(self, record: dict) -> None:
        self.tree.insert("", "end", values=self._sample_values(record))

    def _update_sample_count(self) -> None:
        self.sample_count_var.set(f"已记录 {len(self._records)} 个点")

    def _load_samples(self) -> None:
        if not SAMPLES_FILE.exists():
            self._update_sample_count()
            return
        loaded = 0
        try:
            with SAMPLES_FILE.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    try:
                        record = {
                            "time": row.get("时间", ""),
                            "x": int(row.get("X", 0)),
                            "y": int(row.get("Y", 0)),
                            "hex": row.get("颜色HEX", "#000000"),
                            "r": int(row.get("R", 0)),
                            "g": int(row.get("G", 0)),
                            "b": int(row.get("B", 0)),
                        }
                    except (TypeError, ValueError):
                        continue
                    self._records.append(record)
                    self._insert_tree_row(record)
                    loaded += 1
        except OSError as exc:
            self.status_var.set(f"读取 samples.csv 失败：{exc}")
            return
        self._update_sample_count()
        if loaded:
            self.status_var.set(f"已载入历史记录 {loaded} 条")

    def save_samples(self) -> None:
        tmp = SAMPLES_FILE.with_suffix(".csv.tmp")
        try:
            with tmp.open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(SAMPLE_HEADERS)
                for record in self._records:
                    writer.writerow(self._sample_values(record))
            os.replace(tmp, SAMPLES_FILE)
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"保存 CSV 失败：\n{exc}")
            return
        self.status_var.set(f"已保存 {len(self._records)} 条记录到 samples.csv")

    def record_after_delay(self) -> None:
        self.status_var.set("3 秒后记录；请把鼠标移到目标位置…")
        self.root.after(3000, self.record_current_point)

    def record_current_point(self) -> None:
        pos = get_cursor_pos()
        if not pos:
            messagebox.showerror(APP_NAME, "读取当前鼠标位置失败。")
            return
        x, y = pos
        rgb = get_pixel_color(x, y)
        if not rgb:
            messagebox.showerror(APP_NAME, "当前坐标无法取色。")
            return
        record = {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "x": x, "y": y, "hex": rgb_to_hex(rgb),
            "r": rgb[0], "g": rgb[1], "b": rgb[2],
        }
        self._records.append(record)
        self._insert_tree_row(record)
        self._update_sample_count()
        self.save_samples()
        self.status_var.set(f"已记录 ({x}, {y}) {record['hex']}")

    def _selected_indices(self) -> list[int]:
        indices = []
        for item in self.tree.selection():
            try:
                indices.append(int(self.tree.index(item)))
            except (ValueError, tk.TclError):
                pass
        return sorted(set(indices), reverse=True)

    def delete_selected(self) -> None:
        indices = self._selected_indices()
        if not indices:
            messagebox.showinfo(APP_NAME, "请先在表格中选中要删除的记录。")
            return
        if not messagebox.askyesno(
            APP_NAME, f"删除选中的 {len(indices)} 条记录？"
        ):
            return
        for index in indices:
            del self._records[index]
        self._rebuild_tree()
        self.save_samples()
        self.status_var.set(f"已删除 {len(indices)} 条记录")

    def clear_samples(self) -> None:
        if not self._records:
            return
        if not messagebox.askyesno(
            APP_NAME, "清空全部记录，并覆盖 samples.csv？"
        ):
            return
        self._records.clear()
        self._rebuild_tree()
        self.save_samples()
        self.status_var.set("记录已清空")

    def _rebuild_tree(self) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)
        for record in self._records:
            self._insert_tree_row(record)
        self._update_sample_count()

    def use_selected_as_fixed(self) -> None:
        selection = self.tree.selection()
        if not selection:
            messagebox.showinfo(APP_NAME, "请先选中一条记录。")
            return
        values = self.tree.item(selection[0], "values")
        try:
            x, y = int(values[1]), int(values[2])
        except (IndexError, ValueError):
            return
        self.fixed_x_var.set(str(x))
        self.fixed_y_var.set(str(y))
        self.fixed_var.set(True)
        self._sync_fixed_state()
        self.status_var.set(f"固定点已设为 ({x}, {y})")

    def copy_live_color(self) -> None:
        text = self.live_hex_var.get()
        if not text or text == "--":
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.status_var.set(f"已复制颜色 {text}")

    def copy_selected_hex(self) -> None:
        selection = self.tree.selection()
        if not selection:
            return
        values = self.tree.item(selection[0], "values")
        if len(values) >= 4:
            self.root.clipboard_clear()
            self.root.clipboard_append(values[3])
            self.status_var.set(f"已复制颜色 {values[3]}")

    def open_folder(self) -> None:
        try:
            os.startfile(str(BASE_DIR))  # type: ignore[attr-defined]
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"打开文件夹失败：\n{exc}")

    # ---- script UI and persistence --------------------------------------
    def _script_step_values(self, step: dict) -> tuple:
        kind = step["type"]
        delay_ms = int(step.get("delay_ms", 100))
        if kind == "key":
            params = f"按 {step['key']}"
        elif kind == "move":
            params = (
                f"{step['x1']},{step['y1']} -> "
                f"{step['x2']},{step['y2']}（{step.get('duration_ms', 500)}ms）"
            )
        elif kind == "drag":
            params = (
                f"拖 {step['x1']},{step['y1']} -> "
                f"{step['x2']},{step['y2']}（{step.get('duration_ms', 500)}ms）"
            )
        elif kind == "click":
            params = (
                f"点 ({step['x']},{step['y']}) "
                f"{step.get('button', 'left')}/"
                f"{step.get('click_type', 'single')}"
            )
        else:
            params = kind
        return kind, params, str(delay_ms)

    def _insert_script_row(self, step: dict) -> None:
        self.script_tree.insert("", "end", values=self._script_step_values(step))

    def _update_script_count(self) -> None:
        self.script_count_var.set(f"脚本步骤 {len(self._script_steps)}")

    def _load_script(self) -> None:
        if not SCRIPT_FILE.exists():
            self._update_script_count()
            return
        try:
            data = json.loads(SCRIPT_FILE.read_text(encoding="utf-8"))
            if not isinstance(data, list):
                return
            for step in data:
                if isinstance(step, dict) and step.get("type") in {
                    "key", "move", "drag", "click"
                }:
                    self._script_steps.append(step)
                    self._insert_script_row(step)
        except (OSError, ValueError):
            self.status_var.set("读取 script.json 失败，已忽略")
        self._update_script_count()

    def _save_script(self) -> None:
        try:
            SCRIPT_FILE.write_text(
                json.dumps(self._script_steps, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"保存 script.json 失败：\n{exc}")

    def add_key_step(self) -> None:
        key = simpledialog.askstring(
            APP_NAME, "按键名称（如 a、enter、F5）", parent=self.root
        )
        if key is None or not key.strip():
            return
        delay = simpledialog.askinteger(
            APP_NAME, "步骤后延迟（毫秒，0~60000）",
            initialvalue=200, parent=self.root,
        )
        if delay is None or not 0 <= delay <= 60000:
            return
        self._script_steps.append({
            "type": "key", "key": key.strip(), "delay_ms": delay,
        })
        self._insert_script_row(self._script_steps[-1])
        self._update_script_count()
        self._save_script()

    def _add_move_drag_step(self, kind: str) -> None:
        current = get_cursor_pos() or (0, 0)
        title = "添加移动" if kind == "move" else "添加拖拽"
        x1 = simpledialog.askinteger(
            APP_NAME, f"{title}：起始 X",
            initialvalue=current[0], parent=self.root,
        )
        if x1 is None:
            return
        y1 = simpledialog.askinteger(
            APP_NAME, f"{title}：起始 Y",
            initialvalue=current[1], parent=self.root,
        )
        if y1 is None:
            return
        x2 = simpledialog.askinteger(
            APP_NAME, f"{title}：结束 X", initialvalue=x1,
            parent=self.root,
        )
        if x2 is None:
            return
        y2 = simpledialog.askinteger(
            APP_NAME, f"{title}：结束 Y", initialvalue=y1,
            parent=self.root,
        )
        if y2 is None:
            return
        duration = simpledialog.askinteger(
            APP_NAME, "移动时长（毫秒，0~120000）",
            initialvalue=500, parent=self.root,
        )
        if duration is None or not 0 <= duration <= 120000:
            return
        delay = simpledialog.askinteger(
            APP_NAME, "步骤后延迟（毫秒，0~60000）",
            initialvalue=200, parent=self.root,
        )
        if delay is None or not 0 <= delay <= 60000:
            return
        step = {
            "type": kind, "x1": x1, "y1": y1, "x2": x2, "y2": y2,
            "duration_ms": duration, "delay_ms": delay,
        }
        if kind == "drag":
            step["button"] = "left"
        self._script_steps.append(step)
        self._insert_script_row(step)
        self._update_script_count()
        self._save_script()

    def add_move_step(self) -> None:
        self._add_move_drag_step("move")

    def add_drag_step(self) -> None:
        self._add_move_drag_step("drag")

    def add_click_step(self) -> None:
        current = get_cursor_pos() or (0, 0)
        x = simpledialog.askinteger(
            APP_NAME, "点击位置 X", initialvalue=current[0],
            parent=self.root,
        )
        if x is None:
            return
        y = simpledialog.askinteger(
            APP_NAME, "点击位置 Y", initialvalue=current[1],
            parent=self.root,
        )
        if y is None:
            return
        delay = simpledialog.askinteger(
            APP_NAME, "步骤后延迟（毫秒，0~60000）",
            initialvalue=200, parent=self.root,
        )
        if delay is None or not 0 <= delay <= 60000:
            return
        step = {
            "type": "click", "x": x, "y": y,
            "button": "left", "click_type": "single", "delay_ms": delay,
        }
        self._script_steps.append(step)
        self._insert_script_row(step)
        self._update_script_count()
        self._save_script()

    def _selected_script_indices(self) -> list[int]:
        indices = []
        for item in self.script_tree.selection():
            try:
                indices.append(int(self.script_tree.index(item)))
            except (ValueError, tk.TclError):
                pass
        return sorted(set(indices), reverse=True)

    def delete_script_step(self) -> None:
        indices = self._selected_script_indices()
        if not indices:
            messagebox.showinfo(APP_NAME, "请先选中一个脚本步骤。")
            return
        for index in indices:
            del self._script_steps[index]
        self._rebuild_script_tree()
        self._save_script()
        self.status_var.set(f"已删除 {len(indices)} 个脚本步骤")

    def clear_script(self) -> None:
        if not self._script_steps:
            return
        if not messagebox.askyesno(APP_NAME, "清空全部脚本步骤？"):
            return
        self._script_steps.clear()
        self._rebuild_script_tree()
        self._save_script()
        self.status_var.set("脚本步骤已清空")

    def _rebuild_script_tree(self) -> None:
        for item in self.script_tree.get_children():
            self.script_tree.delete(item)
        for step in self._script_steps:
            self._insert_script_row(step)
        self._update_script_count()

    def _set_script_running_ui(self, running: bool) -> None:
        self._script_running = running
        if running:
            self.script_run_btn.configure(state="disabled", bg="#93b4f5")
            self.script_stop_btn.configure(
                state="normal", bg="#dc2626", fg="white",
                activebackground="#b91c1c", activeforeground="white",
            )
        else:
            self.script_run_btn.configure(state="normal", bg="#2563eb")
            self.script_stop_btn.configure(
                state="disabled", bg="#e2e8f0", fg="#475569",
                activebackground="#cbd5e1", activeforeground="#334155",
            )

    def run_script(self) -> None:
        if self._script_running:
            return
        if not self._script_steps:
            messagebox.showinfo(APP_NAME, "请先添加脚本步骤。")
            return
        self._save_script()
        if self.script_engine.start(self._script_steps):
            self._set_script_running_ui(True)
            self.status_var.set("脚本执行中")
        else:
            self.status_var.set("脚本仍在运行，请先停止")

    def stop_script(self) -> None:
        if not self._script_running:
            return
        self.script_engine.stop()
        self.status_var.set("正在停止脚本…")

    # ---- config ----------------------------------------------------------
    def _load_config(self) -> None:
        if not CONFIG_FILE.exists():
            return
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        cfg = {**DEFAULT_CONFIG, **data}
        self.interval_var.set(str(cfg["interval_ms"]))
        self.button_var.set(BUTTON_REVERSE.get(cfg["button"], "左键"))
        self.type_var.set(TYPE_REVERSE.get(cfg["click_type"], "单击"))
        self.repeat_var.set(str(cfg["repeat"]))
        self.countdown_var.set(str(cfg["countdown"]))
        self.fixed_var.set(bool(cfg["fixed"]))
        self.fixed_x_var.set(str(cfg["fixed_x"]))
        self.fixed_y_var.set(str(cfg["fixed_y"]))
        self._sync_fixed_state()

    def _collect_settings(self) -> dict | None:
        try:
            interval = int(self.interval_var.get().strip())
            repeat = int(self.repeat_var.get().strip())
            countdown = int(self.countdown_var.get().strip())
            fixed = bool(self.fixed_var.get())
            fx = int(self.fixed_x_var.get().strip() or "0")
            fy = int(self.fixed_y_var.get().strip() or "0")
        except ValueError:
            messagebox.showerror(APP_NAME, "参数必须是整数。")
            return None
        if not 10 <= interval <= 3_600_000:
            messagebox.showerror(APP_NAME, "点击间隔应在 10 到 3,600,000 毫秒之间。")
            return None
        if repeat < 0:
            messagebox.showerror(APP_NAME, "点击次数不能小于 0。")
            return None
        if not 0 <= countdown <= 60:
            messagebox.showerror(APP_NAME, "倒计时应在 0 到 60 秒之间。")
            return None
        return {
            "interval_ms": interval,
            "button": BUTTON_LABELS[self.button_var.get()],
            "click_type": TYPE_LABELS[self.type_var.get()],
            "repeat": repeat,
            "countdown": countdown,
            "fixed": fixed,
            "fixed_x": fx,
            "fixed_y": fy,
        }

    def _save_config(self) -> None:
        settings = self._collect_settings_quiet()
        if settings is None:
            return
        try:
            CONFIG_FILE.write_text(
                json.dumps(settings, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass

    def _collect_settings_quiet(self) -> dict | None:
        try:
            return {
                "interval_ms": int(self.interval_var.get().strip()),
                "button": BUTTON_LABELS.get(self.button_var.get(), "left"),
                "click_type": TYPE_LABELS.get(self.type_var.get(), "single"),
                "repeat": int(self.repeat_var.get().strip()),
                "countdown": int(self.countdown_var.get().strip()),
                "fixed": bool(self.fixed_var.get()),
                "fixed_x": int(self.fixed_x_var.get().strip() or "0"),
                "fixed_y": int(self.fixed_y_var.get().strip() or "0"),
            }
        except ValueError:
            return None

    # ---- start/stop ------------------------------------------------------
    def _set_running_ui(self, running: bool) -> None:
        self._running = running
        if running:
            self.start_btn.configure(state="disabled", bg="#93b4f5")
            self.stop_btn.configure(
                state="normal", bg="#dc2626", fg="white",
                activebackground="#b91c1c", activeforeground="white",
            )
        else:
            self.start_btn.configure(state="normal", bg="#2563eb")
            self.stop_btn.configure(
                state="disabled", bg="#e2e8f0", fg="#475569",
                activebackground="#cbd5e1", activeforeground="#334155",
            )
        # Keep parameters accessible; a running job uses its captured snapshot.

    def start_clicking(self) -> None:
        if self._running:
            return
        settings = self._collect_settings()
        if settings is None:
            return
        self._save_config()
        if self.engine.start(settings):
            self._set_running_ui(True)
            self.progress_var.set("准备中…")
            self.status_var.set("点击任务已启动")
        else:
            self.status_var.set("点击线程仍在退出，请稍后再试")

    def stop_clicking(self) -> None:
        if not self._running:
            return
        self.engine.stop()
        self.status_var.set("正在停止…")
        self.progress_var.set("正在停止…")

    # ---- global hotkeys --------------------------------------------------
    def _update_hotkey_hint(self) -> None:
        keys = self.hotkeys.active_keys
        if len(keys) == len(ACTION_LABELS):
            self.hotkey_hint_var.set(
                "热键：" + " | ".join(
                    f"{ACTION_LABELS[action]} {label}"
                    for action, label in keys.items()
                )
            )
        else:
            self.hotkey_hint_var.set(
                "热键以标题栏提示为准；未注册的可用界面按钮"
            )

    def _start_hotkeys(self) -> None:
        try:
            self.hotkeys.start()
        except Exception as exc:
            self.hotkey_var.set("热键注册失败")
            self.status_var.set(f"全局热键不可用：{exc}")

    def _drain_events(self) -> None:
        if self._closing:
            return
        try:
            while True:
                event = self.events.get_nowait()
                self._handle_event(event)
        except queue.Empty:
            pass
        self.root.after(60, self._drain_events)

    def _handle_event(self, event) -> None:
        kind = event[0]
        if kind == "hotkey":
            if event[1] == "start":
                self.start_clicking()
            elif event[1] == "stop":
                self.stop_clicking()
            elif event[1] == "record":
                self.record_current_point()
            elif event[1] == "record_delay":
                self.record_after_delay()
            elif event[1] == "run_script":
                self.run_script()
        elif kind == "hotkey_status":
            self.hotkey_var.set(event[1])
            self._update_hotkey_hint()
        elif kind == "countdown":
            self.progress_var.set(f"倒计时 {event[1]} 秒…")
        elif kind == "engine" and event[1] == "started":
            data = event[2]
            if data["countdown"] == 0:
                self.progress_var.set("点击中…")
        elif kind == "progress":
            count = event[1]
            self.progress_var.set(f"已点击 {count} 次")
            self.status_var.set(f"运行中 · 已点击 {count} 次")
        elif kind == "script" and event[1] == "started":
            self.progress_var.set(f"脚本共 {event[2]} 步")
        elif kind == "script" and event[1] == "progress":
            self.status_var.set(f"脚本执行中：第 {event[1]} 步")
        elif kind == "script" and event[1] == "finished":
            data = event[2]
            self._set_script_running_ui(False)
            self.progress_var.set(
                f"{data['reason']} · 到第 {data['step']} 步"
            )
            self.status_var.set(
                f"脚本{data['reason']}，已执行到第 {data['step']} 步"
            )
        elif kind == "engine" and event[1] == "finished":
            data = event[2]
            self._set_running_ui(False)
            self.progress_var.set(f"{data['reason']} · 共 {data['clicked']} 次")
            self.status_var.set(
                f"{data['reason']}，本次共点击 {data['clicked']} 次"
            )

    # ---- shutdown --------------------------------------------------------
    def _on_close(self) -> None:
        if self._closing:
            return
        if self._running:
            if not messagebox.askyesno(APP_NAME, "点击任务正在运行，确定退出？"):
                return
        self._closing = True
        self._save_config()
        try:
            self.engine.stop()
        except Exception:
            pass
        try:
            self.script_engine.stop()
        except Exception:
            pass
        try:
            self.hotkeys.stop()
        except Exception:
            pass
        try:
            self.root.destroy()
        except tk.TclError:
            pass


def main() -> None:
    enable_dpi_awareness()
    root = tk.Tk()
    app = AutoClickerApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()