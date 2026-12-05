"""
AoE3 Assistant — Diagnostic Logger & User Config Manager (pc-app/diag_logger.py)

Provides:
- Rotating diagnostic log file in %LOCALAPPDATA%\\AoE3Assistant\\logs\\aoe3_assistant.log
  (plus fallback next to executable if LOCALAPPDATA is unavailable).
- Structured snapshots & state-change logging so ANY issue on ANY PC (wrong offsets,
  Access Denied / Admin mismatch, weird values, resolution/HUD rect alignment,
  exclusive fullscreen warning, rate spikes) can be diagnosed immediately from the log.
- 1-click diagnostic report exporter (`export_diagnostic_report()`) generating a single
  plain-text file the user can share directly.
- Persistent JSON config (%LOCALAPPDATA%\\AoE3Assistant\\config.json) remembering:
  * rate_unit: "sec" or "min"
  * overlay_enabled: True/False
  * show_xp_rate: True/False
  * show_floating_bar: False (optional secondary bar, off by default)
  * ui_mode: "auto" | "min" | "max"
  * villager_tasks_mode: "auto" | "on" | "off"
  * nudge_x / nudge_y: pixel fine-tuning offsets (default 0, 0)
  * rate_window_sec: 4.0 (in-game seconds sliding window)
  * remote_server_url: optional relay URL
- Automatic AoE3 profile reader (NewProfile3.xml / NewProfile2.xml / NewProfile.xml)
  so we know exact optiongrfxres, optiongrfxwindowmode, optionminimizedui,
  and optionuishowvillagertasks across all 3 expansions.
"""

from collections import deque
import ctypes
from datetime import datetime, timezone
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import platform
import re
import subprocess
import sys
import threading
import time
import traceback
from typing import Any, Deque, Dict, List, Optional

APP_DATA_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
    "AoE3Assistant",
)
LOGS_DIR = os.path.join(APP_DATA_DIR, "logs")
LOG_FILE_PATH = os.path.join(LOGS_DIR, "aoe3_assistant.log")
CONFIG_FILE_PATH = os.path.join(APP_DATA_DIR, "config.json")

DEFAULT_CONFIG: Dict[str, Any] = {
    "config_schema": 2,           # tracks default-theme migrations cleanly
    "rate_unit": "sec",           # "sec" (+12.4/s) or "min" (+744/m)
    "theme": "classic_white",     # "classic_white" | "classic_gold" | "classic_ivory" | "de_sage"
    "overlay_enabled": True,      # native in-game parentheses overlay on/off (F12)
    "show_xp_rate": True,         # tiny XP rate beside Home City green XP bar
    "show_floating_bar": False,   # optional classic draggable mini bar
    "ui_mode": "auto",            # "auto" | "min" | "max"
    "villager_tasks_mode": "auto",  # "auto" | "on" | "off"
    "nudge_x": 0,                 # fine horizontal offset (px)
    "nudge_y": 0,                 # fine vertical offset (px)
    "rate_window_sec": 4.0,       # in-game seconds window for GatherRateFilter
    "local_server_url": "http://127.0.0.1:8765",
    "remote_server_url": "",
    # Standalone switchable AI Coach settings (API key stays in coach_secret.json, never here!)
    "coach_enabled": True,        # master switch (F9 / tray) — False = 0% CPU, 0 captures
    "coach_vision_enabled": True, # periodic Gemini screen watcher (separate low-end PC switch)
    "coach_offline_tips": True,   # instant zero-CPU macro/mistake callouts
    "coach_interval_sec": 8,      # screen capture interval: 6 | 8 | 12 | 20
    "coach_pos_rx": 0.50,         # floating label horizontal anchor (0.05..0.95 of AoE3 width)
    "coach_pos_ry": 0.055,        # floating label vertical anchor (0.015..0.92 of AoE3 height)
    "coach_model_watch": "gemini-3.5-flash-lite",
    "coach_model_ask": "gemini-4-hydrogen",
}

_logger_lock = threading.Lock()
_logger_instance: Optional[logging.Logger] = None
_recent_snapshots: Deque[Dict[str, Any]] = deque(maxlen=40)
_recent_events: Deque[str] = deque(maxlen=120)
_startup_info: Dict[str, Any] = {}


def ensure_dirs() -> str:
    global LOGS_DIR, LOG_FILE_PATH, APP_DATA_DIR, CONFIG_FILE_PATH
    try:
        os.makedirs(LOGS_DIR, exist_ok=True)
        return LOGS_DIR
    except Exception:
        fallback = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "aoe3_logs")
        os.makedirs(fallback, exist_ok=True)
        LOGS_DIR = fallback
        LOG_FILE_PATH = os.path.join(LOGS_DIR, "aoe3_assistant.log")
        APP_DATA_DIR = os.path.dirname(fallback)
        CONFIG_FILE_PATH = os.path.join(APP_DATA_DIR, "config.json")
        return LOGS_DIR


def get_logger(name: str = "aoe3") -> logging.Logger:
    global _logger_instance
    with _logger_lock:
        if _logger_instance is None:
            ensure_dirs()
            root_log = logging.getLogger("aoe3")
            root_log.setLevel(logging.DEBUG)
            root_log.propagate = False
            if not root_log.handlers:
                fmt = logging.Formatter(
                    fmt="%(asctime)s.%(msecs)03d [%(levelname)-5s] [%(name)s] %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S",
                )
                try:
                    fh = RotatingFileHandler(
                        LOG_FILE_PATH,
                        maxBytes=3 * 1024 * 1024,
                        backupCount=5,
                        encoding="utf-8",
                    )
                    fh.setLevel(logging.DEBUG)
                    fh.setFormatter(fmt)
                    root_log.addHandler(fh)
                except Exception:
                    sh = logging.StreamHandler(sys.stderr)
                    sh.setLevel(logging.INFO)
                    sh.setFormatter(fmt)
                    root_log.addHandler(sh)
            _logger_instance = root_log
    if name == "aoe3":
        return _logger_instance
    return logging.getLogger(f"aoe3.{name}")


def record_event(category: str, message: str, level: str = "INFO") -> None:
    ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
    line = f"{ts} [{level}] [{category}] {message}"
    _recent_events.append(line)
    log = get_logger(category)
    lvl = getattr(logging, level.upper(), logging.INFO)
    log.log(lvl, message)


def record_snapshot_summary(summary: Dict[str, Any]) -> None:
    entry = dict(summary)
    entry["wall_ts"] = datetime.now().strftime("%H:%M:%S.%f")[:-3]
    _recent_snapshots.append(entry)


def is_process_elevated() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def get_display_metrics() -> Dict[str, Any]:
    info: Dict[str, Any] = {}
    try:
        u32 = ctypes.windll.user32
        info["screen_w"] = int(u32.GetSystemMetrics(0))
        info["screen_h"] = int(u32.GetSystemMetrics(1))
        info["virtual_w"] = int(u32.GetSystemMetrics(78))
        info["virtual_h"] = int(u32.GetSystemMetrics(79))
        info["monitor_count"] = int(u32.GetSystemMetrics(80))
        try:
            dpi = int(u32.GetDpiForSystem())
            info["system_dpi"] = dpi
            info["dpi_scale_pct"] = round(dpi * 100.0 / 96.0)
        except Exception:
            info["system_dpi"] = 96
            info["dpi_scale_pct"] = 100
    except Exception as exc:
        info["error"] = str(exc)
    return info


def compute_file_sha256_prefix(path: str, max_mb: int = 32) -> str:
    try:
        if not path or not os.path.isfile(path):
            return ""
        size = os.path.getsize(path)
        if size > max_mb * 1024 * 1024:
            return f"size={size}"
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(262144), b""):
                h.update(chunk)
        return h.hexdigest()[:16]
    except Exception:
        return ""


def read_aoe3_profile_settings(exe_name: str = "age3y.exe") -> Dict[str, Any]:
    """
    Read AoE3's active NewProfile XML settings from Documents\\My Games\\Age of Empires 3.
    Determines resolution, windowed mode, optionminimizedui, optionuishowvillagertasks,
    and optionuishowfame automatically across all 3 expansions.
    """
    docs_base = os.path.join(
        os.path.expanduser("~"),
        "Documents",
        "My Games",
        "Age of Empires 3",
    )
    # Also try OneDrive Documents if standard Documents doesn't contain it
    if not os.path.isdir(docs_base):
        od = os.environ.get("OneDrive") or os.environ.get("OneDriveConsumer") or ""
        if od:
            cand = os.path.join(od, "Documents", "My Games", "Age of Empires 3")
            if os.path.isdir(cand):
                docs_base = cand

    low = (exe_name or "age3y.exe").lower()
    if "age3y" in low:
        candidates = [
            os.path.join(docs_base, "Users3", "NewProfile3.xml"),
            os.path.join(docs_base, "Users2", "NewProfile2.xml"),
            os.path.join(docs_base, "Users", "NewProfile.xml"),
        ]
    elif "age3x" in low:
        candidates = [
            os.path.join(docs_base, "Users2", "NewProfile2.xml"),
            os.path.join(docs_base, "Users3", "NewProfile3.xml"),
            os.path.join(docs_base, "Users", "NewProfile.xml"),
        ]
    else:
        candidates = [
            os.path.join(docs_base, "Users", "NewProfile.xml"),
            os.path.join(docs_base, "Users3", "NewProfile3.xml"),
            os.path.join(docs_base, "Users2", "NewProfile2.xml"),
        ]

    result: Dict[str, Any] = {
        "profile_path": "",
        "optiongrfxres": "",
        "optiongrfxwindowmode": True,
        "optionminimizedui": True,
        "optionuishowvillagertasks": True,
        "optionuishowfame": False,
        "optionuishowgametime": True,
        "found": False,
    }

    profile_path = next((p for p in candidates if os.path.isfile(p)), "")
    if not profile_path:
        return result

    result["profile_path"] = profile_path
    try:
        with open(profile_path, "rb") as f:
            raw = f.read()
        if raw[:2] == b"\xff\xfe":
            text = raw[2:].decode("utf-16-le", errors="ignore")
        elif raw[:2] == b"\xfe\xff":
            text = raw[2:].decode("utf-16-be", errors="ignore")
        else:
            text = raw.decode("utf-8", errors="ignore")

        for key in (
            "optiongrfxres",
            "optiongrfxwindowmode",
            "optionminimizedui",
            "optionuishowvillagertasks",
            "optionuishowfame",
            "optionuishowgametime",
        ):
            m = re.search(
                rf'<Setting\s+Name="{re.escape(key)}"\s*>([^<]*)</Setting>',
                text,
                flags=re.IGNORECASE,
            )
            if m:
                val = m.group(1).strip()
                if key == "optiongrfxres":
                    result[key] = val
                else:
                    result[key] = val.lower() in ("true", "1", "yes")
        result["found"] = True
    except Exception as exc:
        result["error"] = str(exc)

    return result


def log_startup_banner(app_version: str, argv: Optional[List[str]] = None) -> Dict[str, Any]:
    global _startup_info
    ensure_dirs()
    profile = read_aoe3_profile_settings("age3y.exe")
    display = get_display_metrics()
    info = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "app_version": app_version,
        "frozen": bool(getattr(sys, "frozen", False)),
        "executable": sys.executable,
        "argv": argv if argv is not None else sys.argv,
        "python_version": platform.python_version(),
        "os": f"{platform.system()} {platform.release()} ({platform.version()})",
        "arch": platform.machine(),
        "ptr_bits": ctypes.sizeof(ctypes.c_void_p) * 8,
        "elevated_admin": is_process_elevated(),
        "log_file": LOG_FILE_PATH,
        "config_file": CONFIG_FILE_PATH,
        "display": display,
        "aoe3_profile": profile,
    }
    _startup_info = info
    log = get_logger("startup")
    log.info("=" * 72)
    log.info(f"AoE3 Assistant v{app_version} starting | frozen={info['frozen']} | admin={info['elevated_admin']} | {info['ptr_bits']}-bit")
    log.info(f"OS: {info['os']} | Python {info['python_version']} | argv={info['argv']}")
    log.info(f"Display: {json.dumps(display)}")
    log.info(f"AoE3 Profile: {json.dumps(profile)}")
    log.info(f"Log file: {LOG_FILE_PATH}")
    log.info("=" * 72)
    return info


def install_global_exception_hooks() -> None:
    def _sys_hook(exc_type, exc_value, exc_tb):
        txt = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        record_event("crash", f"Unhandled exception:\n{txt}", level="ERROR")
        if sys.__excepthook__:
            try:
                sys.__excepthook__(exc_type, exc_value, exc_tb)
            except Exception:
                pass

    def _thread_hook(args):
        txt = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        tname = getattr(args.thread, "name", "unknown")
        record_event("crash", f"Unhandled exception in thread '{tname}':\n{txt}", level="ERROR")

    sys.excepthook = _sys_hook
    if hasattr(threading, "excepthook"):
        threading.excepthook = _thread_hook


def load_config() -> Dict[str, Any]:
    ensure_dirs()
    cfg = dict(DEFAULT_CONFIG)
    raw_loaded: Optional[Dict[str, Any]] = None
    if os.path.isfile(CONFIG_FILE_PATH):
        try:
            with open(CONFIG_FILE_PATH, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                raw_loaded = raw
                cfg.update(raw)
        except Exception as exc:
            record_event("config", f"Failed to load config.json, using defaults: {exc}", level="WARNING")
    # Migrate v2.0.0/v2.0.1 configs cleanly to new crisp white native default & ensure visible
    if raw_loaded is not None:
        try:
            schema_ver = int(raw_loaded.get("config_schema", 0) or 0)
        except Exception:
            schema_ver = 0
        if schema_ver < 2:
            cfg["theme"] = "classic_white"
            cfg["overlay_enabled"] = True
            cfg["config_schema"] = 2
            save_config(cfg)

    # Sanitize
    if cfg.get("rate_unit") not in ("sec", "min"):
        cfg["rate_unit"] = "sec"
    if cfg.get("theme") not in ("classic_white", "classic_gold", "classic_ivory", "de_sage"):
        cfg["theme"] = "classic_white"
    if cfg.get("ui_mode") not in ("auto", "min", "max"):
        cfg["ui_mode"] = "auto"
    if cfg.get("villager_tasks_mode") not in ("auto", "on", "off"):
        cfg["villager_tasks_mode"] = "auto"
    try:
        cfg["nudge_x"] = int(cfg.get("nudge_x", 0))
        cfg["nudge_y"] = int(cfg.get("nudge_y", 0))
    except Exception:
        cfg["nudge_x"], cfg["nudge_y"] = 0, 0
    try:
        w = float(cfg.get("rate_window_sec", 4.0))
        cfg["rate_window_sec"] = max(1.5, min(15.0, w))
    except Exception:
        cfg["rate_window_sec"] = 4.0
    cfg["coach_enabled"] = bool(cfg.get("coach_enabled", True))
    cfg["coach_vision_enabled"] = bool(cfg.get("coach_vision_enabled", True))
    cfg["coach_offline_tips"] = bool(cfg.get("coach_offline_tips", True))
    try:
        iv = int(cfg.get("coach_interval_sec", 8))
        cfg["coach_interval_sec"] = iv if iv in (6, 8, 12, 20) else 8
    except Exception:
        cfg["coach_interval_sec"] = 8
    try:
        cfg["coach_pos_rx"] = max(0.05, min(0.95, float(cfg.get("coach_pos_rx", 0.50))))
        cfg["coach_pos_ry"] = max(0.015, min(0.92, float(cfg.get("coach_pos_ry", 0.055))))
    except Exception:
        cfg["coach_pos_rx"], cfg["coach_pos_ry"] = 0.50, 0.055
    if not isinstance(cfg.get("coach_model_watch"), str) or not cfg["coach_model_watch"].strip():
        cfg["coach_model_watch"] = "gemini-3.5-flash-lite"
    if not isinstance(cfg.get("coach_model_ask"), str) or not cfg["coach_model_ask"].strip():
        cfg["coach_model_ask"] = "gemini-4-hydrogen"
    return cfg


def save_config(cfg: Dict[str, Any]) -> bool:
    ensure_dirs()
    try:
        tmp = CONFIG_FILE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        os.replace(tmp, CONFIG_FILE_PATH)
        return True
    except Exception as exc:
        record_event("config", f"Failed to save config.json: {exc}", level="WARNING")
        return False


def export_diagnostic_report(extra_info: Optional[Dict[str, Any]] = None) -> str:
    """
    Create a single shareable diagnostic text file containing system/display info,
    resolved memory offsets, recent telemetry snapshots, and the last 400 log lines.
    """
    ensure_dirs()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = os.path.join(LOGS_DIR, f"aoe3_diag_{stamp}.txt")

    lines: List[str] = []
    lines.append("=" * 78)
    lines.append(f"AoE3 Assistant Diagnostic Report — Generated {datetime.now().isoformat()}")
    lines.append("=" * 78)
    lines.append("")
    lines.append("--- STARTUP & ENVIRONMENT ---")
    lines.append(json.dumps(_startup_info, indent=2, default=str))
    lines.append("")
    lines.append("--- CURRENT CONFIG ---")
    lines.append(json.dumps(load_config(), indent=2, default=str))
    if extra_info:
        lines.append("")
        lines.append("--- LIVE RUNTIME DIAGNOSTICS ---")
        lines.append(json.dumps(extra_info, indent=2, default=str))
    lines.append("")
    lines.append(f"--- LAST {len(_recent_snapshots)} TELEMETRY SNAPSHOTS ---")
    for snap in list(_recent_snapshots):
        lines.append(json.dumps(snap, default=str))
    lines.append("")
    lines.append("--- RECENT LOG FILE TAIL (last 400 lines) ---")
    if os.path.isfile(LOG_FILE_PATH):
        try:
            with open(LOG_FILE_PATH, "r", encoding="utf-8", errors="replace") as f:
                tail = f.readlines()[-400:]
            lines.extend(l.rstrip("\r\n") for l in tail)
        except Exception as exc:
            lines.append(f"<failed to read log file: {exc}>")
    else:
        lines.append("<log file not created yet>")

    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    record_event("diag", f"Exported diagnostic report to: {out_path}")
    return out_path


def open_logs_folder(select_file: Optional[str] = None) -> None:
    ensure_dirs()
    try:
        if select_file and os.path.isfile(select_file):
            subprocess.Popen(["explorer.exe", f"/select,{select_file}"])
        else:
            subprocess.Popen(["explorer.exe", LOGS_DIR])
    except Exception as exc:
        record_event("diag", f"Failed to open logs folder: {exc}", level="WARNING")
