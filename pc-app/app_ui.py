"""
AoE3 Assistant — System Tray Companion, Native AoE3-Themed Overlay & Optional Mini-Bar
(pc-app/app_ui.py) - v2.0.2

Features:
- Silent Windows System Tray App (sits cleanly near NVIDIA / Lively in the taskbar corner;
  NO popup window blocking your desktop on launch or Windows startup).
- Native Definitive-Edition Style In-Game Resource Rate Overlay (native_overlay.py):
  * Appears automatically beside AoE3's own Food, Wood, Coin, Export (Asian civs), and XP
    numbers ONLY while in an active match and AoE3 is focused (auto-hides on Alt+Tab/menu).
  * Adapts width/format/font automatically across 1, 2, 3, 4, 5, 6+ digit resource numbers
    so it NEVER overlaps digits or panel borders.
  * Click ANY in-game `(+X.X/s)` label to toggle Per-Second (/s) <-> Per-Minute (/m)
    without stealing focus from AoE3.
- Global Hotkey Toggle: F12 (or Ctrl+Shift+A) or left-click tray icon.
- Comprehensive Rotating Diagnostic Logs (%LOCALAPPDATA%\\AoE3Assistant\\logs\\) +
  1-click "Export Diagnostic Report" & "Open Logs Folder" in tray menu.
- 100% Silent (zero voice/TTS).
- Single-instance Win32 mutex prevents duplicate competing background instances.
- Per-Monitor DPI v2 awareness ensures exact 1:1 pixel alignment at 100%/125%/150%/200% scaling.
- Built-in auto-updater checking GitHub Releases & local /api/version.
"""

import ctypes
from ctypes import wintypes
import json
import os
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox
from typing import Any, Dict, Optional
import urllib.error
import urllib.request
import winreg


def _enable_dpi_awareness() -> None:
    """Enable Per-Monitor V2 DPI awareness so Win32 coordinates match physical pixels 1:1."""
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


_enable_dpi_awareness()

APP_VERSION = "2.0.2"
APP_NAME = "AoE3 Assistant"
REG_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
REG_RUN_VALUE = "AoE3Assistant"
SINGLE_INSTANCE_MUTEX = "Local\\AoE3Assistant_SingleInstance_v2"

APP_DIR = os.path.dirname(os.path.abspath(__file__))
EXE_DIR = os.path.dirname(os.path.abspath(sys.executable))
MEIPASS_DIR = getattr(sys, "_MEIPASS", "")
REPO_ROOT = os.path.abspath(os.path.join(APP_DIR, ".."))
for _p in reversed((MEIPASS_DIR, APP_DIR, EXE_DIR, os.path.abspath(os.path.join(EXE_DIR, "..", "pc-app")), REPO_ROOT)):
    if _p and os.path.isdir(_p):
        if _p in sys.path:
            sys.path.remove(_p)
        sys.path.insert(0, _p)

import diag_logger
import native_overlay
import telemetry as telemetry_mod

try:
    import updater
except Exception:
    updater = None

try:
    import pystray
    from PIL import Image, ImageDraw
    HAS_PYSTRAY = True
except Exception:
    pystray = None
    Image = None
    ImageDraw = None
    HAS_PYSTRAY = False


def is_windows_startup_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN_KEY, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, REG_RUN_VALUE)
            return True
    except Exception:
        return False


def set_windows_startup(enable: bool = True) -> bool:
    try:
        if enable:
            exe_path = os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__)
            if getattr(sys, "frozen", False):
                cmd = f'"{exe_path}" --background'
            else:
                cmd = f'"{sys.executable}" "{exe_path}" --background'
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, REG_RUN_KEY) as key:
                winreg.SetValueEx(key, REG_RUN_VALUE, 0, winreg.REG_SZ, cmd)
            diag_logger.record_event("startup_reg", f"Enabled Windows startup: {cmd}")
            return True
        else:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                try:
                    winreg.DeleteValue(key, REG_RUN_VALUE)
                except FileNotFoundError:
                    pass
            diag_logger.record_event("startup_reg", "Disabled Windows startup")
            return True
    except Exception as exc:
        diag_logger.record_event("startup_reg", f"Failed to update Windows startup key: {exc}", level="WARNING")
        return False


class GlobalHotkeyListener:
    """Listens globally for F12 and Ctrl+Shift+A via low-overhead Win32 polling + RegisterHotKey."""

    VK_F12 = 0x7B
    VK_A = 0x41
    VK_CONTROL = 0x11
    VK_SHIFT = 0x10
    MOD_CONTROL = 0x0002
    MOD_SHIFT = 0x0004
    WM_HOTKEY = 0x0312

    def __init__(self, on_toggle_callback):
        self.on_toggle = on_toggle_callback
        self._running = True
        self._last_trigger = 0.0
        self._thread = threading.Thread(target=self._poll_keys, daemon=True, name="AoE3HotkeyListener")
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    def _trigger(self) -> None:
        now = time.time()
        if now - self._last_trigger > 0.35:
            self._last_trigger = now
            try:
                self.on_toggle()
            except Exception:
                pass

    def _poll_keys(self) -> None:
        u32 = ctypes.windll.user32
        reg_f12 = False
        reg_csa = False
        try:
            reg_f12 = bool(u32.RegisterHotKey(None, 1, 0, self.VK_F12))
            reg_csa = bool(u32.RegisterHotKey(None, 2, self.MOD_CONTROL | self.MOD_SHIFT, self.VK_A))
        except Exception:
            pass

        msg = wintypes.MSG()
        f12_was_down = False
        csa_was_down = False
        try:
            while self._running:
                while u32.PeekMessageW(ctypes.byref(msg), None, self.WM_HOTKEY, self.WM_HOTKEY, 1):
                    if msg.message == self.WM_HOTKEY:
                        self._trigger()

                if not reg_f12:
                    down = bool(u32.GetAsyncKeyState(self.VK_F12) & 0x8000)
                    if down and not f12_was_down:
                        self._trigger()
                    f12_was_down = down

                if not reg_csa:
                    c_down = bool(u32.GetAsyncKeyState(self.VK_CONTROL) & 0x8000)
                    s_down = bool(u32.GetAsyncKeyState(self.VK_SHIFT) & 0x8000)
                    a_down = bool(u32.GetAsyncKeyState(self.VK_A) & 0x8000)
                    combo = c_down and s_down and a_down
                    if combo and not csa_was_down:
                        self._trigger()
                    csa_was_down = combo

                time.sleep(0.06)
        finally:
            try:
                if reg_f12:
                    u32.UnregisterHotKey(None, 1)
                if reg_csa:
                    u32.UnregisterHotKey(None, 2)
            except Exception:
                pass


class AoE3AssistantApp:
    """
    Main application controller:
    - Starts silently in the Windows System Tray (zero screen clutter).
    - Drives `TelemetryReader` at 2 Hz and `NativeRateOverlayManager` directly beside AoE3 resources.
    - Pushes telemetry at 1 Hz to local/remote backend server for Android APK & Web UI.
    - Provides optional classic draggable floating mini-bar (off by default; toggle from tray).
    """

    BG_MAIN = "#140b06"
    BG_CARD = "#1f130a"
    BORDER_GOLD = "#9c7542"
    GOLD_BRIGHT = "#eedca8"
    TEXT_MAIN = "#ebe5d8"
    TEXT_MUTED = "#94866d"
    GREEN = "#c4df9b"
    PARCHMENT_XP = "#efe3c2"
    AMBER = "#c2ae82"
    RED = "#c96a5b"

    def __init__(self, root: tk.Tk, force_show_floating: bool = False):
        self.root = root
        self.version = APP_VERSION
        self.config = diag_logger.load_config()
        if force_show_floating:
            self.config["show_floating_bar"] = True

        # Always start with the native in-game overlay ENABLED on launch/upgrade so an accidental F12
        # press in a prior session (e.g. Steam screenshot key) never leaves it permanently invisible.
        self.overlay_enabled: bool = True
        if not bool(self.config.get("overlay_enabled", True)):
            self.config["overlay_enabled"] = True
            diag_logger.save_config(self.config)
            diag_logger.record_event("startup", "Reset previously saved overlay_enabled=False back to True on launch")
        self.floating_visible: bool = bool(self.config.get("show_floating_bar", False))

        self.local_server = os.environ.get("AOE3_SERVER_URL", self.config.get("local_server_url", "http://127.0.0.1:8765"))
        self.remote_server = os.environ.get("AOE3_REMOTE_URL", self.config.get("remote_server_url", ""))

        self.reader = telemetry_mod.TelemetryReader(rate_window_sec=float(self.config.get("rate_window_sec", 4.0)))
        self.auto_updater = updater.AutoUpdater(current_version=self.version) if updater else None
        self.latest_snapshot: Dict[str, Any] = self.reader.get_game_not_running_snapshot()
        self._push_counter = 0
        self._last_tooltip = ""
        self._running = True

        self._drag_x = 0
        self._drag_y = 0

        # Build hidden optional floating bar window (kept withdrawn unless user explicitly enables it)
        self._build_floating_bar()
        if not self.floating_visible:
            self.root.withdraw()

        # Start native AoE3-style in-game layered overlay manager
        self.native_mgr = native_overlay.NativeRateOverlayManager(
            on_toggle_unit=self.toggle_rate_unit,
            on_reenable=self.schedule_force_enable_overlay,
        )
        self.native_mgr.update_state(self.latest_snapshot, self.config, self.overlay_enabled)
        self.native_mgr.start()

        # Start system tray icon (near NVIDIA / Lively)
        self.tray_icon = None
        self._init_tray_icon()

        # Global Hotkey (F12 / Ctrl+Shift+A)
        self.hotkeys = GlobalHotkeyListener(self.schedule_toggle_overlay)

        # Ensure local LAN/Web server is running if available in repo
        threading.Thread(target=self._ensure_local_server, daemon=True, name="AoE3ServerCheck").start()

        # Start 2 Hz read-only telemetry loop
        self._tel_thread = threading.Thread(target=self._telemetry_loop, daemon=True, name="AoE3TelemetryLoop")
        self._tel_thread.start()

        # Periodic Tkinter UI refresh for optional floating bar + tray tooltip
        self.root.after(300, self._ui_refresh_tick)
        self.root.after(4000, self._check_updates_silent)

    def _ensure_local_server(self) -> None:
        try:
            req = urllib.request.Request(f"{self.local_server.rstrip('/')}/api/version", headers={"Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=0.8) as resp:
                if resp.status == 200:
                    return
        except Exception:
            pass
        # If running alongside source repo with server/server.py, avoid launching python.exe when frozen
        if not getattr(sys, "frozen", False):
            srv_file = os.path.join(REPO_ROOT, "server", "server.py")
            if os.path.isfile(srv_file):
                try:
                    subprocess.Popen(
                        [sys.executable, srv_file],
                        cwd=os.path.dirname(srv_file),
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
                        close_fds=True,
                    )
                except Exception:
                    pass

    # --- Optional Classic Draggable Floating Mini-Bar (OFF by default) ---
    def _build_floating_bar(self) -> None:
        self.root.title(f"{APP_NAME} v{self.version}")
        self.root.configure(bg=self.BORDER_GOLD)
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.92)

        sw = self.root.winfo_screenwidth()
        px = max(20, (sw - 470) // 2)
        self.root.geometry(f"470x114+{px}+16")

        c = tk.Frame(self.root, bg=self.BG_MAIN, padx=8, pady=6, cursor="fleur")
        c.pack(fill=tk.BOTH, expand=True, padx=1, pady=1)
        self._bind_drag(c)

        top = tk.Frame(c, bg=self.BG_MAIN)
        top.pack(fill=tk.X, pady=(0, 4))
        self._bind_drag(top)

        title = tk.Label(top, text="⠿ AoE3 Rates", bg=self.BG_MAIN, fg=self.GOLD_BRIGHT, font=("Georgia", 9, "bold"), cursor="fleur")
        title.pack(side=tk.LEFT)
        self._bind_drag(title)

        self.fb_badge = tk.Label(top, text="● WAITING", bg="#261717", fg=self.RED, font=("Segoe UI", 8, "bold"), padx=7, pady=1, cursor="fleur")
        self.fb_badge.pack(side=tk.LEFT, padx=8)
        self._bind_drag(self.fb_badge)

        self.fb_unit_btn = tk.Label(top, text="[/s]", bg="#2b2012", fg=self.GOLD_BRIGHT, font=("Segoe UI", 8, "bold"), padx=6, pady=1, cursor="hand2")
        self.fb_unit_btn.pack(side=tk.LEFT, padx=4)
        self.fb_unit_btn.bind("<Button-1>", lambda _e: self.toggle_rate_unit())

        close_lbl = tk.Label(top, text="✕", bg=self.BG_MAIN, fg=self.TEXT_MUTED, font=("Segoe UI", 9, "bold"), cursor="hand2", padx=5)
        close_lbl.pack(side=tk.RIGHT)
        close_lbl.bind("<Button-1>", lambda _e: self.set_floating_bar_visible(False))

        row = tk.Frame(c, bg=self.BG_MAIN)
        row.pack(fill=tk.X, pady=2)
        self._bind_drag(row)

        self.fb_vals: Dict[str, tk.Label] = {}
        self.fb_tots: Dict[str, tk.Label] = {}
        for rk, lbl_txt, col in (
            ("food", "FOOD", self.GOLD_BRIGHT),
            ("wood", "WOOD", self.GOLD_BRIGHT),
            ("coin", "COIN", "#f0ce86"),
            ("xp", "XP", self.PARCHMENT_XP),
        ):
            card = tk.Frame(row, bg=self.BG_CARD, highlightbackground="#6b4521", highlightthickness=1, padx=6, pady=3, cursor="hand2")
            card.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=2)
            l1 = tk.Label(card, text=lbl_txt, bg=self.BG_CARD, fg=self.TEXT_MUTED, font=("Segoe UI", 7, "bold"), cursor="hand2")
            l1.pack()
            lv = tk.Label(card, text="(+0/s)", bg=self.BG_CARD, fg=col, font=("Cambria", 11, "bold"), cursor="hand2")
            lv.pack()
            lt = tk.Label(card, text="0", bg=self.BG_CARD, fg=self.TEXT_MAIN, font=("Segoe UI", 8), cursor="hand2")
            lt.pack()
            for w in (card, l1, lv, lt):
                w.bind("<Button-1>", lambda _e: self.toggle_rate_unit())
            self.fb_vals[rk] = lv
            self.fb_tots[rk] = lt

        self.fb_foot = tk.Label(c, text="Game not running — waiting for AoE3 match (click any rate to toggle /s ↔ /m)", bg=self.BG_MAIN, fg=self.TEXT_MUTED, font=("Segoe UI", 7), anchor="w")
        self.fb_foot.pack(fill=tk.X, pady=(3, 0))
        self._bind_drag(self.fb_foot)
        self._apply_floating_bar_theme()

    def _bind_drag(self, w: tk.Widget) -> None:
        w.bind("<ButtonPress-1>", lambda e: setattr(self, "_drag_x", e.x_root - self.root.winfo_x()) or setattr(self, "_drag_y", e.y_root - self.root.winfo_y()))
        w.bind("<B1-Motion>", lambda e: self.root.geometry(f"+{e.x_root - self._drag_x}+{e.y_root - self._drag_y}"))

    # --- System Tray Icon & Menu ---
    def _generate_tray_image(self):
        if not (Image and ImageDraw):
            return None
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([(4, 4), (60, 60)], radius=12, fill=(20, 11, 6, 255), outline=(156, 117, 66, 255), width=4)
        # Clean crisp white sword + antique gold rate bar matching AoE3 HUD
        d.rectangle([(30, 13), (34, 43)], fill=(255, 255, 255, 255))
        d.rectangle([(21, 22), (43, 26)], fill=(255, 255, 255, 255))
        d.rounded_rectangle([(15, 48), (49, 53)], radius=2, fill=(238, 220, 168, 255))
        return img

    def _init_tray_icon(self) -> None:
        if not HAS_PYSTRAY:
            diag_logger.record_event("tray", "pystray not installed; tray icon disabled", level="WARNING")
            return
        img = self._generate_tray_image()
        if not img:
            return

        def _set_unit(u: str):
            def _h(_icon, _item):
                self.set_rate_unit(u)
            return _h

        def _set_theme(t: str):
            def _h(_icon, _item):
                self.set_theme(t)
            return _h

        def _set_ui_mode(m: str):
            def _h(_icon, _item):
                self.config["ui_mode"] = m
                diag_logger.save_config(self.config)
                self._sync_overlay()
                diag_logger.record_event("config", f"HUD layout mode set to '{m}'")
            return _h

        def _set_vt_mode(m: str):
            def _h(_icon, _item):
                self.config["villager_tasks_mode"] = m
                diag_logger.save_config(self.config)
                self._sync_overlay()
                diag_logger.record_event("config", f"Villager tasks mode set to '{m}'")
            return _h

        def _nudge(dx: int, dy: int, reset: bool = False):
            def _h(_icon, _item):
                if reset:
                    self.config["nudge_x"] = 0
                    self.config["nudge_y"] = 0
                else:
                    self.config["nudge_x"] = int(self.config.get("nudge_x", 0)) + dx
                    self.config["nudge_y"] = int(self.config.get("nudge_y", 0)) + dy
                diag_logger.save_config(self.config)
                self._sync_overlay()
                diag_logger.record_event("config", f"Overlay nudge -> ({self.config['nudge_x']}, {self.config['nudge_y']})")
            return _h

        menu = pystray.Menu(
            pystray.MenuItem(
                "Show / Hide In-Game Overlay (F12)",
                lambda _i, _it: self.schedule_toggle_overlay(),
                checked=lambda _it: self.overlay_enabled,
                default=True,
            ),
            pystray.MenuItem(
                "Rate Unit",
                pystray.Menu(
                    pystray.MenuItem("Per Second  (+12.4/s)", _set_unit("sec"), checked=lambda _it: self.config.get("rate_unit") == "sec", radio=True),
                    pystray.MenuItem("Per Minute  (+744/m)", _set_unit("min"), checked=lambda _it: self.config.get("rate_unit") == "min", radio=True),
                ),
            ),
            pystray.MenuItem(
                "Theme",
                pystray.Menu(
                    pystray.MenuItem("AoE3 Classic White (Default)", _set_theme("classic_white"), checked=lambda _it: self.config.get("theme", "classic_white") == "classic_white", radio=True),
                    pystray.MenuItem("AoE3 Classic Gold", _set_theme("classic_gold"), checked=lambda _it: self.config.get("theme") == "classic_gold", radio=True),
                    pystray.MenuItem("AoE3 Classic Ivory", _set_theme("classic_ivory"), checked=lambda _it: self.config.get("theme") == "classic_ivory", radio=True),
                    pystray.MenuItem("Muted DE Sage", _set_theme("de_sage"), checked=lambda _it: self.config.get("theme") == "de_sage", radio=True),
                ),
            ),
            pystray.MenuItem(
                "Show XP Rate",
                lambda _i, _it: self._toggle_bool_cfg("show_xp_rate"),
                checked=lambda _it: bool(self.config.get("show_xp_rate", True)),
            ),
            pystray.MenuItem(
                "Test Overlay Preview (5s)",
                lambda _i, _it: self.native_mgr.trigger_test_preview(5.0),
            ),
            pystray.MenuItem(
                "Show Floating Mini-Bar",
                lambda _i, _it: self.root.after(0, lambda: self.set_floating_bar_visible(not self.floating_visible)),
                checked=lambda _it: self.floating_visible,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "HUD Alignment & Mode",
                pystray.Menu(
                    pystray.MenuItem("Auto (from AoE3 Profile)", _set_ui_mode("auto"), checked=lambda _it: self.config.get("ui_mode") == "auto", radio=True),
                    pystray.MenuItem("Minimized UI", _set_ui_mode("min"), checked=lambda _it: self.config.get("ui_mode") == "min", radio=True),
                    pystray.MenuItem("Standard Full UI", _set_ui_mode("max"), checked=lambda _it: self.config.get("ui_mode") == "max", radio=True),
                    pystray.Menu.SEPARATOR,
                    pystray.MenuItem("Villager Count Row: Auto", _set_vt_mode("auto"), checked=lambda _it: self.config.get("villager_tasks_mode") == "auto", radio=True),
                    pystray.MenuItem("Villager Count Row: On", _set_vt_mode("on"), checked=lambda _it: self.config.get("villager_tasks_mode") == "on", radio=True),
                    pystray.MenuItem("Villager Count Row: Off", _set_vt_mode("off"), checked=lambda _it: self.config.get("villager_tasks_mode") == "off", radio=True),
                    pystray.Menu.SEPARATOR,
                    pystray.MenuItem("Nudge Left (-2 px)", _nudge(-2, 0)),
                    pystray.MenuItem("Nudge Right (+2 px)", _nudge(2, 0)),
                    pystray.MenuItem("Nudge Up (-2 px)", _nudge(0, -2)),
                    pystray.MenuItem("Nudge Down (+2 px)", _nudge(0, 2)),
                    pystray.MenuItem("Reset Nudge (0, 0)", _nudge(0, 0, reset=True)),
                ),
            ),
            pystray.MenuItem(
                "Start with Windows",
                lambda _i, _it: set_windows_startup(not is_windows_startup_enabled()),
                checked=lambda _it: is_windows_startup_enabled(),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Export Diagnostic Log...", lambda _i, _it: self._export_diag_log()),
            pystray.MenuItem("Open Logs Folder", lambda _i, _it: diag_logger.open_logs_folder()),
            pystray.MenuItem(f"Check for Updates (v{self.version})", lambda _i, _it: self._check_updates_interactive()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Exit AoE3 Assistant", lambda _i, _it: self.root.after(0, self.quit_app)),
        )

        self.tray_icon = pystray.Icon("aoe3_assistant", img, f"{APP_NAME} v{self.version} — Waiting for AoE3", menu)
        threading.Thread(target=self.tray_icon.run, daemon=True, name="AoE3TrayThread").start()
        diag_logger.record_event("tray", "System tray icon initialized cleanly")

    def _toggle_bool_cfg(self, key: str) -> None:
        self.config[key] = not bool(self.config.get(key, True))
        diag_logger.save_config(self.config)
        self._sync_overlay()
        diag_logger.record_event("config", f"{key} -> {self.config[key]}")

    def set_rate_unit(self, unit: str) -> None:
        if unit not in ("sec", "min"):
            return
        self.config["rate_unit"] = unit
        diag_logger.save_config(self.config)
        self._sync_overlay()
        diag_logger.record_event("ui", f"Rate unit switched to '/{unit}'")
        if self.tray_icon:
            try:
                self.tray_icon.update_menu()
            except Exception:
                pass

    def set_theme(self, theme_name: str) -> None:
        if theme_name not in native_overlay.THEMES:
            return
        self.config["theme"] = theme_name
        diag_logger.save_config(self.config)
        self._sync_overlay()
        self.root.after(0, self._apply_floating_bar_theme)
        diag_logger.record_event("ui", f"Overlay theme switched to '{theme_name}'")
        if self.tray_icon:
            try:
                self.tray_icon.update_menu()
            except Exception:
                pass

    def _apply_floating_bar_theme(self) -> None:
        try:
            t = native_overlay.get_theme(self.config.get("theme", "classic_white"))
            def _hex(rgba):
                return f"#{rgba[0]:02x}{rgba[1]:02x}{rgba[2]:02x}"
            act = _hex(t["active"])
            exp = _hex(t["export"])
            xp_c = _hex(t["xp"])
            for rk, col in (("food", act), ("wood", act), ("coin", exp), ("xp", xp_c)):
                if rk in self.fb_vals:
                    self.fb_vals[rk].config(fg=col)
        except Exception:
            pass

    def toggle_rate_unit(self) -> None:
        nxt = "min" if self.config.get("rate_unit", "sec") == "sec" else "sec"
        self.set_rate_unit(nxt)

    def schedule_toggle_overlay(self) -> None:
        try:
            self.root.after(0, self.toggle_overlay)
        except Exception:
            pass

    def schedule_force_enable_overlay(self) -> None:
        try:
            self.root.after(0, self.force_enable_overlay)
        except Exception:
            pass

    def force_enable_overlay(self) -> None:
        self.overlay_enabled = True
        self.config["overlay_enabled"] = True
        self.native_mgr.invalidate_cache()
        self._sync_overlay()
        diag_logger.record_event("ui", "Overlay force-enabled & refreshed (re-launch shortcut signal)")
        if self.tray_icon:
            try:
                self.tray_icon.update_menu()
            except Exception:
                pass

    def toggle_overlay(self) -> None:
        self.overlay_enabled = not self.overlay_enabled
        self.config["overlay_enabled"] = self.overlay_enabled
        self._sync_overlay()
        diag_logger.record_event("ui", f"In-game native overlay toggled -> {'ON' if self.overlay_enabled else 'OFF'}")
        if self.tray_icon:
            try:
                self.tray_icon.update_menu()
            except Exception:
                pass

    def set_floating_bar_visible(self, visible: bool) -> None:
        self.floating_visible = bool(visible)
        self.config["show_floating_bar"] = self.floating_visible
        diag_logger.save_config(self.config)
        if self.floating_visible:
            self.root.deiconify()
            self.root.attributes("-topmost", True)
        else:
            self.root.withdraw()
        if self.tray_icon:
            try:
                self.tray_icon.update_menu()
            except Exception:
                pass

    def _sync_overlay(self) -> None:
        self.native_mgr.update_state(self.latest_snapshot, self.config, self.overlay_enabled)

    def _export_diag_log(self) -> None:
        extra = {
            "telemetry": self.reader.get_runtime_diagnostics(),
            "overlay": self.native_mgr.get_layout_diagnostics(),
            "latest_snapshot_state": {
                k: self.latest_snapshot.get(k)
                for k in (
                    "match_state", "status_text", "process_name", "pid", "local_player_id",
                    "civ", "civ_family", "age", "game_time_sec", "food", "wood", "coin", "export", "xp_current",
                    "food_per_sec", "wood_per_sec", "coin_per_sec", "export_per_sec", "xp_per_sec",
                    "pop", "pop_cap", "villagers", "rate_source", "access_denied_admin", "last_error",
                )
            },
        }
        out = diag_logger.export_diagnostic_report(extra_info=extra)
        diag_logger.open_logs_folder(select_file=out)

    # --- Telemetry Worker Loop (2 Hz read, 1 Hz server push) ---
    def _telemetry_loop(self) -> None:
        while self._running:
            t0 = time.time()
            try:
                snap = self.reader.read_snapshot()
                snap["rate_unit"] = self.config.get("rate_unit", "sec")
                self.latest_snapshot = snap
                self.native_mgr.update_state(snap, self.config, self.overlay_enabled)

                self._push_counter += 1
                if self._push_counter % 2 == 0:
                    targets = [self.local_server] + ([self.remote_server] if self.remote_server else [])
                    telemetry_mod.push_telemetry_snapshot(snap, targets, timeout=0.6)
            except Exception as exc:
                diag_logger.record_event("loop", f"Telemetry loop exception: {exc}", level="ERROR")
            elapsed = time.time() - t0
            time.sleep(max(0.08, 0.5 - elapsed))

    def _ui_refresh_tick(self) -> None:
        try:
            s = self.latest_snapshot
            unit = self.config.get("rate_unit", "sec")
            st = s.get("match_state", "GAME_NOT_RUNNING")
            vis_tag = "ON" if self.overlay_enabled else "HIDDEN"

            # Update tray tooltip when changed
            if s.get("access_denied_admin"):
                tip = f"{APP_NAME} v{self.version} — Run as Admin (Access Denied)"
            elif not self.overlay_enabled:
                tip = f"{APP_NAME} v{self.version} — HIDDEN (press F12 to show)"
            elif st == "PLAYING" and self.native_mgr.is_fullscreen_suspected():
                tip = f"{APP_NAME} v{self.version} — Enable Window Mode in AoE3 Graphics!"
            elif st == "PLAYING":
                tip = f"{APP_NAME} v{self.version} — Playing ({s.get('civ','')}) [/{unit}] [{vis_tag}]"
            elif st == "PAUSED":
                tip = f"{APP_NAME} v{self.version} — Paused [/{unit}] [{vis_tag}]"
            elif st == "WAITING_FOR_MATCH":
                tip = f"{APP_NAME} v{self.version} — AoE3 Open, Waiting for Match"
            else:
                tip = f"{APP_NAME} v{self.version} — Waiting for AoE3 [{vis_tag}]"
            if self.tray_icon and tip != self._last_tooltip:
                self._last_tooltip = tip
                try:
                    self.tray_icon.title = tip[:127]
                except Exception:
                    pass

            # Only redraw optional floating mini-bar if visible
            if self.floating_visible:
                self.fb_unit_btn.config(text=f"[/{unit}]")
                in_match = bool(s.get("in_match"))
                if s.get("access_denied_admin"):
                    self.fb_badge.config(text="⚠ RUN AS ADMIN", bg="#3b1616", fg=self.RED)
                elif st == "GAME_NOT_RUNNING":
                    self.fb_badge.config(text="● GAME NOT RUNNING", bg="#261717", fg=self.RED)
                elif st == "WAITING_FOR_MATCH":
                    self.fb_badge.config(text="● WAITING FOR MATCH", bg="#332914", fg=self.AMBER)
                elif st == "PAUSED":
                    self.fb_badge.config(text="⏸ PAUSED", bg="#2c2416", fg=self.AMBER)
                else:
                    ts = int(s.get("game_time_sec", 0))
                    self.fb_badge.config(text=f"▶ {ts // 60:02d}:{ts % 60:02d}", bg="#14301c", fg=self.GREEN)

                for rk, sk in (("food", "food"), ("wood", "wood"), ("coin", "coin"), ("xp", "xp_current")):
                    if in_match:
                        r = float(s.get(f"{rk}_per_sec", 0.0) or 0.0)
                        cands = native_overlay.build_rate_candidates(r, unit, is_xp=False)
                        self.fb_vals[rk].config(text=cands[0])
                        self.fb_tots[rk].config(text=f"{int(round(float(s.get(sk, 0.0) or 0.0))):,}")
                    else:
                        self.fb_vals[rk].config(text=f"(+0/{unit[0]})")
                        self.fb_tots[rk].config(text="0")

                if in_match:
                    self.fb_foot.config(
                        text=f"P{s.get('local_player_id',1)} {s.get('civ','')} • Vills: {s.get('villagers',0)} • Pop: {s.get('pop',0)}/{s.get('pop_cap',0)} • Click any rate for /s ↔ /m"
                    )
                else:
                    self.fb_foot.config(text=s.get("status_text", "Waiting for AoE3..."))
        except Exception as exc:
            diag_logger.record_event("ui", f"UI refresh error: {exc}", level="WARNING")
        if self._running:
            self.root.after(300, self._ui_refresh_tick)

    # --- Auto-Updater ---
    def _check_updates_silent(self) -> None:
        if not self.auto_updater:
            return
        try:
            self.auto_updater.check_async(
                callback=lambda res: self.root.after(0, lambda: self._on_update_result(res, interactive=False)),
                extra_server_urls=[self.local_server, self.remote_server],
            )
        except Exception:
            pass

    def _check_updates_interactive(self) -> None:
        if not self.auto_updater:
            return
        try:
            self.auto_updater.check_async(
                callback=lambda res: self.root.after(0, lambda: self._on_update_result(res, interactive=True)),
                extra_server_urls=[self.local_server, self.remote_server],
            )
        except Exception as exc:
            diag_logger.record_event("updater", f"Interactive update check error: {exc}", level="WARNING")

    def _on_update_result(self, res: Dict[str, Any], interactive: bool = False) -> None:
        if not isinstance(res, dict):
            return
        available = bool(res.get("update_available", False))
        rem = res.get("remote_version", self.version)
        if available:
            diag_logger.record_event("updater", f"Update available: v{self.version} -> v{rem}")
            if interactive:
                ask = messagebox.askyesno(
                    f"{APP_NAME} Update",
                    f"New version v{rem} is available (current: v{self.version}).\nDownload and install update now?",
                )
                if ask and hasattr(self.auto_updater, "download_and_apply_update"):
                    threading.Thread(target=lambda: self.auto_updater.download_and_apply_update(res), daemon=True).start()
        elif interactive:
            messagebox.showinfo(f"{APP_NAME}", f"You are running the latest version (v{self.version}).")

    def quit_app(self) -> None:
        diag_logger.record_event("shutdown", "AoE3 Assistant exiting by user request")
        self._running = False
        self.hotkeys.stop()
        self.native_mgr.stop()
        self.reader.close()
        if self.tray_icon:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        try:
            self.root.quit()
        except Exception:
            pass


def run_self_test() -> int:
    diag_logger.log_startup_banner(APP_VERSION)
    reader = telemetry_mod.TelemetryReader()
    snap = reader.read_snapshot()
    reader.close()

    # Quick math invariant check for 1..6 digits on 1920x1080
    rects = native_overlay.get_panel_rects_1024(True, "eur", True)
    layout_samples = {}
    for val in (5, 686, 3415, 24850, 145820):
        ls = native_overlay.compute_row_layout("food", val, 25.4, "sec", rects["food"], 1920, 1080)
        lm = native_overlay.compute_row_layout("food", val, 25.4, "min", rects["food"], 1920, 1080)
        assert ls["overflow"] or (ls["x"] >= ls["num_end_x"] + 1.0 and ls["x"] + ls["w"] <= ls["box_right"] + 0.5)
        assert lm["overflow"] or (lm["x"] >= lm["num_end_x"] + 1.0 and lm["x"] + lm["w"] <= lm["box_right"] + 0.5)
        layout_samples[str(val)] = {"sec": ls["text"], "min": lm["text"], "x": ls["x"], "w": ls["w"]}

    upd_rem = APP_VERSION
    if updater:
        try:
            u = updater.AutoUpdater(current_version=APP_VERSION)
            upd = u.check_for_updates(extra_server_urls=[])
            upd_rem = upd.get("remote_version", APP_VERSION)
        except Exception:
            pass

    report = {
        "app": "AoE3Assistant",
        "version": APP_VERSION,
        "mode": "system_tray_plus_native_de_overlay",
        "starts_hidden_in_tray": True,
        "hotkeys": ["F12", "Ctrl+Shift+A"],
        "click_to_toggle_unit": True,
        "voice_removed": True,
        "tray_supported": HAS_PYSTRAY,
        "windows_startup_enabled": is_windows_startup_enabled(),
        "log_file": diag_logger.LOG_FILE_PATH,
        "log_file_exists": os.path.isfile(diag_logger.LOG_FILE_PATH),
        "config_file": diag_logger.CONFIG_FILE_PATH,
        "theme": diag_logger.load_config().get("theme", "classic_white"),
        "available_themes": list(native_overlay.THEMES.keys()),
        "loaded_font": native_overlay.get_loaded_font_info(),
        "layout_samples_1080p": layout_samples,
        "telemetry_snapshot": {
            "game_running": snap.get("game_running"),
            "in_match": snap.get("in_match"),
            "match_state": snap.get("match_state"),
            "food_per_sec": snap.get("food_per_sec"),
            "wood_per_sec": snap.get("wood_per_sec"),
            "coin_per_sec": snap.get("coin_per_sec"),
            "xp_per_sec": snap.get("xp_per_sec"),
        },
        "updater_check": {"current_version": APP_VERSION, "remote_version": upd_rem},
        "status": "OK",
    }
    print(json.dumps(report, indent=2))
    return 0


def _hide_console_window() -> None:
    try:
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)
    except Exception:
        pass


def main() -> int:
    diag_logger.install_global_exception_hooks()

    if "--self-test" in sys.argv or "--verify" in sys.argv:
        return run_self_test()

    if "--install-startup" in sys.argv:
        set_windows_startup(True)
        print("Windows startup enabled.")
        return 0

    if "--uninstall-startup" in sys.argv:
        set_windows_startup(False)
        print("Windows startup disabled.")
        return 0

    # Enforce single running instance cleanly
    k32 = ctypes.windll.kernel32
    ctypes.set_last_error(0)
    h_mutex = k32.CreateMutexW(None, False, SINGLE_INSTANCE_MUTEX)
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        if "--background" not in sys.argv:
            woke = native_overlay.notify_running_instance_reenable()
            diag_logger.record_event("startup", f"Already running; signaled existing instance to re-enable overlay (ok={woke}).")
        else:
            diag_logger.record_event("startup", "Another AoE3Assistant instance is already running; exiting duplicate.")
        return 0

    diag_logger.log_startup_banner(APP_VERSION)

    if getattr(sys, "frozen", False):
        _hide_console_window()

    force_floating = "--show-bar" in sys.argv
    root = tk.Tk()
    AoE3AssistantApp(root, force_show_floating=force_floating)
    try:
        root.mainloop()
    finally:
        if h_mutex:
            k32.CloseHandle(h_mutex)
    return 0


if __name__ == "__main__":
    sys.exit(main())
