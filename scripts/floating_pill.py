#!/usr/bin/env python3
"""Independent topmost floating pill + hover-expanded dashboard for agy-media-guard.

100% standalone desktop window (Tkinter + Pillow/stdlib only):
- Never touches Antigravity.exe, DevToolsActivePort, or any host process.
- Reads only .cache/live_status.json, .cache/guard.jsonl, .cache/handoffs/, and config.json.
- Lifecycle is bound to its parent AGY Sidecar PID via Win32 OpenProcess watchdog:
  opens automatically when AGY starts the sidecar, and exits cleanly within ~1.5s
  whenever AGY closes or the plugin is disabled.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import re
import subprocess
import sys
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from typing import Any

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

from common import MB, PLUGIN_ROOT, force_utf8_stdio, get_cache_dir, get_config_path, load_config  # noqa: E402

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

PILL_W = 316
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
    """Ensure only one floating pill exists per cache directory."""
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

    # Logs (newest first)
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

    # Latest handoff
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
        pos_override: tuple[int, int] | None = None,
    ) -> None:
        self.parent_pid = parent_pid
        self.cache_dir = cache_dir or get_cache_dir()
        self.lock_path = lock_path
        self.selected_cid = initial_conv_id
        self.disable_parent_check = disable_parent_check

        self.pinned = False
        self.expanded = False
        self.phase = 0.0
        self.drag_moved = False
        self.drag_start_x = 0
        self.drag_start_y = 0
        self.win_start_x = 0
        self.win_start_y = 0
        self.hover_enter_job: str | None = None
        self.hover_leave_job: str | None = None
        self.toast_job: str | None = None
        self.closed_by_user = False

        self.cfg = load_config()
        self.snap = read_snapshot(self.cache_dir, self.cfg, self.selected_cid)

        self.root = tk.Tk()
        self.root.title("AGY 媒体护盾浮条")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=TRANSPARENT_KEY)
        try:
            self.root.attributes("-transparentcolor", TRANSPARENT_KEY)
        except Exception:
            self.root.configure(bg=BG_PILL)

        # Resolve initial screen placement (top-right area near AGY header bar)
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        if pos_override is not None:
            px, py = pos_override
        else:
            px, py = self._load_saved_pos(sw, sh)
        self.pill_x = max(8, min(sw - PILL_W - 8, px))
        self.pill_y = max(4, min(sh - PILL_H - 8, py))
        self.root.geometry(f"{PILL_W}x{PILL_H}+{self.pill_x}+{self.pill_y}")

        # Build Pill Canvas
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

        # Build Hover-Expanded Panel Toplevel (hidden initially)
        self.panel = tk.Toplevel(self.root)
        self.panel.withdraw()
        self.panel.overrideredirect(True)
        self.panel.attributes("-topmost", True)
        self.panel.configure(bg=BORDER_SUBTLE)
        self._build_panel_ui()
        self.panel.bind("<Enter>", self._on_pointer_enter)

        # Right-click context menu
        self.menu = tk.Menu(self.root, tearoff=0, bg=BG_CARD, fg=FG_PRIMARY, activebackground=COL_ACCENT_BTN, activeforeground="#ffffff")
        self.menu.add_command(label="展开 / 钉住监控面板", command=self.toggle_pin)
        self.menu.add_command(label="重置到屏幕顶部默认位置", command=self.reset_position)
        self.menu.add_command(label="打开配置文件 (config.json)", command=self.open_config_file)
        self.menu.add_separator()
        self.menu.add_command(label="关闭本次浮条（下次随 AGY 重开）", command=self.dismiss_by_user)

        self._render_pill()
        self._render_panel()

        # Force visible & topmost above any maximized window on Windows
        self.root.deiconify()
        self.root.attributes("-topmost", True)
        self.root.lift()
        self.root.update_idletasks()
        self.root.update()
        self._write_runtime_telemetry()

        if initial_expanded:
            self.pinned = True
            self._show_panel()

        # Periodic loops
        self.root.after(180, self._anim_tick)
        self.root.after(220, self._hover_poll_tick)
        self.root.after(1200, self._data_refresh_tick)
        self.root.after(1500, self._lifecycle_watchdog_tick)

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
        """Record live Win32 HWND visibility & coordinates for deterministic diagnostics."""
        try:
            hwnd = 0
            visible = False
            rect = [self.pill_x, self.pill_y, self.pill_x + PILL_W, self.pill_y + PILL_H]
            if os.name == "nt":
                user32 = ctypes.windll.user32
                hwnd = int(user32.GetParent(self.root.winfo_id()) or self.root.winfo_id())
                visible = bool(user32.IsWindowVisible(hwnd))
                class RECT(ctypes.Structure):
                    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]
                rc = RECT()
                if user32.GetWindowRect(hwnd, ctypes.byref(rc)):
                    rect = [int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)]
            info = {
                "pid": os.getpid(),
                "parent_pid": self.parent_pid,
                "hwnd": hwnd,
                "visible": visible,
                "rect": rect,
                "screen": [self.root.winfo_screenwidth(), self.root.winfo_screenheight()],
                "updated_at": datetime.now().isoformat(),
            }
            (self.cache_dir / "pill_runtime.json").write_text(
                json.dumps(info, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _save_pos(self) -> None:
        try:
            self._pos_file().write_text(
                json.dumps({"x": self.pill_x, "y": self.pill_y}),
                encoding="utf-8",
            )
            self._write_runtime_telemetry()
        except Exception:
            pass

    def reset_position(self) -> None:
        sw = self.root.winfo_screenwidth()
        self.pill_x = max(20, sw - PILL_W - 260)
        self.pill_y = 6
        self.root.geometry(f"{PILL_W}x{PILL_H}+{self.pill_x}+{self.pill_y}")
        self._save_pos()
        if self.expanded:
            self._reposition_panel()

    def _on_pill_press(self, event: tk.Event) -> None:
        # Click on right close "×" hitbox
        if event.x >= PILL_W - 26:
            self.dismiss_by_user()
            return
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

    def _on_pill_release(self, event: tk.Event) -> None:
        if self.drag_moved:
            self._save_pos()
        elif event.x < PILL_W - 26:
            # Click on pill body toggles pinned expanded panel
            self.toggle_pin()

    def _on_right_click(self, event: tk.Event) -> None:
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    def _on_pointer_enter(self, _event: tk.Event | None = None) -> None:
        if self.hover_leave_job:
            self.root.after_cancel(self.hover_leave_job)
            self.hover_leave_job = None
        if not self.expanded and not self.hover_enter_job:
            self.hover_enter_job = self.root.after(150, self._expand_from_hover)

    def _expand_from_hover(self) -> None:
        self.hover_enter_job = None
        if self._pointer_in_widget_union(margin=12):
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
        if self.expanded and not self.pinned:
            if self._pointer_in_widget_union(margin=14):
                if self.hover_leave_job:
                    self.root.after_cancel(self.hover_leave_job)
                    self.hover_leave_job = None
            else:
                if not self.hover_leave_job:
                    self.hover_leave_job = self.root.after(320, self._collapse_if_outside)
        self.root.after(180, self._hover_poll_tick)

    def _collapse_if_outside(self) -> None:
        self.hover_leave_job = None
        if not self.pinned and not self._pointer_in_widget_union(margin=14):
            self._hide_panel()

    def toggle_pin(self) -> None:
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

        # Header
        hdr = tk.Frame(outer, bg=BG_PANEL)
        hdr.pack(fill="x", pady=(0, 8))

        tk.Label(hdr, text="媒体护盾", bg=BG_PANEL, fg=FG_PRIMARY, font=("Microsoft YaHei UI", 10, "bold")).pack(side="left")
        self.lbl_status_pill = tk.Label(
            hdr, text="绿灯 · 安全运行", bg=COL_GREEN_DIM, fg=COL_GREEN,
            font=("Microsoft YaHei UI", 8, "bold"), padx=7, pady=2,
        )
        self.lbl_status_pill.pack(side="left", padx=(8, 0))

        self.btn_close_panel = tk.Button(
            hdr, text="×", command=self.dismiss_by_user,
            bg=BG_CARD_ALT, fg=FG_MUTED, activeforeground="#ffffff", activebackground="#dc2626",
            bd=0, padx=6, pady=1, font=("Segoe UI", 9, "bold"), cursor="hand2",
        )
        self.btn_close_panel.pack(side="right", padx=(4, 0))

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

        # Live Event Log Stream (latest 5 entries)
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
        self.lbl_toast = tk.Label(ftr, text="拖动浮条可换位置 · 右键菜单", bg=BG_PANEL, fg=FG_MUTED, font=("Microsoft YaHei UI", 7))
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

    def _render_pill(self) -> None:
        c = self.pill_canvas
        c.delete("all")

        sel = self.snap["selected"]
        stats = self.snap["stats"]
        red_mb = max(1.0, float(self.snap["red_mb"]))
        yellow_mb = float(self.snap["yellow_mb"])
        wire_mb = float(sel.get("wire_bytes", 0)) / MB
        level = str(sel.get("level") or ("red" if wire_mb >= red_mb else ("yellow" if wire_mb >= yellow_mb else "green")))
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

        # Mini animated progress bar
        bx1, by1, bx2, by2 = 126, 13, 190, PILL_H - 13
        draw_rounded_rect(c, bx1, by1, bx2, by2, 4, fill="#222b38", outline="")
        ratio = max(0.0, min(1.0, wire_mb / red_mb))
        fill_w = max(0.0, (bx2 - bx1) * ratio)
        if fill_w >= 4:
            draw_rounded_rect(c, bx1, by1, bx1 + fill_w, by2, 4, fill=accent, outline="")
        elif fill_w > 0:
            c.create_rectangle(bx1, by1 + 1, bx1 + max(2, fill_w), by2 - 1, fill=accent, outline="")
        # Yellow marker on mini gauge
        ym_x = bx1 + (bx2 - bx1) * max(0.1, min(0.95, yellow_mb / red_mb))
        c.create_line(ym_x, by1 - 1, ym_x, by2 + 1, fill=COL_YELLOW, width=1.5)

        # Divider 2
        c.create_line(198, 10, 198, PILL_H - 10, fill="#2d3748")

        # Compact right badge: saved MB / blocked / red stop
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

        c.create_text(206, cy, anchor="w", text=badge_txt, fill=badge_col, font=("Microsoft YaHei UI", 8, "bold"))

        # Subtle close "×" on far right
        c.create_text(PILL_W - 14, cy, anchor="center", text="×", fill="#64748b", font=("Segoe UI", 10))

    def _render_tower_and_gauge(self) -> None:
        sel = self.snap["selected"]
        red_mb = max(1.0, float(self.snap["red_mb"]))
        yellow_mb = float(self.snap["yellow_mb"])
        wire_mb = float(sel.get("wire_bytes", 0)) / MB
        level = str(sel.get("level") or ("red" if wire_mb >= red_mb else ("yellow" if wire_mb >= yellow_mb else "green")))
        accent, _dim, _ = self._level_colors(level)

        speed = 2.6 if level == "red" else (1.7 if level == "yellow" else 0.9)
        pulse = 0.5 + 0.5 * math.sin(self.phase * speed)

        # Traffic light tower
        tc = self.tower_canvas
        tc.delete("all")
        lamps = [
            ("red", 18, COL_RED),
            ("yellow", 45, COL_YELLOW),
            ("green", 72, COL_GREEN),
        ]
        for lname, ly, lcol in lamps:
            if lname == level:
                hr = 10.5 + pulse * 3.0
                tc.create_oval(18 - hr, ly - hr, 18 + hr, ly + hr, fill=blend_hex("#0b0f14", lcol, 0.28 + pulse * 0.25), outline="")
                tc.create_oval(10, ly - 8, 26, ly + 8, fill=lcol, outline="#ffffff", width=0.5)
            else:
                tc.create_oval(10, ly - 8, 26, ly + 8, fill="#222832", outline="#2f3744")

        # Wide animated waterline gauge
        gc = self.gauge_canvas
        gc.delete("all")
        gw = max(240, gc.winfo_width() if gc.winfo_width() > 50 else 306)
        x1, y1, x2, y2 = 2, 3, gw - 2, 13
        draw_rounded_rect(gc, x1, y1, x2, y2, 5, fill="#222b38", outline=BORDER_SUBTLE)
        ratio = max(0.0, min(1.0, wire_mb / red_mb))
        fw = (x2 - x1) * ratio
        if fw >= 6:
            draw_rounded_rect(gc, x1, y1, x1 + fw, y2, 5, fill=accent, outline="")
            # Subtle shimmer sweep along filled portion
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
        yellow_mb = float(self.snap["yellow_mb"])
        wire_mb = float(sel.get("wire_bytes", 0)) / MB
        raw_mb = float(sel.get("raw_bytes", 0)) / MB
        remain_mb = max(0.0, red_mb - wire_mb)
        level = str(sel.get("level") or ("red" if wire_mb >= red_mb else ("yellow" if wire_mb >= yellow_mb else "green")))
        accent, dim, pill_txt = self._level_colors(level)

        self.lbl_status_pill.configure(text=pill_txt, bg=dim, fg=accent)
        self.lbl_wire_big.configure(text=f"{wire_mb:.2f}", fg=accent if level != "green" else FG_PRIMARY)
        self.lbl_wire_cap.configure(text=f" MB / {red_mb:g} MB 传输")
        lat = sel.get("last_elapsed_ms")
        self.lbl_latency.configure(text=f"{lat} ms" if lat is not None else "实时")
        model_short = str(sel.get("model") or "待命")[:24]
        self.lbl_sub_metrics.configure(text=f"原始 {raw_mb:.2f} MB · 余量 {remain_mb:.2f} MB · {model_short}")

        self._render_tower_and_gauge()

        # Stats
        self.stat_vals["checks"].configure(text=str(int(stats.get("checks", 0))))
        self.stat_vals["saved"].configure(text=f"{float(stats.get('bytes_saved', 0)) / MB:.1f}M")
        self.stat_vals["blocked"].configure(text=str(int(stats.get("videos_blocked", 0))))
        self.stat_vals["red_stops"].configure(text=str(int(stats.get("red_stops", 0))))

        # Top media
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

        # Handoff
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

        # Logs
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
            lambda: self.lbl_toast.configure(text="拖动浮条可换位置 · 右键菜单", fg=FG_MUTED),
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
        try:
            if os.name == "nt":
                os.startfile(str(cfg_p))
            else:
                subprocess.Popen(["xdg-open", str(cfg_p)])
            self.show_toast("已打开 config.json")
        except Exception:
            self.show_toast(str(cfg_p))

    def dismiss_by_user(self) -> None:
        self.closed_by_user = True
        if self.parent_pid > 0:
            try:
                (self.cache_dir / "pill_dismissed.json").write_text(
                    json.dumps({"parent_pid": self.parent_pid, "ts": time.time()}),
                    encoding="utf-8",
                )
            except Exception:
                pass
        self.shutdown()

    def shutdown(self) -> None:
        if self.lock_path:
            release_single_instance_lock(self.lock_path)
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass

    def _anim_tick(self) -> None:
        self.phase += 0.28
        self._render_pill()
        if self.expanded:
            self._render_tower_and_gauge()
        self.root.after(180, self._anim_tick)

    def _data_refresh_tick(self) -> None:
        self.cfg = load_config()
        if not self.cfg.get("enable_floating_pill", True):
            self.shutdown()
            return
        self.snap = read_snapshot(self.cache_dir, self.cfg, self.selected_cid)
        self._render_pill()
        if self.expanded:
            self._render_panel()
        self.root.after(1200, self._data_refresh_tick)

    def _lifecycle_watchdog_tick(self) -> None:
        if not self.disable_parent_check and self.parent_pid > 0:
            if not is_pid_alive(self.parent_pid):
                self.shutdown()
                return
        self.root.after(1500, self._lifecycle_watchdog_tick)

    def run(self) -> None:
        self.root.mainloop()


def _capture_hwnd_pil(hwnd: int, width: int, height: int):
    """Capture a live Win32 window's exact rendered pixels via PrintWindow (no full-screen grab)."""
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
        ok = user32.PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT)
        if not ok:
            user32.PrintWindow(hwnd, mem_dc, 0)

        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h  # top-down DIB
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0  # BI_RGB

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
    parser = argparse.ArgumentParser(description="AGY Media Guard desktop floating pill")
    parser.add_argument("--parent-pid", type=int, default=0, help="AGY sidecar parent PID to bind lifecycle")
    parser.add_argument("--cache-dir", default="", help="Optional cache directory override")
    parser.add_argument("--config", default="", help="Optional config.json override")
    parser.add_argument("--conv-id", default="", help="Optional conversation ID to display")
    parser.add_argument("--expanded", action="store_true", help="Start expanded and pinned")
    parser.add_argument("--pos", default="", help="Optional x,y window position override")
    parser.add_argument("--capture-out", default="", help="Capture real desktop screenshot(s) to path and exit (for /prove-it)")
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
        pos_override=pos_override,
    )

    if args.capture_out:
        out_path = Path(args.capture_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        capture_err: list[BaseException] = []

        def do_capture() -> None:
            try:
                from PIL import Image

                app.root.update_idletasks()
                app.root.update()
                root_hwnd = ctypes.windll.user32.GetParent(app.root.winfo_id()) or app.root.winfo_id()
                pill_rgb = _capture_hwnd_pil(root_hwnd, app.root.winfo_width(), app.root.winfo_height())
                # Mirror Windows DWM transparentcolor (#010203) key-out for crisp rounded pill corners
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
        if lock_path:
            release_single_instance_lock(lock_path)

    if args.capture_out and capture_err:
        raise capture_err[0]


if __name__ == "__main__":
    main()
