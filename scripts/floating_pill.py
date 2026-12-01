#!/usr/bin/env python3
"""Independent topmost floating pill + hover-expanded dashboard + Win32 system tray.

v1.0.1 architecture (100% standalone, zero host injection, zero external pip deps required):
- Never touches Antigravity.exe, DevToolsActivePort, or any host process.
- Mini pill has NO close 'x' (prevents accidental close while dragging).
- Expanded panel 'x' ONLY collapses the panel & unpins (never closes the pill).
- Hiding sends the pill cleanly to the Windows notification area (system tray) via
  pure Win32 Shell_NotifyIconW, and stays instantly recallable via:
    1) Left-clicking the green/yellow/red system tray icon (right-click for full menu);
    2) Clicking the "召回浮条 / 隐藏浮条" button in AGY's right-hand Sidecar panel;
    3) Automatic red-alert wakeup whenever a NEW 20 MB red stop occurs while hidden.
- Lifecycle is bound to its parent AGY Sidecar PID via Win32 OpenProcess watchdog:
  opens automatically when AGY opens, and cleanly deletes tray icon & exits within ~1.5s
  when AGY closes or the plugin is disabled.
"""

from __future__ import annotations

import argparse
import atexit
import ctypes
from ctypes import wintypes
import json
import math
import os
import re
import struct
import subprocess
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

# Enable sharp Per-Monitor V2 DPI scaling on Windows BEFORE creating Tk root
if os.name == "nt":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from common import MB, force_utf8_stdio, get_cache_dir, get_config_path, load_config  # noqa: E402

TRANSPARENT_KEY = "#010203"
BG_PILL = "#141922"
BG_PANEL = "#11161e"
BG_CARD = "#19202b"
BG_CARD_ALT = "#1f2735"
BORDER_SUBTLE = "#2b3545"
FG_PRIMARY = "#edf2f7"
FG_MUTED = "#8b98a9"

COL_GREEN = "#22c55e"
COL_GREEN_DIM = "#14532d"
COL_YELLOW = "#f59e0b"
COL_YELLOW_DIM = "#78350f"
COL_RED = "#ef4444"
COL_RED_DIM = "#7f1d1d"
COL_BLUE = "#38bdf8"
COL_ACCENT_BTN = "#2563eb"

PILL_W = 294
PILL_H = 36
PANEL_W = 396
PANEL_H = 492

EVENT_LABELS = {
    "session_start": "就位",
    "green_check": "绿灯",
    "green_progress": "水位",
    "yellow_warn": "黄灯",
    "yellow_check": "黄灯",
    "red_stop": "红灯停",
    "safe_model_bypass": "安全放",
    "force_bypass": "强放行",
    "image_compressed": "压图",
    "image_raw_bypass": "原图",
    "video_denied": "拦视频",
    "audio_denied": "拦音频",
    "pdf_denied": "拦PDF",
    "budget_denied": "防爆拦",
    "text_denied": "拦文本",
}


def is_pid_alive(pid: int) -> bool:
    """Return True if process `pid` is still running on Windows/POSIX."""
    if pid <= 0:
        return True
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    else:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False


def acquire_single_instance_lock(lock_path: Path) -> bool:
    if lock_path.is_file():
        try:
            data = json.loads(lock_path.read_text(encoding="utf-8"))
            old_pid = int(data.get("pid", 0))
            if old_pid > 0 and old_pid != os.getpid() and is_pid_alive(old_pid):
                return False
        except Exception:
            pass
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text(
            json.dumps({"pid": os.getpid(), "started_at": time.time()}),
            encoding="utf-8",
        )
    except Exception:
        pass
    return True


def release_single_instance_lock(lock_path: Path) -> None:
    try:
        if lock_path.is_file():
            data = json.loads(lock_path.read_text(encoding="utf-8"))
            if int(data.get("pid", 0)) == os.getpid():
                lock_path.unlink(missing_ok=True)
    except Exception:
        pass


def draw_rounded_rect(
    canvas: tk.Canvas,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    r: float,
    **kwargs: Any,
) -> int:
    r = max(0.0, min(r, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    pts = [
        x1 + r, y1,
        x2 - r, y1,
        x2, y1,
        x2, y1 + r,
        x2, y2 - r,
        x2, y2,
        x2 - r, y2,
        x1 + r, y2,
        x1, y2,
        x1, y2 - r,
        x1, y1 + r,
        x1, y1,
    ]
    return canvas.create_polygon(pts, smooth=True, splinesteps=24, **kwargs)


def blend_hex(c1: str, c2: str, t: float) -> str:
    t = max(0.0, min(1.0, float(t)))
    r1, g1, b1 = int(c1[1:3], 16), int(c1[3:5], 16), int(c1[5:7], 16)
    r2, g2, b2 = int(c2[1:3], 16), int(c2[3:5], 16), int(c2[5:7], 16)
    r = int(round(r1 + (r2 - r1) * t))
    g = int(round(g1 + (g2 - g1) * t))
    b = int(round(b1 + (b2 - b1) * t))
    return f"#{r:02x}{g:02x}{b:02x}"


def fmt_time_local(iso_str: str) -> str:
    if not iso_str:
        return "--:--:--"
    try:
        s = iso_str.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s).astimezone()
        return dt.strftime("%H:%M:%S")
    except Exception:
        return "--:--:--"


def _write_fallback_ico(path: Path, rgb: tuple[int, int, int]) -> None:
    """Write a crisp 16x16 32-bit BGRA .ico using pure stdlib (no Pillow required)."""
    w, h = 16, 16
    r0, g0, b0 = rgb
    pixels = bytearray()
    cx, cy = 7.5, 7.5
    # Bottom-up DIB pixel order
    for y in range(h - 1, -1, -1):
        for x in range(w):
            dist = math.hypot(x - cx, y - cy)
            if dist <= 5.2:
                pixels += bytes((b0, g0, r0, 255))
            elif dist <= 7.2:
                pixels += bytes((34, 25, 20, 255))  # dark circular housing ring
            else:
                pixels += bytes((0, 0, 0, 0))
    and_mask = b"\x00" * (h * 4)
    bih = struct.pack("<IIIHHIIIIII", 40, w, h * 2, 1, 32, 0, len(pixels) + len(and_mask), 0, 0, 0, 0)
    img_data = bih + bytes(pixels) + and_mask
    icon_dir = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(img_data), 6 + 16)
    path.write_bytes(icon_dir + entry + img_data)


def ensure_tray_icons(cache_dir: Path) -> dict[str, Path]:
    """Generate crisp green/yellow/red .ico icons in .cache/tray_icons/."""
    icon_dir = cache_dir / "tray_icons"
    icon_dir.mkdir(parents=True, exist_ok=True)
    specs = {
        "green": (34, 197, 94),
        "yellow": (245, 158, 11),
        "red": (239, 68, 68),
    }
    paths: dict[str, Path] = {}
    for level, rgb in specs.items():
        p = icon_dir / f"tray_{level}_v1.ico"
        paths[level] = p
        if p.is_file() and p.stat().st_size > 100:
            continue
        try:
            from PIL import Image, ImageDraw

            size = 64
            im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            draw = ImageDraw.Draw(im)
            # Dark rounded badge housing with crisp subtle border
            draw.rounded_rectangle((4, 4, size - 4, size - 4), radius=16, fill=(20, 25, 34, 255), outline=(64, 78, 99, 255), width=3)
            # Outer soft glow ring
            glow = (rgb[0], rgb[1], rgb[2], 95)
            draw.ellipse((12, 12, size - 12, size - 12), fill=glow)
            # Core status lamp
            draw.ellipse((18, 18, size - 18, size - 18), fill=(rgb[0], rgb[1], rgb[2], 255))
            # Subtle specular highlight
            draw.ellipse((23, 22, 33, 32), fill=(255, 255, 255, 130))
            im.save(p, format="ICO", sizes=[(16, 16), (32, 32)])
        except Exception:
            _write_fallback_ico(p, rgb)
    return paths


class Win32TrayIcon:
    """Zero-dependency Windows system tray icon via Shell_NotifyIconW (x64-safe ctypes)."""

    WM_NULL = 0x0000
    WM_DESTROY = 0x0002
    WM_CLOSE = 0x0010
    WM_COMMAND = 0x0111
    WM_USER = 0x0400
    WM_TRAY = WM_USER + 20
    WM_LBUTTONUP = 0x0202
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205

    NIM_ADD = 0x00000000
    NIM_MODIFY = 0x00000001
    NIM_DELETE = 0x00000002
    NIF_MESSAGE = 0x00000001
    NIF_ICON = 0x00000002
    NIF_TIP = 0x00000004

    IMAGE_ICON = 1
    LR_LOADFROMFILE = 0x00000010
    LR_DEFAULTSIZE = 0x00000040
    MF_STRING = 0x00000000
    MF_SEPARATOR = 0x00000800
    TPM_RIGHTBUTTON = 0x0002
    TPM_LEFTALIGN = 0x0000

    CMD_TOGGLE_VIS = 1001
    CMD_TOGGLE_PIN = 1002
    CMD_RESET_POS = 1003
    CMD_OPEN_CFG = 1004

    def __init__(
        self,
        cache_dir: Path,
        on_toggle_vis: Callable[[], None],
        on_toggle_pin: Callable[[], None],
        on_reset_pos: Callable[[], None],
        on_open_cfg: Callable[[], None],
        is_pill_visible_fn: Callable[[], bool],
    ) -> None:
        self.cache_dir = cache_dir
        self.on_toggle_vis = on_toggle_vis
        self.on_toggle_pin = on_toggle_pin
        self.on_reset_pos = on_reset_pos
        self.on_open_cfg = on_open_cfg
        self.is_pill_visible_fn = is_pill_visible_fn

        self.active = False
        self.hwnd: int = 0
        self.hicons: dict[str, int] = {}
        self.current_level = "green"
        self.current_tip = "AGY 媒体护盾（左键显隐浮条）"
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._stopped = False
        self._wndproc_ref: Any = None
        self._thread: threading.Thread | None = None
        self._nid_cls: Any = None

    def start(self) -> bool:
        if os.name != "nt":
            return False
        self._thread = threading.Thread(target=self._run_loop, name="agy-tray-thread", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.5)
        return self.active

    def _setup_winapi(self):
        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32
        kernel32 = ctypes.windll.kernel32

        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON),
            ]

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("hWnd", wintypes.HWND),
                ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT),
                ("hIcon", wintypes.HICON),
                ("szTip", wintypes.WCHAR * 128),
                ("dwState", wintypes.DWORD),
                ("dwStateMask", wintypes.DWORD),
                ("szInfo", wintypes.WCHAR * 256),
                ("uVersion", wintypes.UINT),
                ("szInfoTitle", wintypes.WCHAR * 64),
                ("dwInfoFlags", wintypes.DWORD),
            ]

        class POINT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
        user32.RegisterClassExW.restype = wintypes.ATOM
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.DestroyIcon.argtypes = [wintypes.HICON]
        user32.DestroyIcon.restype = wintypes.BOOL
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        user32.CreatePopupMenu.argtypes = []
        user32.CreatePopupMenu.restype = wintypes.HMENU
        user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
        user32.AppendMenuW.restype = wintypes.BOOL
        user32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, ctypes.c_void_p]
        user32.TrackPopupMenu.restype = wintypes.BOOL
        user32.DestroyMenu.argtypes = [wintypes.HMENU]
        user32.DestroyMenu.restype = wintypes.BOOL
        user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
        user32.GetCursorPos.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = wintypes.BOOL
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.TranslateMessage.restype = wintypes.BOOL
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.restype = LRESULT
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterWindowMessageW.restype = wintypes.UINT
        shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
        shell32.Shell_NotifyIconW.restype = wintypes.BOOL
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE

        return user32, shell32, kernel32, WNDPROC, WNDCLASSEXW, NOTIFYICONDATAW, POINT

    def _run_loop(self) -> None:
        try:
            user32, shell32, kernel32, WNDPROC, WNDCLASSEXW, NOTIFYICONDATAW, POINT = self._setup_winapi()
            self._nid_cls = NOTIFYICONDATAW
            hinst = kernel32.GetModuleHandleW(None)
            cls_name = f"AgyMediaGuardTray_{os.getpid()}_{id(self)}"
            wm_taskbar_created = int(user32.RegisterWindowMessageW("TaskbarCreated") or 0)

            icon_paths = ensure_tray_icons(self.cache_dir)
            for lv, p in icon_paths.items():
                hi = user32.LoadImageW(None, str(p), self.IMAGE_ICON, 0, 0, self.LR_LOADFROMFILE | self.LR_DEFAULTSIZE)
                if hi:
                    self.hicons[lv] = int(hi)

            def add_icon(target_hwnd: int) -> bool:
                nid = NOTIFYICONDATAW()
                nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
                nid.hWnd = target_hwnd
                nid.uID = 1
                nid.uFlags = self.NIF_MESSAGE | self.NIF_ICON | self.NIF_TIP
                nid.uCallbackMessage = self.WM_TRAY
                nid.hIcon = self.hicons.get(self.current_level) or next(iter(self.hicons.values()), 0)
                nid.szTip = self.current_tip[:127]
                return bool(shell32.Shell_NotifyIconW(self.NIM_ADD, ctypes.byref(nid)))

            def wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
                if wm_taskbar_created and msg == wm_taskbar_created:
                    self.active = add_icon(hwnd)
                    return 0
                if msg == self.WM_TRAY:
                    ev = lparam & 0xFFFF
                    if ev in (self.WM_LBUTTONUP, self.WM_LBUTTONDBLCLK):
                        try:
                            self.on_toggle_vis()
                        except Exception:
                            pass
                        return 0
                    if ev == self.WM_RBUTTONUP:
                        try:
                            hmenu = user32.CreatePopupMenu()
                            vis_label = "隐藏浮条到托盘" if self.is_pill_visible_fn() else "显示桌面浮条"
                            user32.AppendMenuW(hmenu, self.MF_STRING, self.CMD_TOGGLE_VIS, vis_label)
                            user32.AppendMenuW(hmenu, self.MF_STRING, self.CMD_TOGGLE_PIN, "展开 / 钉住监控面板")
                            user32.AppendMenuW(hmenu, self.MF_SEPARATOR, 0, None)
                            user32.AppendMenuW(hmenu, self.MF_STRING, self.CMD_RESET_POS, "重置浮条到屏幕顶部")
                            user32.AppendMenuW(hmenu, self.MF_STRING, self.CMD_OPEN_CFG, "打开配置文件 (config.json)")
                            pt = POINT()
                            user32.GetCursorPos(ctypes.byref(pt))
                            user32.SetForegroundWindow(hwnd)
                            user32.TrackPopupMenu(hmenu, self.TPM_LEFTALIGN | self.TPM_RIGHTBUTTON, pt.x, pt.y, 0, hwnd, None)
                            user32.PostMessageW(hwnd, self.WM_NULL, 0, 0)
                            user32.DestroyMenu(hmenu)
                        except Exception:
                            pass
                        return 0
                elif msg == self.WM_COMMAND:
                    cmd_id = wparam & 0xFFFF
                    if cmd_id == self.CMD_TOGGLE_VIS:
                        self.on_toggle_vis()
                    elif cmd_id == self.CMD_TOGGLE_PIN:
                        self.on_toggle_pin()
                    elif cmd_id == self.CMD_RESET_POS:
                        self.on_reset_pos()
                    elif cmd_id == self.CMD_OPEN_CFG:
                        self.on_open_cfg()
                    return 0
                elif msg == self.WM_CLOSE:
                    user32.DestroyWindow(hwnd)
                    return 0
                elif msg == self.WM_DESTROY:
                    user32.PostQuitMessage(0)
                    return 0
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

            self._wndproc_ref = WNDPROC(wndproc)
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = self._wndproc_ref
            wc.hInstance = hinst
            wc.lpszClassName = cls_name
            user32.RegisterClassExW(ctypes.byref(wc))

            hwnd = user32.CreateWindowExW(0, cls_name, "AGY 媒体护盾托盘", 0, 0, 0, 0, 0, None, None, hinst, None)
            if not hwnd:
                self._ready.set()
                return
            self.hwnd = int(hwnd)
            self.active = add_icon(self.hwnd)
            self._ready.set()

            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            self._ready.set()
        finally:
            self._cleanup_native()

    def update(self, level: str, tip: str) -> None:
        if os.name != "nt" or not self.active or not self.hwnd or not self._nid_cls:
            return
        with self._lock:
            if level == self.current_level and tip == self.current_tip:
                return
            self.current_level = level
            self.current_tip = tip
            try:
                nid = self._nid_cls()
                nid.cbSize = ctypes.sizeof(self._nid_cls)
                nid.hWnd = self.hwnd
                nid.uID = 1
                nid.uFlags = self.NIF_ICON | self.NIF_TIP
                nid.hIcon = self.hicons.get(level) or next(iter(self.hicons.values()), 0)
                nid.szTip = tip[:127]
                ctypes.windll.shell32.Shell_NotifyIconW(self.NIM_MODIFY, ctypes.byref(nid))
            except Exception:
                pass

    def _cleanup_native(self) -> None:
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            self.active = False
            if self.hwnd and self._nid_cls:
                try:
                    nid = self._nid_cls()
                    nid.cbSize = ctypes.sizeof(self._nid_cls)
                    nid.hWnd = self.hwnd
                    nid.uID = 1
                    ctypes.windll.shell32.Shell_NotifyIconW(self.NIM_DELETE, ctypes.byref(nid))
                except Exception:
                    pass
            for hi in list(self.hicons.values()):
                try:
                    ctypes.windll.user32.DestroyIcon(hi)
                except Exception:
                    pass
            self.hicons.clear()

    def stop(self) -> None:
        self._cleanup_native()
        if os.name == "nt" and self.hwnd:
            try:
                ctypes.windll.user32.PostMessageW(self.hwnd, self.WM_CLOSE, 0, 0)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)


def read_snapshot(cache_dir: Path, cfg: dict[str, Any], selected_cid: str = "") -> dict[str, Any]:
    live_path = cache_dir / "live_status.json"
    live: dict[str, Any] = {
        "active_conversation_id": "",
        "stats": {
            "checks": 0,
            "images_compressed": 0,
            "bytes_saved": 0,
            "videos_blocked": 0,
            "yellow_alerts": 0,
            "red_stops": 0,
        },
        "conversations": {},
    }
    try:
        if live_path.is_file():
            loaded = json.loads(live_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                live.update(loaded)
    except Exception:
        pass

    convs_map = live.get("conversations") if isinstance(live.get("conversations"), dict) else {}
    conv_list = sorted(
        convs_map.values(),
        key=lambda c: str(c.get("updated_at", "")),
        reverse=True,
    )

    yellow_mb = float(cfg.get("yellow_mb", 14.0))
    red_mb = float(cfg.get("red_mb", 20.0))

    selected: dict[str, Any]
    if selected_cid and selected_cid in convs_map:
        selected = convs_map[selected_cid]
    elif live.get("active_conversation_id") and live["active_conversation_id"] in convs_map:
        selected = convs_map[live["active_conversation_id"]]
    elif conv_list:
        selected = conv_list[0]
    else:
        selected = {
            "conversationId": "",
            "level": "green",
            "model": "待命",
            "raw_bytes": 0,
            "wire_bytes": 0,
            "yellow_mb": yellow_mb,
            "red_mb": red_mb,
            "media_count": 0,
            "top_items": [],
            "last_elapsed_ms": None,
            "last_summary": "媒体护盾已就位，发送消息自动刷新水位",
        }

    logs: list[dict[str, Any]] = []
    log_path = cache_dir / "guard.jsonl"
    if log_path.is_file():
        try:
            lines = [l for l in log_path.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
            for line in reversed(lines[-40:]):
                try:
                    logs.append(json.loads(line))
                except Exception:
                    pass
        except Exception:
            pass

    latest_handoff: dict[str, Any] | None = None
    h_dir = cache_dir / "handoffs"
    if h_dir.is_dir():
        try:
            mds = sorted(h_dir.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
            if mds:
                hp = mds[0]
                text = hp.read_text(encoding="utf-8", errors="replace")
                m = re.search(r"```text\s*(.*?)\s*```", text, re.DOTALL)
                prompt = m.group(1).strip() if m else f"请先读取交接卡 {hp}，接手上一个对话的进度。"
                latest_handoff = {
                    "name": hp.name,
                    "path": str(hp),
                    "relay_prompt": prompt,
                }
        except Exception:
            pass
    if not latest_handoff and selected.get("latest_relay_prompt"):
        latest_handoff = {
            "name": Path(str(selected.get("latest_handoff_path") or "handoff.md")).name,
            "path": str(selected.get("latest_handoff_path") or ""),
            "relay_prompt": str(selected["latest_relay_prompt"]),
        }

    return {
        "selected": selected,
        "conversations": conv_list,
        "stats": live.get("stats") or {},
        "logs": logs,
        "latest_handoff": latest_handoff,
        "yellow_mb": float(selected.get("yellow_mb") or yellow_mb),
        "red_mb": float(selected.get("red_mb") or red_mb),
    }


class MediaGuardFloatingPill:
    def __init__(
        self,
        parent_pid: int = 0,
        cache_dir: Path | None = None,
        lock_path: Path | None = None,
        initial_conv_id: str = "",
        initial_expanded: bool = False,
        disable_parent_check: bool = False,
        enable_tray: bool = True,
        pos_override: tuple[int, int] | None = None,
    ) -> None:
        self.parent_pid = parent_pid
        self.cache_dir = cache_dir or get_cache_dir()
        self.lock_path = lock_path
        self.selected_cid = initial_conv_id
        self.disable_parent_check = disable_parent_check

        self.pinned = False
        self.expanded = False
        self.hidden_to_tray = False
        self.shutting_down = False
        self.phase = 0.0
        self.drag_moved = False
        self.drag_start_x = 0
        self.drag_start_y = 0
        self.win_start_x = 0
        self.win_start_y = 0
        self.hover_enter_job: str | None = None
        self.hover_leave_job: str | None = None
        self.toast_job: str | None = None

        self.cfg = load_config()
        self.snap = read_snapshot(self.cache_dir, self.cfg, self.selected_cid)

        # Track red-alert edge transitions for one-shot auto-wakeup while hidden
        self.last_red_stops = int((self.snap.get("stats") or {}).get("red_stops", 0))
        self.last_level = self._current_level(self.snap)
        self.last_control_seq = self._read_control_seq()

        self.root = tk.Tk()
        self.root.title("AGY 媒体护盾浮条")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=TRANSPARENT_KEY)
        try:
            self.root.attributes("-transparentcolor", TRANSPARENT_KEY)
        except Exception:
            self.root.configure(bg=BG_PILL)

        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        if pos_override is not None:
            px, py = pos_override
        else:
            px, py = self._load_saved_pos(sw, sh)
        self.pill_x = max(8, min(sw - PILL_W - 8, px))
        self.pill_y = max(4, min(sh - PILL_H - 8, py))
        self.root.geometry(f"{PILL_W}x{PILL_H}+{self.pill_x}+{self.pill_y}")

        # Build Pill Canvas (NO 'x' button on pill body — prevents accidental close on drag!)
        self.pill_canvas = tk.Canvas(
            self.root,
            width=PILL_W,
            height=PILL_H,
            bg=TRANSPARENT_KEY,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
        )
        self.pill_canvas.pack(fill="both", expand=True)

        self.pill_canvas.bind("<ButtonPress-1>", self._on_pill_press)
        self.pill_canvas.bind("<B1-Motion>", self._on_pill_drag)
        self.pill_canvas.bind("<ButtonRelease-1>", self._on_pill_release)
        self.pill_canvas.bind("<Button-3>", self._on_right_click)
        self.pill_canvas.bind("<Enter>", self._on_pointer_enter)

        # Build Hover-Expanded Panel Toplevel
        self.panel = tk.Toplevel(self.root)
        self.panel.withdraw()
        self.panel.overrideredirect(True)
        self.panel.attributes("-topmost", True)
        self.panel.configure(bg=BORDER_SUBTLE)
        self._build_panel_ui()
        self.panel.bind("<Enter>", self._on_pointer_enter)

        # Right-click menu
        self.menu = tk.Menu(self.root, tearoff=0, bg=BG_CARD, fg=FG_PRIMARY, activebackground=COL_ACCENT_BTN, activeforeground="#ffffff")
        self.menu.add_command(label="展开 / 钉住监控面板", command=self.toggle_pin)
        self.menu.add_command(label="隐藏浮条到右下角托盘", command=self.hide_to_tray)
        self.menu.add_separator()
        self.menu.add_command(label="重置到屏幕顶部默认位置", command=self.reset_position)
        self.menu.add_command(label="打开配置文件 (config.json)", command=self.open_config_file)

        # Start pure Win32 system tray icon
        self.tray: Win32TrayIcon | None = None
        if enable_tray and os.name == "nt":
            self.tray = Win32TrayIcon(
                cache_dir=self.cache_dir,
                on_toggle_vis=lambda: self._dispatch_ui(self.toggle_visibility),
                on_toggle_pin=lambda: self._dispatch_ui(self.show_and_pin),
                on_reset_pos=lambda: self._dispatch_ui(self.reset_position),
                on_open_cfg=lambda: self._dispatch_ui(self.open_config_file),
                is_pill_visible_fn=lambda: not self.hidden_to_tray,
            )
            self.tray.start()
            atexit.register(self.tray.stop)

        self._render_pill()
        self._render_panel()
        self._sync_tray()

        # Force visible & topmost above any maximized window on Windows
        self.root.deiconify()
        self.root.attributes("-topmost", True)
        self.root.lift()
        self.root.update_idletasks()
        self.root.update()
        self._write_runtime_telemetry()

        if initial_expanded:
            self.pinned = True
            self._update_pin_btn()
            self._show_panel()

        # Periodic loops (tracked per loop name so shutdown cancels cleanly without Tcl warnings)
        self._loop_jobs: dict[str, str] = {}
        self._schedule_loop(180, self._anim_tick)
        self._schedule_loop(220, self._hover_poll_tick)
        self._schedule_loop(300, self._control_poll_tick)
        self._schedule_loop(1200, self._data_refresh_tick)
        self._schedule_loop(1500, self._lifecycle_watchdog_tick)

    def _schedule_loop(self, delay_ms: int, fn: Callable[[], None]) -> None:
        if self.shutting_down:
            return
        try:
            self._loop_jobs[fn.__name__] = self.root.after(delay_ms, fn)
        except Exception:
            pass

    def _dispatch_ui(self, fn: Callable[[], None]) -> None:
        if self.shutting_down:
            return
        try:
            self.root.after(0, fn)
        except Exception:
            pass

    def _current_level(self, snap: dict[str, Any]) -> str:
        sel = snap.get("selected") or {}
        red_mb = max(1.0, float(snap.get("red_mb", 20.0)))
        yellow_mb = float(snap.get("yellow_mb", 14.0))
        wire_mb = float(sel.get("wire_bytes", 0)) / MB
        return str(sel.get("level") or ("red" if wire_mb >= red_mb else ("yellow" if wire_mb >= yellow_mb else "green")))

    def _control_file(self) -> Path:
        return self.cache_dir / "pill_control.json"

    def _read_control_seq(self) -> int:
        p = self._control_file()
        try:
            if p.is_file():
                return int(json.loads(p.read_text(encoding="utf-8")).get("seq", 0))
        except Exception:
            pass
        return 0

    def _pos_file(self) -> Path:
        return self.cache_dir / "pill_pos.json"

    def _load_saved_pos(self, sw: int, sh: int) -> tuple[int, int]:
        default_x = max(20, sw - PILL_W - 260)
        default_y = 6
        p = self._pos_file()
        try:
            if p.is_file():
                d = json.loads(p.read_text(encoding="utf-8"))
                return int(d.get("x", default_x)), int(d.get("y", default_y))
        except Exception:
            pass
        return default_x, default_y

    def _write_runtime_telemetry(self) -> None:
        try:
            hwnd = 0
            visible = False
            rect = [self.pill_x, self.pill_y, self.pill_x + PILL_W, self.pill_y + PILL_H]
            if os.name == "nt":
                user32 = ctypes.windll.user32
                hwnd = int(user32.GetParent(self.root.winfo_id()) or self.root.winfo_id())
                visible = bool(user32.IsWindowVisible(hwnd)) and not self.hidden_to_tray
                class RECT(ctypes.Structure):
                    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]
                rc = RECT()
                if user32.GetWindowRect(hwnd, ctypes.byref(rc)):
                    rect = [int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)]
            else:
                visible = not self.hidden_to_tray
            info = {
                "pid": os.getpid(),
                "parent_pid": self.parent_pid,
                "hwnd": hwnd,
                "visible": visible,
                "hidden_to_tray": self.hidden_to_tray,
                "tray_active": bool(self.tray and self.tray.active),
                "level": self._current_level(self.snap),
                "rect": rect,
                "screen": [self.root.winfo_screenwidth(), self.root.winfo_screenheight()],
                "updated_at": datetime.now().isoformat(),
            }
            tmp = self.cache_dir / f"pill_runtime.{os.getpid()}.tmp"
            tmp.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.cache_dir / "pill_runtime.json")
        except Exception:
            pass

    def _save_pos(self) -> None:
        try:
            self._pos_file().write_text(json.dumps({"x": self.pill_x, "y": self.pill_y}), encoding="utf-8")
            self._write_runtime_telemetry()
        except Exception:
            pass

    def reset_position(self) -> None:
        sw = self.root.winfo_screenwidth()
        self.pill_x = max(20, sw - PILL_W - 260)
        self.pill_y = 6
        self.root.geometry(f"{PILL_W}x{PILL_H}+{self.pill_x}+{self.pill_y}")
        if self.hidden_to_tray:
            self.show_pill()
        self._save_pos()
        if self.expanded:
            self._reposition_panel()

    def _on_pill_press(self, event: tk.Event) -> None:
        self.drag_moved = False
        self.drag_start_x = event.x_root
        self.drag_start_y = event.y_root
        self.win_start_x = self.pill_x
        self.win_start_y = self.pill_y

    def _on_pill_drag(self, event: tk.Event) -> None:
        dx = event.x_root - self.drag_start_x
        dy = event.y_root - self.drag_start_y
        if abs(dx) > 4 or abs(dy) > 4:
            self.drag_moved = True
        if not self.drag_moved:
            return
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self.pill_x = max(4, min(sw - PILL_W - 4, self.win_start_x + dx))
        self.pill_y = max(2, min(sh - PILL_H - 4, self.win_start_y + dy))
        self.root.geometry(f"{PILL_W}x{PILL_H}+{self.pill_x}+{self.pill_y}")
        if self.expanded:
            self._reposition_panel()

    def _on_pill_release(self, _event: tk.Event) -> None:
        if self.drag_moved:
            self._save_pos()
        else:
            self.toggle_pin()

    def _on_right_click(self, event: tk.Event) -> None:
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    def _on_pointer_enter(self, _event: tk.Event | None = None) -> None:
        if self.hidden_to_tray:
            return
        if self.hover_leave_job:
            self.root.after_cancel(self.hover_leave_job)
            self.hover_leave_job = None
        if not self.expanded and not self.hover_enter_job:
            self.hover_enter_job = self.root.after(150, self._expand_from_hover)

    def _expand_from_hover(self) -> None:
        self.hover_enter_job = None
        if not self.hidden_to_tray and self._pointer_in_widget_union(margin=12):
            self._show_panel()

    def _pointer_in_widget_union(self, margin: int = 12) -> bool:
        try:
            mx, my = self.root.winfo_pointerxy()
        except Exception:
            return False
        if (self.pill_x - margin <= mx <= self.pill_x + PILL_W + margin and
                self.pill_y - margin <= my <= self.pill_y + PILL_H + margin):
            return True
        if self.expanded:
            try:
                px = self.panel.winfo_x()
                py = self.panel.winfo_y()
                pw = self.panel.winfo_width()
                ph = self.panel.winfo_height()
                if px - margin <= mx <= px + pw + margin and py - margin <= my <= py + ph + margin:
                    return True
            except Exception:
                pass
        return False

    def _hover_poll_tick(self) -> None:
        if self.shutting_down:
            return
        if self.expanded and not self.pinned:
            if self._pointer_in_widget_union(margin=14):
                if self.hover_leave_job:
                    self.root.after_cancel(self.hover_leave_job)
                    self.hover_leave_job = None
            else:
                if not self.hover_leave_job:
                    self.hover_leave_job = self.root.after(320, self._collapse_if_outside)
        self._schedule_loop(180, self._hover_poll_tick)

    def _collapse_if_outside(self) -> None:
        self.hover_leave_job = None
        if not self.pinned and not self._pointer_in_widget_union(margin=14):
            self._hide_panel()

    def collapse_panel(self) -> None:
        """Expanded panel 'x' button: ONLY collapse the panel and unpin; NEVER close the pill."""
        self.pinned = False
        self._update_pin_btn()
        self._hide_panel()

    def hide_to_tray(self) -> None:
        """Hide both pill and panel to the system tray (recallable anytime without restarting AGY)."""
        self.pinned = False
        self._update_pin_btn()
        self._hide_panel()
        self.hidden_to_tray = True
        self.root.withdraw()
        self.root.update_idletasks()
        self._sync_tray()
        self._write_runtime_telemetry()

    def show_pill(self) -> None:
        """Restore floating pill from tray and bring topmost."""
        self.hidden_to_tray = False
        self.root.geometry(f"{PILL_W}x{PILL_H}+{self.pill_x}+{self.pill_y}")
        self.root.deiconify()
        self.root.attributes("-topmost", True)
        self.root.lift()
        self._render_pill()
        self.root.update_idletasks()
        self.root.update()
        self._sync_tray()
        self._write_runtime_telemetry()

    def toggle_visibility(self) -> None:
        if self.hidden_to_tray:
            self.show_pill()
        else:
            self.hide_to_tray()

    def show_and_pin(self) -> None:
        if self.hidden_to_tray:
            self.show_pill()
        self.toggle_pin()

    def toggle_pin(self) -> None:
        if self.hidden_to_tray:
            self.show_pill()
        if self.pinned:
            self.pinned = False
            self._update_pin_btn()
            if not self._pointer_in_widget_union(margin=12):
                self._hide_panel()
        else:
            self.pinned = True
            self._update_pin_btn()
            self._show_panel()

    def _update_pin_btn(self) -> None:
        if self.pinned:
            self.btn_pin.configure(text="已钉住", bg="#1e3a5f", fg=COL_BLUE)
        else:
            self.btn_pin.configure(text="钉住", bg=BG_CARD_ALT, fg=FG_MUTED)

    def _reposition_panel(self) -> None:
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self.panel.update_idletasks()
        pw = PANEL_W
        ph = max(PANEL_H, self.panel.winfo_reqheight())
        px = max(8, min(sw - pw - 8, self.pill_x + PILL_W - pw))
        if self.pill_y + PILL_H + 6 + ph <= sh - 8:
            py = self.pill_y + PILL_H + 6
        else:
            py = max(8, self.pill_y - ph - 6)
        self.panel.geometry(f"{pw}x{ph}+{px}+{py}")

    def _show_panel(self) -> None:
        self.expanded = True
        self._render_panel()
        self._reposition_panel()
        self.panel.deiconify()
        self.panel.lift()
        self.root.lift()

    def _hide_panel(self) -> None:
        self.expanded = False
        self.panel.withdraw()

    def _build_panel_ui(self) -> None:
        outer = tk.Frame(self.panel, bg=BG_PANEL, padx=12, pady=10)
        outer.pack(fill="both", expand=True, padx=1, pady=1)

        # Header: title + status pill + [钉住] [隐藏] [×仅收起]
        hdr = tk.Frame(outer, bg=BG_PANEL)
        hdr.pack(fill="x", pady=(0, 8))

        tk.Label(hdr, text="媒体护盾", bg=BG_PANEL, fg=FG_PRIMARY, font=("Microsoft YaHei UI", 10, "bold")).pack(side="left")
        self.lbl_status_pill = tk.Label(
            hdr, text="绿灯 · 安全运行", bg=COL_GREEN_DIM, fg=COL_GREEN,
            font=("Microsoft YaHei UI", 8, "bold"), padx=7, pady=2,
        )
        self.lbl_status_pill.pack(side="left", padx=(8, 0))

        self.btn_close_panel = tk.Button(
            hdr, text="×", command=self.collapse_panel,
            bg=BG_CARD_ALT, fg=FG_MUTED, activeforeground="#ffffff", activebackground="#334155",
            bd=0, padx=6, pady=1, font=("Segoe UI", 9, "bold"), cursor="hand2",
        )
        self.btn_close_panel.pack(side="right", padx=(4, 0))

        self.btn_hide_tray = tk.Button(
            hdr, text="隐藏", command=self.hide_to_tray,
            bg=BG_CARD_ALT, fg=FG_MUTED, activeforeground=FG_PRIMARY, activebackground=BG_CARD,
            bd=0, padx=7, pady=2, font=("Microsoft YaHei UI", 8), cursor="hand2",
        )
        self.btn_hide_tray.pack(side="right", padx=(4, 0))

        self.btn_pin = tk.Button(
            hdr, text="钉住", command=self.toggle_pin,
            bg=BG_CARD_ALT, fg=FG_MUTED, activeforeground=FG_PRIMARY, activebackground=BG_CARD,
            bd=0, padx=7, pady=2, font=("Microsoft YaHei UI", 8), cursor="hand2",
        )
        self.btn_pin.pack(side="right")

        # Hero Card: Traffic-Light Tower + Animated Waterline Gauge
        hero = tk.Frame(outer, bg=BG_CARD, padx=10, pady=9, highlightbackground=BORDER_SUBTLE, highlightthickness=1)
        hero.pack(fill="x", pady=(0, 8))

        self.tower_canvas = tk.Canvas(hero, width=36, height=90, bg="#0b0f14", highlightthickness=1, highlightbackground="#252e3c")
        self.tower_canvas.pack(side="left", padx=(0, 10))

        right_col = tk.Frame(hero, bg=BG_CARD)
        right_col.pack(side="left", fill="both", expand=True)

        readout_row = tk.Frame(right_col, bg=BG_CARD)
        readout_row.pack(fill="x")
        self.lbl_wire_big = tk.Label(readout_row, text="0.00", bg=BG_CARD, fg=FG_PRIMARY, font=("Consolas", 18, "bold"))
        self.lbl_wire_big.pack(side="left")
        self.lbl_wire_cap = tk.Label(readout_row, text=" MB / 20 MB 传输", bg=BG_CARD, fg=FG_MUTED, font=("Microsoft YaHei UI", 8))
        self.lbl_wire_cap.pack(side="left", anchor="s", pady=(0, 3))
        self.lbl_latency = tk.Label(readout_row, text="-- ms", bg=BG_CARD, fg=FG_MUTED, font=("Consolas", 8))
        self.lbl_latency.pack(side="right", anchor="n")

        self.gauge_canvas = tk.Canvas(right_col, width=306, height=28, bg=BG_CARD, highlightthickness=0)
        self.gauge_canvas.pack(fill="x", pady=(4, 4))

        self.lbl_sub_metrics = tk.Label(
            right_col, text="原始 0.00 MB · 余量 20.00 MB · 待命",
            bg=BG_CARD, fg=FG_MUTED, font=("Microsoft YaHei UI", 8), anchor="w",
        )
        self.lbl_sub_metrics.pack(fill="x")

        # 4-Tile Stats Strip
        stats_row = tk.Frame(outer, bg=BG_PANEL)
        stats_row.pack(fill="x", pady=(0, 8))
        self.stat_vals: dict[str, tk.Label] = {}
        stat_specs = [
            ("checks", "累计巡检", FG_PRIMARY),
            ("saved", "压图省下", COL_GREEN),
            ("blocked", "硬拦视频", COL_YELLOW),
            ("red_stops", "红灯保命", COL_RED),
        ]
        for idx, (key, title, color) in enumerate(stat_specs):
            tile = tk.Frame(stats_row, bg=BG_CARD, padx=4, pady=6, highlightbackground=BORDER_SUBTLE, highlightthickness=1)
            tile.pack(side="left", fill="x", expand=True, padx=(0 if idx == 0 else 4, 0))
            tk.Label(tile, text=title, bg=BG_CARD, fg=FG_MUTED, font=("Microsoft YaHei UI", 7)).pack()
            lbl = tk.Label(tile, text="0", bg=BG_CARD, fg=color, font=("Consolas", 10, "bold"))
            lbl.pack()
            self.stat_vals[key] = lbl

        # Top Media Section
        media_box = tk.Frame(outer, bg=BG_CARD, padx=9, pady=7, highlightbackground=BORDER_SUBTLE, highlightthickness=1)
        media_box.pack(fill="x", pady=(0, 8))
        m_hdr = tk.Frame(media_box, bg=BG_CARD)
        m_hdr.pack(fill="x", pady=(0, 4))
        tk.Label(m_hdr, text="当前对话占用排行", bg=BG_CARD, fg=FG_PRIMARY, font=("Microsoft YaHei UI", 8, "bold")).pack(side="left")
        self.lbl_media_cnt = tk.Label(m_hdr, text="0 项", bg=BG_CARD, fg=FG_MUTED, font=("Consolas", 8))
        self.lbl_media_cnt.pack(side="right")
        self.media_rows_frame = tk.Frame(media_box, bg=BG_CARD)
        self.media_rows_frame.pack(fill="x")

        # Handoff Relay Section
        handoff_box = tk.Frame(outer, bg=BG_CARD, padx=9, pady=7, highlightbackground=BORDER_SUBTLE, highlightthickness=1)
        handoff_box.pack(fill="x", pady=(0, 8))
        h_hdr = tk.Frame(handoff_box, bg=BG_CARD)
        h_hdr.pack(fill="x", pady=(0, 4))
        tk.Label(h_hdr, text="零丢失交接传承", bg=BG_CARD, fg=FG_PRIMARY, font=("Microsoft YaHei UI", 8, "bold")).pack(side="left")
        self.lbl_handoff_meta = tk.Label(h_hdr, text="待命", bg=BG_CARD, fg=FG_MUTED, font=("Consolas", 7))
        self.lbl_handoff_meta.pack(side="right")
        self.lbl_handoff_text = tk.Label(
            handoff_box, text="撞红灯时自动秒出交接卡；平时说「帮我交接开新对话」即可生成。",
            bg=BG_CARD_ALT, fg=FG_MUTED, font=("Microsoft YaHei UI", 8),
            justify="left", anchor="w", wraplength=332, padx=8, pady=6,
        )
        self.lbl_handoff_text.pack(fill="x", pady=(0, 5))
        self.btn_copy_handoff = tk.Button(
            handoff_box, text="复制最新接力口令", command=self.copy_latest_handoff,
            bg=COL_ACCENT_BTN, fg="#ffffff", activebackground="#1d4ed8", activeforeground="#ffffff",
            bd=0, pady=4, font=("Microsoft YaHei UI", 8, "bold"), cursor="hand2",
        )
        self.btn_copy_handoff.pack(fill="x")

        # Live Event Log Stream
        log_box = tk.Frame(outer, bg=BG_CARD, padx=9, pady=7, highlightbackground=BORDER_SUBTLE, highlightthickness=1)
        log_box.pack(fill="x", pady=(0, 6))
        l_hdr = tk.Frame(log_box, bg=BG_CARD)
        l_hdr.pack(fill="x", pady=(0, 4))
        tk.Label(l_hdr, text="实时前台运行日志", bg=BG_CARD, fg=FG_PRIMARY, font=("Microsoft YaHei UI", 8, "bold")).pack(side="left")
        tk.Button(
            l_hdr, text="清空", command=self.clear_logs,
            bg=BG_CARD_ALT, fg=FG_MUTED, bd=0, padx=6, pady=1,
            font=("Microsoft YaHei UI", 7), cursor="hand2",
        ).pack(side="right")
        self.log_rows_frame = tk.Frame(log_box, bg=BG_CARD)
        self.log_rows_frame.pack(fill="x")

        # Footer Bar
        ftr = tk.Frame(outer, bg=BG_PANEL)
        ftr.pack(fill="x")
        self.lbl_toast = tk.Label(ftr, text="× 仅收起 · 隐藏后点托盘或侧边栏召回", bg=BG_PANEL, fg=FG_MUTED, font=("Microsoft YaHei UI", 7))
        self.lbl_toast.pack(side="left")
        tk.Button(
            ftr, text="改阈值", command=self.open_config_file,
            bg=BG_CARD_ALT, fg=FG_MUTED, bd=0, padx=7, pady=1,
            font=("Microsoft YaHei UI", 7), cursor="hand2",
        ).pack(side="right")

    def _level_colors(self, level: str) -> tuple[str, str, str]:
        if level == "red":
            return COL_RED, COL_RED_DIM, "红灯 · 已熔断叫停"
        if level == "yellow":
            return COL_YELLOW, COL_YELLOW_DIM, "黄灯 · 建议交接新开"
        return COL_GREEN, COL_GREEN_DIM, "绿灯 · 安全运行"

    def _sync_tray(self) -> None:
        if not self.tray or not self.tray.active:
            return
        sel = self.snap["selected"]
        red_mb = max(1.0, float(self.snap["red_mb"]))
        wire_mb = float(sel.get("wire_bytes", 0)) / MB
        level = self._current_level(self.snap)
        lv_cn = "红灯" if level == "red" else ("黄灯" if level == "yellow" else "绿灯")
        state_cn = "已隐藏·点此召回" if self.hidden_to_tray else "显示中·点此隐藏"
        tip = f"AGY 媒体护盾 · {lv_cn} {wire_mb:.2f}/{red_mb:g}M（{state_cn}）"
        self.tray.update(level, tip)

    def _render_pill(self) -> None:
        c = self.pill_canvas
        c.delete("all")

        sel = self.snap["selected"]
        stats = self.snap["stats"]
        red_mb = max(1.0, float(self.snap["red_mb"]))
        yellow_mb = float(self.snap["yellow_mb"])
        wire_mb = float(sel.get("wire_bytes", 0)) / MB
        level = self._current_level(self.snap)
        accent, _dim, _label = self._level_colors(level)

        border_col = COL_RED if level == "red" else (COL_YELLOW if level == "yellow" else BORDER_SUBTLE)
        draw_rounded_rect(c, 1, 1, PILL_W - 1, PILL_H - 1, 17, fill=BG_PILL, outline=border_col, width=1.2)

        # Animated breathing / pulsing lamp dot
        speed = 2.6 if level == "red" else (1.7 if level == "yellow" else 0.9)
        pulse = 0.5 + 0.5 * math.sin(self.phase * speed)
        cx, cy = 18, PILL_H / 2.0
        halo_r = 7.0 + pulse * 3.5
        halo_col = blend_hex(BG_PILL, accent, 0.22 + pulse * 0.28)
        c.create_oval(cx - halo_r, cy - halo_r, cx + halo_r, cy + halo_r, fill=halo_col, outline="")
        core_r = 4.6 + pulse * 0.7
        c.create_oval(cx - core_r, cy - core_r, cx + core_r, cy + core_r, fill=accent, outline="")

        # Wire MB readout
        c.create_text(
            33, cy, anchor="w",
            text=f"{wire_mb:.2f}/{red_mb:g}M",
            fill=accent if level != "green" else FG_PRIMARY,
            font=("Consolas", 9, "bold"),
        )

        # Divider 1
        c.create_line(118, 10, 118, PILL_H - 10, fill="#2d3748")

        # Mini progress bar with 14M yellow tick
        bx1, by1, bx2, by2 = 126, 13, 192, PILL_H - 13
        draw_rounded_rect(c, bx1, by1, bx2, by2, 4, fill="#222b38", outline="")
        ratio = max(0.0, min(1.0, wire_mb / red_mb))
        fill_w = max(0.0, (bx2 - bx1) * ratio)
        if fill_w >= 4:
            draw_rounded_rect(c, bx1, by1, bx1 + fill_w, by2, 4, fill=accent, outline="")
        elif fill_w > 0:
            c.create_rectangle(bx1, by1 + 1, bx1 + max(2, fill_w), by2 - 1, fill=accent, outline="")
        ym_x = bx1 + (bx2 - bx1) * max(0.1, min(0.95, yellow_mb / red_mb))
        c.create_line(ym_x, by1 - 1, ym_x, by2 + 1, fill=COL_YELLOW, width=1.5)

        # Divider 2
        c.create_line(200, 10, 200, PILL_H - 10, fill="#2d3748")

        # Compact right badge (clean trailing padding, NO accidental 'x')
        saved_mb = float(stats.get("bytes_saved", 0)) / MB
        blocked = int(stats.get("videos_blocked", 0))
        if level == "red":
            badge_txt, badge_col = "红灯叫停", COL_RED
        elif level == "yellow":
            badge_txt, badge_col = "建议交接", COL_YELLOW
        elif saved_mb >= 0.05:
            badge_txt, badge_col = f"省{saved_mb:.1f}M", COL_GREEN
        elif blocked > 0:
            badge_txt, badge_col = f"拦视频 {blocked}", COL_YELLOW
        else:
            checks = int(stats.get("checks", 0))
            badge_txt, badge_col = f"巡检 {checks}", FG_MUTED

        c.create_text(210, cy, anchor="w", text=badge_txt, fill=badge_col, font=("Microsoft YaHei UI", 8, "bold"))

    def _render_tower_and_gauge(self) -> None:
        sel = self.snap["selected"]
        red_mb = max(1.0, float(self.snap["red_mb"]))
        yellow_mb = float(self.snap["yellow_mb"])
        wire_mb = float(sel.get("wire_bytes", 0)) / MB
        level = self._current_level(self.snap)
        accent, _dim, _ = self._level_colors(level)

        speed = 2.6 if level == "red" else (1.7 if level == "yellow" else 0.9)
        pulse = 0.5 + 0.5 * math.sin(self.phase * speed)

        tc = self.tower_canvas
        tc.delete("all")
        for lname, ly, lcol in [("red", 18, COL_RED), ("yellow", 45, COL_YELLOW), ("green", 72, COL_GREEN)]:
            if lname == level:
                hr = 10.5 + pulse * 3.0
                tc.create_oval(18 - hr, ly - hr, 18 + hr, ly + hr, fill=blend_hex("#0b0f14", lcol, 0.28 + pulse * 0.25), outline="")
                tc.create_oval(10, ly - 8, 26, ly + 8, fill=lcol, outline="#ffffff", width=0.5)
            else:
                tc.create_oval(10, ly - 8, 26, ly + 8, fill="#222832", outline="#2f3744")

        gc = self.gauge_canvas
        gc.delete("all")
        gw = max(240, gc.winfo_width() if gc.winfo_width() > 50 else 306)
        x1, y1, x2, y2 = 2, 3, gw - 2, 13
        draw_rounded_rect(gc, x1, y1, x2, y2, 5, fill="#222b38", outline=BORDER_SUBTLE)
        ratio = max(0.0, min(1.0, wire_mb / red_mb))
        fw = (x2 - x1) * ratio
        if fw >= 6:
            draw_rounded_rect(gc, x1, y1, x1 + fw, y2, 5, fill=accent, outline="")
            sweep_pos = ((self.phase * 18) % max(24.0, fw + 24.0)) - 12.0
            sx1 = max(x1 + 2, x1 + sweep_pos)
            sx2 = min(x1 + fw - 2, sx1 + 22)
            if sx2 > sx1:
                gc.create_rectangle(sx1, y1 + 2, sx2, y2 - 2, fill=blend_hex(accent, "#ffffff", 0.35), outline="")
        elif fw > 0:
            gc.create_rectangle(x1 + 1, y1 + 1, x1 + max(3, fw), y2 - 1, fill=accent, outline="")

        ym = x1 + (x2 - x1) * max(0.1, min(0.95, yellow_mb / red_mb))
        gc.create_line(ym, y1 - 2, ym, y2 + 2, fill=COL_YELLOW, width=2)
        gc.create_text(x1, 22, anchor="w", text="0", fill=FG_MUTED, font=("Consolas", 7))
        gc.create_text(ym, 22, anchor="center", text=f"黄 {yellow_mb:g}M", fill=COL_YELLOW, font=("Microsoft YaHei UI", 7))
        gc.create_text(x2, 22, anchor="e", text=f"红 {red_mb:g}M", fill=COL_RED, font=("Microsoft YaHei UI", 7))

    def _render_panel(self) -> None:
        sel = self.snap["selected"]
        stats = self.snap["stats"]
        red_mb = max(1.0, float(self.snap["red_mb"]))
        wire_mb = float(sel.get("wire_bytes", 0)) / MB
        raw_mb = float(sel.get("raw_bytes", 0)) / MB
        remain_mb = max(0.0, red_mb - wire_mb)
        level = self._current_level(self.snap)
        accent, dim, pill_txt = self._level_colors(level)

        self.lbl_status_pill.configure(text=pill_txt, bg=dim, fg=accent)
        self.lbl_wire_big.configure(text=f"{wire_mb:.2f}", fg=accent if level != "green" else FG_PRIMARY)
        self.lbl_wire_cap.configure(text=f" MB / {red_mb:g} MB 传输")
        lat = sel.get("last_elapsed_ms")
        self.lbl_latency.configure(text=f"{lat} ms" if lat is not None else "实时")
        model_short = str(sel.get("model") or "待命")[:24]
        self.lbl_sub_metrics.configure(text=f"原始 {raw_mb:.2f} MB · 余量 {remain_mb:.2f} MB · {model_short}")

        self._render_tower_and_gauge()

        self.stat_vals["checks"].configure(text=str(int(stats.get("checks", 0))))
        self.stat_vals["saved"].configure(text=f"{float(stats.get('bytes_saved', 0)) / MB:.1f}M")
        self.stat_vals["blocked"].configure(text=str(int(stats.get("videos_blocked", 0))))
        self.stat_vals["red_stops"].configure(text=str(int(stats.get("red_stops", 0))))

        for w in self.media_rows_frame.winfo_children():
            w.destroy()
        top_items = (sel.get("top_items") or [])[:3]
        self.lbl_media_cnt.configure(text=f"{int(sel.get('media_count', len(top_items)))} 项")
        if not top_items:
            tk.Label(self.media_rows_frame, text="当前对话暂无大媒体记录（0 污染）", bg=BG_CARD, fg=FG_MUTED, font=("Microsoft YaHei UI", 8), anchor="w").pack(fill="x")
        else:
            for it in top_items:
                row = tk.Frame(self.media_rows_frame, bg=BG_CARD_ALT, padx=6, pady=3)
                row.pack(fill="x", pady=1)
                is_up = "upload" in str(it.get("source", ""))
                tk.Label(
                    row, text="上传" if is_up else "读取",
                    bg=COL_YELLOW_DIM if is_up else "#16354d",
                    fg=COL_YELLOW if is_up else COL_BLUE,
                    font=("Microsoft YaHei UI", 7), padx=4,
                ).pack(side="left")
                name = str(it.get("name", ""))
                if len(name) > 22:
                    name = name[:19] + "…"
                tk.Label(row, text=name, bg=BG_CARD_ALT, fg=FG_PRIMARY, font=("Consolas", 8)).pack(side="left", padx=(6, 0))
                sz_txt = f"{float(it.get('raw_bytes', 0)) / MB:.1f}→{float(it.get('wire_bytes', 0)) / MB:.1f}M"
                tk.Label(row, text=sz_txt, bg=BG_CARD_ALT, fg=FG_MUTED, font=("Consolas", 8)).pack(side="right")

        ho = self.snap.get("latest_handoff")
        if ho:
            hname = str(ho["name"])
            if len(hname) > 26:
                hname = f"{hname[:14]}…{hname[-10:]}"
            self.lbl_handoff_meta.configure(text=hname)
            prompt = str(ho["relay_prompt"])
            preview = prompt if len(prompt) <= 130 else (prompt[:127] + "…")
            self.lbl_handoff_text.configure(text=preview, fg=FG_PRIMARY)
            self.btn_copy_handoff.configure(state="normal", bg=COL_ACCENT_BTN)
        else:
            self.lbl_handoff_meta.configure(text="待命")
            self.lbl_handoff_text.configure(text="撞红灯时自动秒出交接卡；平时说「帮我交接开新对话」即可生成。", fg=FG_MUTED)
            self.btn_copy_handoff.configure(state="disabled", bg="#263142")

        for w in self.log_rows_frame.winfo_children():
            w.destroy()
        logs = (self.snap.get("logs") or [])[:5]
        if not logs:
            tk.Label(self.log_rows_frame, text="暂无日志记录（下一轮对话自动写入）", bg=BG_CARD, fg=FG_MUTED, font=("Microsoft YaHei UI", 8), anchor="w").pack(fill="x")
        else:
            for log in logs:
                lv = str(log.get("level", "green"))
                lcol, ldim, _ = self._level_colors(lv)
                row = tk.Frame(self.log_rows_frame, bg=BG_CARD_ALT, padx=5, pady=3)
                row.pack(fill="x", pady=1)
                tk.Label(row, text=fmt_time_local(str(log.get("ts", ""))), bg=BG_CARD_ALT, fg=FG_MUTED, font=("Consolas", 7)).pack(side="left")
                tag = EVENT_LABELS.get(str(log.get("event", "")), str(log.get("event", "事件"))[:4])
                tk.Label(row, text=tag, bg=ldim, fg=lcol, font=("Microsoft YaHei UI", 7, "bold"), padx=4).pack(side="left", padx=(4, 5))
                summary = str(log.get("summary", ""))
                if len(summary) > 25:
                    summary = summary[:24] + "…"
                tk.Label(row, text=summary, bg=BG_CARD_ALT, fg=FG_PRIMARY, font=("Microsoft YaHei UI", 8), anchor="w").pack(side="left", fill="x", expand=True)
                ms = log.get("elapsed_ms")
                if ms is not None:
                    tk.Label(row, text=f"{ms}ms", bg=BG_CARD_ALT, fg=FG_MUTED, font=("Consolas", 7)).pack(side="right")

    def show_toast(self, msg: str) -> None:
        self.lbl_toast.configure(text=msg, fg=COL_GREEN)
        if self.toast_job:
            self.root.after_cancel(self.toast_job)
        self.toast_job = self.root.after(
            2400,
            lambda: self.lbl_toast.configure(text="× 仅收起 · 隐藏后点托盘或侧边栏召回", fg=FG_MUTED),
        )

    def copy_latest_handoff(self) -> None:
        ho = self.snap.get("latest_handoff")
        if not ho:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(ho["relay_prompt"])
        self.root.update()
        self.show_toast("已复制接力口令 ✓")

    def clear_logs(self) -> None:
        try:
            (self.cache_dir / "guard.jsonl").write_text("", encoding="utf-8")
            self.snap = read_snapshot(self.cache_dir, self.cfg, self.selected_cid)
            self._render_pill()
            self._render_panel()
            self.show_toast("前台日志已清空")
        except Exception:
            self.show_toast("清空日志失败")

    def open_config_file(self) -> None:
        cfg_p = get_config_path()
        ok, msg = launch_config_editor(cfg_p)
        if ok:
            self.collapse_panel()
        self.show_toast(msg)

    def shutdown(self) -> None:
        if self.shutting_down:
            return
        self.shutting_down = True
        for jid in list(getattr(self, "_loop_jobs", {}).values()):
            try:
                self.root.after_cancel(jid)
            except Exception:
                pass
        if hasattr(self, "_loop_jobs"):
            self._loop_jobs.clear()
        for jid in (self.hover_enter_job, self.hover_leave_job, self.toast_job):
            if jid:
                try:
                    self.root.after_cancel(jid)
                except Exception:
                    pass
        if self.tray:
            try:
                self.tray.stop()
            except Exception:
                pass
        if self.lock_path:
            release_single_instance_lock(self.lock_path)
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass

    def _anim_tick(self) -> None:
        if self.shutting_down:
            return
        if not self.hidden_to_tray:
            self.phase += 0.28
            self._render_pill()
            if self.expanded:
                self._render_tower_and_gauge()
        self._schedule_loop(180, self._anim_tick)

    def _control_poll_tick(self) -> None:
        """Poll .cache/pill_control.json for instant show/hide commands from AGY Sidecar."""
        if self.shutting_down:
            return
        p = self._control_file()
        try:
            if p.is_file():
                d = json.loads(p.read_text(encoding="utf-8"))
                seq = int(d.get("seq", 0))
                if seq > self.last_control_seq:
                    self.last_control_seq = seq
                    action = str(d.get("action") or "").lower()
                    if action == "show":
                        self.show_pill()
                    elif action == "hide":
                        self.hide_to_tray()
                    elif action == "toggle":
                        self.toggle_visibility()
                    elif action == "shutdown":
                        self.shutdown()
                        return
        except Exception:
            pass
        self._schedule_loop(300, self._control_poll_tick)

    def _data_refresh_tick(self) -> None:
        if self.shutting_down:
            return
        self.cfg = load_config()
        if not self.cfg.get("enable_floating_pill", True):
            self.shutdown()
            return
        self.snap = read_snapshot(self.cache_dir, self.cfg, self.selected_cid)

        cur_red_stops = int((self.snap.get("stats") or {}).get("red_stops", 0))
        cur_level = self._current_level(self.snap)
        is_new_red_event = (cur_red_stops > self.last_red_stops) or (cur_level == "red" and self.last_level != "red")
        self.last_red_stops = cur_red_stops
        self.last_level = cur_level

        # Auto-wakeup floating pill when a NEW 20 MB red stop occurs while hidden in tray
        if self.hidden_to_tray and is_new_red_event:
            self.show_pill()

        if not self.hidden_to_tray:
            self._render_pill()
            if self.expanded:
                self._render_panel()
        self._sync_tray()
        self._write_runtime_telemetry()
        self._schedule_loop(1200, self._data_refresh_tick)

    def _lifecycle_watchdog_tick(self) -> None:
        if self.shutting_down:
            return
        if not self.disable_parent_check and self.parent_pid > 0:
            if not is_pid_alive(self.parent_pid):
                self.shutdown()
                return
        self._schedule_loop(1500, self._lifecycle_watchdog_tick)

    def run(self) -> None:
        self.root.mainloop()


def find_windows_file_assoc(ext: str) -> str:
    """Return registered Windows executable path for ext (e.g. '.json'), or '' if unassociated."""
    if os.name != "nt" or not ext:
        return ""
    try:
        shlwapi = ctypes.windll.shlwapi
        shlwapi.AssocQueryStringW.argtypes = [
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        shlwapi.AssocQueryStringW.restype = ctypes.c_int32
        ASSOCSTR_EXECUTABLE = 2
        sz = ctypes.c_uint32(0)
        # First call gets required buffer length in wchar_t (S_FALSE == 1 when querying size)
        hr = shlwapi.AssocQueryStringW(0, ASSOCSTR_EXECUTABLE, str(ext), "open", None, ctypes.byref(sz))
        if sz.value <= 1 or hr not in (0, 1):
            return ""
        buf = ctypes.create_unicode_buffer(sz.value)
        hr2 = shlwapi.AssocQueryStringW(0, ASSOCSTR_EXECUTABLE, str(ext), "open", buf, ctypes.byref(sz))
        if hr2 != 0:
            return ""
        exe = buf.value.strip()
        low = exe.lower()
        if not exe or low.endswith(("openwith.exe", "rundll32.exe", "shell32.dll")):
            return ""
        return exe
    except Exception:
        return ""


def launch_config_editor(cfg_path: Path) -> tuple[bool, str]:
    """Open config.json visibly even when .json has no default Windows file association."""
    if not cfg_path.is_file():
        return False, f"未找到配置文件：{cfg_path.name}"
    try:
        if os.name == "nt":
            assoc_exe = find_windows_file_assoc(cfg_path.suffix)
            if assoc_exe and Path(assoc_exe).is_file():
                os.startfile(str(cfg_path))
                return True, "已打开 config.json"
            # Fallback to built-in Notepad so clicking '改阈值' ALWAYS opens a real editor
            subprocess.Popen(["notepad.exe", str(cfg_path)])
            return True, "已用记事本打开 config.json"
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-t", str(cfg_path)])
            return True, "已打开 config.json"
        subprocess.Popen(["xdg-open", str(cfg_path)])
        return True, "已打开 config.json"
    except Exception as exc:
        return False, f"打开失败：{exc}"


def _capture_hwnd_pil(hwnd: int, width: int, height: int):
    from PIL import Image

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", ctypes.c_uint32),
            ("biWidth", ctypes.c_int32),
            ("biHeight", ctypes.c_int32),
            ("biPlanes", ctypes.c_uint16),
            ("biBitCount", ctypes.c_uint16),
            ("biCompression", ctypes.c_uint32),
            ("biSizeImage", ctypes.c_uint32),
            ("biXPelsPerMeter", ctypes.c_int32),
            ("biYPelsPerMeter", ctypes.c_int32),
            ("biClrUsed", ctypes.c_uint32),
            ("biClrImportant", ctypes.c_uint32),
        ]

    w = max(1, int(width))
    h = max(1, int(height))
    hwnd_dc = user32.GetWindowDC(hwnd)
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, w, h)
    old_bmp = gdi32.SelectObject(mem_dc, bmp)
    try:
        PW_RENDERFULLCONTENT = 2
        if not user32.PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT):
            user32.PrintWindow(hwnd, mem_dc, 0)

        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0

        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(bmi), 0)
        return Image.frombuffer("RGB", (w, h), buf.raw, "raw", "BGRX", 0, 1).copy()
    finally:
        gdi32.SelectObject(mem_dc, old_bmp)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, hwnd_dc)


def main() -> None:
    force_utf8_stdio()
    parser = argparse.ArgumentParser(description="AGY Media Guard desktop floating pill + Win32 tray")
    parser.add_argument("--parent-pid", type=int, default=0, help="AGY sidecar parent PID to bind lifecycle")
    parser.add_argument("--cache-dir", default="", help="Optional cache directory override")
    parser.add_argument("--config", default="", help="Optional config.json override")
    parser.add_argument("--conv-id", default="", help="Optional conversation ID to display")
    parser.add_argument("--expanded", action="store_true", help="Start expanded and pinned")
    parser.add_argument("--no-tray", action="store_true", help="Disable Windows system tray icon")
    parser.add_argument("--pos", default="", help="Optional x,y window position override")
    parser.add_argument("--capture-out", default="", help="Capture real desktop screenshot to path and exit")
    parser.add_argument("--capture-delay-ms", type=int, default=450, help="Delay before capture in ms")
    args = parser.parse_args()

    if args.cache_dir:
        os.environ["AGY_MEDIA_GUARD_CACHE_DIR"] = args.cache_dir
    if args.config:
        os.environ["AGY_MEDIA_GUARD_CONFIG"] = args.config

    cache_dir = get_cache_dir()
    cfg = load_config()
    if not cfg.get("enable_floating_pill", True) and not args.capture_out:
        return

    lock_path = None if args.capture_out else (cache_dir / "pill.lock")
    if lock_path and not acquire_single_instance_lock(lock_path):
        return

    pos_override = None
    if args.pos and "," in args.pos:
        parts = args.pos.split(",")
        pos_override = (int(parts[0].strip()), int(parts[1].strip()))

    app = MediaGuardFloatingPill(
        parent_pid=args.parent_pid,
        cache_dir=cache_dir,
        lock_path=lock_path,
        initial_conv_id=args.conv_id,
        initial_expanded=args.expanded,
        disable_parent_check=bool(args.capture_out),
        enable_tray=(not args.no_tray and not args.capture_out),
        pos_override=pos_override,
    )

    capture_err: list[BaseException] = []
    if args.capture_out:
        out_path = Path(args.capture_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)

        def do_capture() -> None:
            try:
                from PIL import Image

                app.root.update_idletasks()
                app.root.update()
                root_hwnd = ctypes.windll.user32.GetParent(app.root.winfo_id()) or app.root.winfo_id()
                pill_rgb = _capture_hwnd_pil(root_hwnd, app.root.winfo_width(), app.root.winfo_height())
                pill_rgba = pill_rgb.convert("RGBA")
                px = pill_rgba.load()
                for yy in range(pill_rgba.height):
                    for xx in range(pill_rgba.width):
                        r, g, b, _ = px[xx, yy]
                        if r <= 3 and g <= 4 and b <= 5:
                            px[xx, yy] = (0, 0, 0, 0)

                if app.expanded:
                    app.panel.update_idletasks()
                    app.panel.update()
                    panel_hwnd = ctypes.windll.user32.GetParent(app.panel.winfo_id()) or app.panel.winfo_id()
                    panel_img = _capture_hwnd_pil(panel_hwnd, app.panel.winfo_width(), app.panel.winfo_height())

                    pad = 12
                    gap = 6
                    cw = max(pill_rgba.width, panel_img.width) + pad * 2
                    ch = pill_rgba.height + gap + panel_img.height + pad * 2
                    canvas_img = Image.new("RGB", (cw, ch), (13, 17, 23))
                    pill_x_off = cw - pad - pill_rgba.width
                    panel_x_off = cw - pad - panel_img.width
                    canvas_img.paste(pill_rgba, (pill_x_off, pad), pill_rgba)
                    canvas_img.paste(panel_img, (panel_x_off, pad + pill_rgba.height + gap))
                    canvas_img.save(out_path, format="PNG")
                else:
                    pad = 10
                    canvas_img = Image.new("RGB", (pill_rgba.width + pad * 2, pill_rgba.height + pad * 2), (13, 17, 23))
                    canvas_img.paste(pill_rgba, (pad, pad), pill_rgba)
                    canvas_img.save(out_path, format="PNG")
            except BaseException as exc:
                capture_err.append(exc)
            finally:
                app.shutdown()

        app.root.after(max(150, args.capture_delay_ms), do_capture)

    try:
        app.run()
    finally:
        if app.tray:
            app.tray.stop()
        if lock_path:
            release_single_instance_lock(lock_path)

    if args.capture_out and capture_err:
        raise capture_err[0]


if __name__ == "__main__":
    main()
