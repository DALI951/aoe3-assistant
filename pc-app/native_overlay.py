"""
AoE3 Assistant — Native In-Game Resource Rate Overlay (Matched to AoE3 HUD Theme)
(pc-app/native_overlay.py) - v2.0.2

Renders razor-sharp, anti-aliased, drop-shadowed income rate parentheses directly
next to each AoE3 resource number inside the native bottom-left resource panel:
    686 (+12.4/s)    or    686 (+744/m)

Key features:
- Official `uimainnew.xml` `size1024` layout geometry for ALL 12 AoE3 panels:
  (European / Asian w/ Export / Native) x (Minimized UI / Standard UI) x (Villager Tasks ON / OFF).
- Automatic resolution scaling to any AoE3 client window size (1024x768 .. 3840x2160).
- Dynamic digit-width adaptation calibrated to AoE3's `NumbersFont 12` (`Formal436 BT`)
  `<ResolutionOverride>` table from `fonts3.xml` & verified against 1920x1080 in-game capture:
  * Adapts seamlessly across 1, 2, 3, 4, 5, 6, and 7+ digit resource counts.
  * NEVER overlaps the white AoE3 resource digits.
  * NEVER bleeds over the golden right panel border (gracefully compacts formatting &
    shrinks font size; only spawns an exterior mahogany micro-badge on extreme overflow
    such as 6-7 digits on tiny 1024x768 windows).
- Click ANY rate label in-game to toggle between Per-Second (`/s`) and Per-Minute (`/m`)
  WITHOUT stealing keyboard/mouse focus from AoE3 (`WS_EX_NOACTIVATE` + `MA_NOACTIVATE`).
- Pure Win32 `UpdateLayeredWindow` with 2x supersampled premultiplied RGBA bitmaps:
  * True per-pixel alpha anti-aliasing (zero jagged colorkey fringes).
  * Dirty-check caching (<0.05% CPU).
- Automatically hides whenever AoE3 is closed, not in a match, minimized, or unfocused (Alt+Tab).
- Exposes pure rendering helpers (`compute_row_layout`, `render_rate_bitmap`, `composite_preview`)
  so the exact production renderer can be verified visually on real screenshots.
"""

import ctypes
from ctypes import wintypes
import io
import math
import os
import struct
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
import winreg

from PIL import Image, ImageDraw, ImageFont

import diag_logger

# ---------------------------------------------------------------------------
# Official AoE3 Complete Collection `uimainnew.xml` resource panel coordinates
# Key: (show_villager_tasks: bool, civ_family: str, minimized_ui: bool)
# Values: dict of resource_key -> (x1, y1, x2, y2) in 1024 x 768 design space
# ---------------------------------------------------------------------------
PANEL_LAYOUTS_1024: Dict[Tuple[bool, str, bool], Dict[str, Tuple[float, float, float, float]]] = {
    # Advanced panel (optionuishowvillagertasks = true)
    (True, "eur", True): {
        "food": (283.0, 669.0, 336.5, 687.0),
        "wood": (283.0, 693.0, 336.5, 711.0),
        "coin": (283.0, 717.0, 336.5, 735.0),
    },
    (True, "eur", False): {
        "food": (283.0, 669.0, 336.5, 687.0),
        "wood": (283.0, 693.0, 336.5, 711.0),
        "coin": (283.0, 717.0, 336.5, 735.0),
    },
    (True, "asi", True): {
        "export": (283.0, 669.0, 336.5, 687.0),
        "food": (283.0, 688.0, 336.5, 706.0),
        "wood": (283.0, 707.0, 336.5, 725.0),
        "coin": (283.0, 726.0, 336.5, 744.0),
    },
    (True, "asi", False): {
        "export": (283.0, 653.0, 336.5, 671.0),
        "food": (283.0, 676.0, 336.5, 694.0),
        "wood": (283.0, 699.0, 336.5, 717.0),
        "coin": (283.0, 722.0, 336.5, 740.0),
    },
    (True, "nat", True): {
        "food": (283.0, 688.0, 336.5, 706.0),
        "wood": (283.0, 707.0, 336.5, 725.0),
        "coin": (283.0, 726.0, 336.5, 744.0),
    },
    (True, "nat", False): {
        "food": (283.0, 676.0, 336.5, 694.0),
        "wood": (283.0, 699.0, 336.5, 717.0),
        "coin": (283.0, 722.0, 336.5, 740.0),
    },
    # Default panel (optionuishowvillagertasks = false)
    (False, "eur", True): {
        "food": (282.0, 675.0, 336.5, 693.0),
        "wood": (282.0, 704.0, 336.5, 722.0),
        "coin": (282.0, 735.0, 336.5, 753.0),
    },
    (False, "eur", False): {
        "food": (282.0, 675.0, 336.5, 693.0),
        "wood": (282.0, 704.0, 336.5, 722.0),
        "coin": (282.0, 735.0, 336.5, 753.0),
    },
    (False, "asi", True): {
        "export": (282.0, 673.0, 336.5, 691.0),
        "food": (282.0, 697.0, 336.5, 715.0),
        "wood": (282.0, 721.0, 336.5, 739.0),
        "coin": (282.0, 745.0, 336.5, 763.0),
    },
    (False, "asi", False): {
        "export": (282.0, 673.0, 336.5, 697.0),
        "food": (282.0, 700.0, 336.5, 718.0),
        "wood": (282.0, 723.0, 336.5, 741.0),
        "coin": (282.0, 747.0, 336.5, 765.0),
    },
    (False, "nat", True): {
        "food": (282.0, 697.0, 336.5, 715.0),
        "wood": (282.0, 721.0, 336.5, 739.0),
        "coin": (282.0, 745.0, 336.5, 763.0),
    },
    (False, "nat", False): {
        "food": (282.0, 700.0, 336.5, 718.0),
        "wood": (282.0, 723.0, 336.5, 741.0),
        "coin": (282.0, 747.0, 336.5, 765.0),
    },
}

# Clean dark area right beside the Home City flag (strictly right of flag border at 271.8/1024,
# left of House icon at 294.4/1024, AND above '195 / 200' pop text at y=652/768).
XP_LEFT_BOX_1024 = (273.5, 636.0, 294.2, 650.5)
# Right wall outside the golden vertical frame (used ONLY when 6-7 digits physically fill the cell on small screens)
EXTERIOR_RIGHT_1024 = 342.0

# Tabular `Formal436 BT` (`NumbersFont 12`) per-digit advance widths at AscentHeight=18 (ResX >= 1600).
# Measured directly from AoE3's TT1141M_.TTF: every digit 0-9 uses uniform tabular advance width
# so '112', '150', and '411' all get identical horizontal spacing and align vertically in a column.
DIGIT_ADVANCE_AT_18: Dict[str, float] = {
    "0": 9.2,
    "1": 9.2,
    "2": 9.2,
    "3": 9.2,
    "4": 9.2,
    "5": 9.2,
    "6": 9.2,
    "7": 9.2,
    "8": 9.2,
    "9": 9.2,
    ",": 4.2,
    "-": 6.5,
}

# Native AoE3 HUD color themes (default: pure crisp white matching AoE3's own Food/Wood/Coin digits)
THEMES: Dict[str, Dict[str, Any]] = {
    "classic_white": {
        "label": "AoE3 Classic White",
        "active": (255, 255, 255, 255),       # #FFFFFF exact native HUD white matching 411/112/150
        "export": (255, 255, 255, 255),       # #FFFFFF exact native HUD white for Export
        "xp": (255, 255, 255, 255),           # #FFFFFF exact native HUD white matching pop counter
        "zero": (214, 214, 214, 235),         # #D6D6D6 crisp soft white when +0/s
        "paused": (228, 224, 216, 225),       # #E4E0D8 soft warm white when paused
        "hover": (255, 246, 206, 255),        # #FFF6CE subtle highlight on mouse hover (clickable!)
        "flash": (255, 238, 160, 255),        # brief warm-white flash on click toggle (/s <-> /m)
        "hover_fill": (34, 21, 11, 115),      # subtle dark mahogany wash
        "hover_border": (156, 117, 66, 185),  # #9C7542 sampled HUD brass trim
        "badge_fill": (20, 11, 6, 234),
        "badge_border": (156, 117, 66, 235),
    },
    "classic_gold": {
        "label": "AoE3 Classic Gold",
        "active": (238, 220, 168, 255),       # #EEDCA8 warm antique parchment-gold
        "export": (240, 206, 134, 255),       # #F0CE86 warm brass gold for Asian Export
        "xp": (239, 227, 194, 255),           # #EFE3C2 soft sunlit parchment for XP
        "zero": (148, 134, 109, 200),         # #94866D muted bronze-taupe when 0
        "paused": (194, 174, 130, 210),       # #C2AE82 muted antique gold when paused
        "hover": (255, 247, 220, 255),        # #FFF7DC bright vellum highlight on hover
        "flash": (255, 255, 255, 255),        # crisp white click flash
        "hover_fill": (34, 21, 11, 115),      # subtle dark mahogany wash
        "hover_border": (156, 117, 66, 180),  # #9C7542 sampled HUD brass trim
        "badge_fill": (20, 11, 6, 234),
        "badge_border": (156, 117, 66, 235),
    },
    "classic_ivory": {
        "label": "AoE3 Classic Ivory",
        "active": (235, 229, 216, 245),       # #EBE5D8 crisp aged ivory matching white HUD digits
        "export": (239, 228, 198, 245),       # #EFE4C6 warm cream-gold for Export
        "xp": (239, 234, 217, 245),           # #EFEAD9 soft ivory for XP
        "zero": (140, 132, 120, 190),         # #8C8478 stone-ivory when 0
        "paused": (198, 190, 176, 205),       # #C6BEB0 muted parchment when paused
        "hover": (255, 255, 255, 255),        # #FFFFFF pure white hover
        "flash": (255, 255, 255, 255),
        "hover_fill": (34, 21, 11, 115),
        "hover_border": (156, 117, 66, 180),
        "badge_fill": (20, 11, 6, 234),
        "badge_border": (156, 117, 66, 235),
    },
    "de_sage": {
        "label": "Muted DE Sage",
        "active": (196, 223, 155, 255),       # #C4DF9B desaturated antique sage green
        "export": (232, 204, 136, 255),       # #E8CC88 warm antique gold for Export
        "xp": (191, 214, 210, 255),           # #BFD6D2 muted colonial slate-teal for XP
        "zero": (143, 132, 110, 195),         # #8F846E muted bronze-gray when 0
        "paused": (196, 180, 140, 205),       # #C4B48C muted gold when paused
        "hover": (238, 248, 220, 255),        # #EEF8DC soft sage-cream hover
        "flash": (255, 255, 255, 255),
        "hover_fill": (34, 21, 11, 115),
        "hover_border": (156, 117, 66, 180),
        "badge_fill": (20, 11, 6, 234),
        "badge_border": (156, 117, 66, 235),
    },
}
DEFAULT_THEME = "classic_white"


def get_theme(theme_name: Optional[str]) -> Dict[str, Any]:
    if theme_name in THEMES:
        return THEMES[str(theme_name)]
    return THEMES[DEFAULT_THEME]


# Backward-compatible aliases (defaulting to native AoE3 Classic Gold theme)
COLOR_ACTIVE = THEMES[DEFAULT_THEME]["active"]
COLOR_XP_ACTIVE = THEMES[DEFAULT_THEME]["xp"]
COLOR_EXPORT_ACTIVE = THEMES[DEFAULT_THEME]["export"]
COLOR_ZERO = THEMES[DEFAULT_THEME]["zero"]
COLOR_PAUSED = THEMES[DEFAULT_THEME]["paused"]
COLOR_HOVER = THEMES[DEFAULT_THEME]["hover"]
COLOR_FLASH = THEMES[DEFAULT_THEME]["flash"]

# Fallback lining-figure serif fonts if AoE3's own FONTS\Fonts.bar (Formal436 BT) isn't found.
# Intentionally excludes Georgia Bold (old-style descending digits 3,4,5 and tiny 0).
_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\cambriab.ttf",   # Cambria Bold (classic serif, lining tabular figures)
    r"C:\Windows\Fonts\palab.ttf",      # Palatino Linotype Bold
    r"C:\Windows\Fonts\timesbd.ttf",    # Times New Roman Bold
    r"C:\Windows\Fonts\seguisb.ttf",    # Segoe UI Semibold fallback
    r"C:\Windows\Fonts\arialbd.ttf",    # Arial Bold fallback
]
_COMPACT_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\arialnb.ttf",    # Arial Narrow Bold (ultra-crisp for tight 5-6 digit rows)
    r"C:\Windows\Fonts\bahnschrift.ttf",
    r"C:\Windows\Fonts\calibrib.ttf",   # Calibri Bold (clean narrow metrics)
    r"C:\Windows\Fonts\seguisb.ttf",    # Segoe UI Semibold
    r"C:\Windows\Fonts\cambriab.ttf",
]
_AOE3_DEFAULT_DIRS = [
    r"C:\Program Files (x86)\Age of Empires III - Complete Collection",
    r"C:\Program Files\Age of Empires III - Complete Collection",
    r"C:\Program Files (x86)\Steam\steamapps\common\Age Of Empires 3\bin",
    r"C:\Program Files (x86)\Microsoft Games\Age of Empires III",
]
_AOE3_REG_PATHS = [
    r"SOFTWARE\WOW6432Node\Microsoft\Microsoft Games\Age of Empires 3\1.0",
    r"SOFTWARE\Microsoft\Microsoft Games\Age of Empires 3\1.0",
    r"SOFTWARE\WOW6432Node\Microsoft\Microsoft Games\Age of Empires 3 Expansion Pack 2\1.0",
    r"SOFTWARE\WOW6432Node\Microsoft\Microsoft Games\Age of Empires 3 Expansion Pack\1.0",
]
_font_lock = threading.Lock()
_aoe3_font_bytes: Optional[bytes] = None
_aoe3_font_source: str = ""
_aoe3_font_checked_static: bool = False
_aoe3_font_checked_exes: set = set()
_aoe3_font_logged_source: Optional[str] = None
_font_path_cache: Optional[str] = None
_compact_font_path_cache: Optional[str] = None
_font_obj_cache: Dict[Tuple[bool, int, bool], ImageFont.FreeTypeFont] = {}


def _extract_ttf_from_fonts_bar(bar_path: str, target_name: str = "TT1141M_.TTF") -> Optional[bytes]:
    """
    Read-only in-memory extractor for AoE3's ESPN BAR v2 `FONTS\\Fonts.bar`.
    Uses seek() to read ONLY the entry table + the ~51 KB target font (never loads the 23.6 MB archive
    into RAM and never extracts or redistributes proprietary font files onto disk).
    """
    if not bar_path or not os.path.isfile(bar_path):
        return None
    try:
        file_size = os.path.getsize(bar_path)
        if file_size < 0x140:
            return None
        with open(bar_path, "rb") as f:
            f.seek(0x11C)
            hdr = f.read(4)
            if len(hdr) != 4:
                return None
            (table_off,) = struct.unpack("<I", hdr)
            if table_off < 0x120 or table_off >= file_size:
                return None
            table_len = file_size - table_off
            if table_len > 2 * 1024 * 1024:
                return None
            f.seek(table_off)
            table_data = f.read(table_len)

            needle = target_name.encode("utf-16-le")
            idx = table_data.find(needle)
            if idx < 0:
                # Case-insensitive fallback scan over ASCII UTF-16-LE filenames
                idx = table_data.lower().find(target_name.lower().encode("utf-16-le"))
            if idx < 32:
                return None

            entry_off, entry_size = struct.unpack_from("<2I", table_data, idx - 32)
            if entry_size < 1024 or entry_size > 5 * 1024 * 1024:
                return None
            if entry_off < 0x120 or entry_off + entry_size > table_off:
                return None

            f.seek(entry_off)
            ttf_bytes = f.read(entry_size)
            if len(ttf_bytes) != entry_size:
                return None
            if ttf_bytes[:4] not in (b"\x00\x01\x00\x00", b"OTTO", b"true"):
                return None

            # Verify Pillow/FreeType opens the in-memory font AND renders visible glyphs for rates
            test_font = ImageFont.truetype(io.BytesIO(ttf_bytes), 24)
            _ = test_font.getname()
            probe = Image.new("L", (160, 40), 0)
            pd = ImageDraw.Draw(probe)
            pd.text((4, 4), "(+0123.5/sm)", font=test_font, fill=255)
            lit = sum(1 for b in probe.tobytes() if b > 80)
            if lit < 60:
                return None
            return ttf_bytes
    except Exception:
        return None


def _get_registry_aoe3_dirs() -> List[str]:
    dirs: List[str] = []
    for subkey in _AOE3_REG_PATHS:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, subkey, 0, winreg.KEY_READ) as k:
                val, _ = winreg.QueryValueEx(k, "SetupPath")
                if isinstance(val, str) and val.strip():
                    dirs.append(val.strip())
        except Exception:
            continue
    return dirs


def load_aoe3_formal436_font(exe_path: str = "") -> Optional[bytes]:
    """
    Locate and load AoE3's native `Formal436 BT` (`TT1141M_.TTF`) strictly in-memory from
    the user's own local `FONTS\\Fonts.bar` archive. Caches bytes once loaded.
    """
    global _aoe3_font_bytes, _aoe3_font_source, _aoe3_font_checked_static, _aoe3_font_logged_source
    exe_norm = os.path.normcase(os.path.abspath(exe_path)) if exe_path else ""
    with _font_lock:
        if _aoe3_font_bytes is not None:
            return _aoe3_font_bytes
        if _aoe3_font_checked_static and (not exe_norm or exe_norm in _aoe3_font_checked_exes):
            return None

        candidate_dirs: List[str] = []
        if exe_norm:
            _aoe3_font_checked_exes.add(exe_norm)
            d = os.path.dirname(exe_norm)
            candidate_dirs.append(d)
            parent = os.path.dirname(d)
            if parent and parent != d:
                candidate_dirs.append(parent)
        if not _aoe3_font_checked_static:
            _aoe3_font_checked_static = True
            candidate_dirs.extend(_get_registry_aoe3_dirs())
            candidate_dirs.extend(_AOE3_DEFAULT_DIRS)

        seen_dirs = set()
        for base_dir in candidate_dirs:
            if not base_dir:
                continue
            key_d = os.path.normcase(base_dir)
            if key_d in seen_dirs:
                continue
            seen_dirs.add(key_d)
            bar_path = os.path.join(base_dir, "FONTS", "Fonts.bar")
            ttf = _extract_ttf_from_fonts_bar(bar_path)
            if ttf is not None:
                _aoe3_font_bytes = ttf
                _aoe3_font_source = f"Formal436 BT (in-memory from {bar_path})"
                _font_obj_cache.clear()
                if _aoe3_font_logged_source != _aoe3_font_source:
                    _aoe3_font_logged_source = _aoe3_font_source
                    diag_logger.record_event("font", f"Loaded native game font: {_aoe3_font_source} ({len(ttf)} B)")
                return _aoe3_font_bytes

        fallback = _find_best_font_path(compact=False)
        fb_tag = f"fallback:{os.path.basename(fallback) if fallback else 'default'}"
        if _aoe3_font_logged_source != fb_tag:
            _aoe3_font_logged_source = fb_tag
            diag_logger.record_event(
                "font",
                f"AoE3 Fonts.bar not located yet; using lining serif fallback ({fallback or 'PIL default'})",
            )
        return None


def is_native_game_font_loaded() -> bool:
    return _aoe3_font_bytes is not None


def get_loaded_font_info() -> str:
    if _aoe3_font_bytes is not None:
        return _aoe3_font_source
    fp = _find_best_font_path(compact=False)
    return f"Fallback ({os.path.basename(fp) if fp else 'PIL default'})"


def _find_best_font_path(compact: bool = False) -> str:
    global _font_path_cache, _compact_font_path_cache
    if compact:
        if _compact_font_path_cache is not None:
            return _compact_font_path_cache
        for p in _COMPACT_FONT_CANDIDATES:
            if os.path.isfile(p):
                _compact_font_path_cache = p
                return p
        _compact_font_path_cache = ""
        return ""
    if _font_path_cache is not None:
        return _font_path_cache
    for p in _FONT_CANDIDATES:
        if os.path.isfile(p):
            _font_path_cache = p
            return p
    _font_path_cache = ""
    return ""


def _get_font_with_style(px_size: int, compact: bool = False) -> Tuple[ImageFont.FreeTypeFont, int]:
    """
    Return `(font, stroke_width)` for 2x supersampled rendering.
    When rendering AoE3's native `Formal436 BT` Regular (`TT1141M_.TTF`), returns
    `stroke_width=1` (0.5px effective weight at 1x) to match `fonts3.xml` `Bold="true"`.
    """
    px_size = max(8, int(round(px_size)))
    if not compact and _aoe3_font_bytes is None and not _aoe3_font_checked_static:
        load_aoe3_formal436_font("")

    use_native = (not compact) and (_aoe3_font_bytes is not None)
    key = (bool(compact), px_size, use_native)
    cached = _font_obj_cache.get(key)
    if cached is not None:
        return cached, (1 if use_native else 0)

    f: Optional[ImageFont.FreeTypeFont] = None
    if use_native and _aoe3_font_bytes is not None:
        try:
            f = ImageFont.truetype(io.BytesIO(_aoe3_font_bytes), px_size)
        except Exception:
            f = None
            use_native = False

    if f is None:
        fp = _find_best_font_path(compact=compact)
        try:
            f = ImageFont.truetype(fp, px_size) if fp else ImageFont.load_default()
        except Exception:
            f = ImageFont.load_default()

    _font_obj_cache[(bool(compact), px_size, use_native)] = f
    return f, (1 if use_native else 0)


def _get_font(px_size: int, compact: bool = False) -> ImageFont.FreeTypeFont:
    f, _ = _get_font_with_style(px_size, compact=compact)
    return f


def aoe3_numbers_ascent_px(client_w: int) -> float:
    """Exact `<ResolutionOverride>` AscentHeight for `NumbersFont 12` from AoE3's `fonts3.xml`."""
    if client_w <= 800:
        return 9.0
    if client_w < 1280:
        return 12.0
    if client_w < 1600:
        return 14.0
    return 18.0


def estimate_aoe3_number_width_px(resource_value: float, client_w: int) -> float:
    """Estimate exact pixel width of AoE3's rendered white integer string (e.g. '686', '145820')."""
    val_int = max(0, int(math.floor(max(0.0, float(resource_value)) + 1e-6)))
    s = str(val_int)
    scale = aoe3_numbers_ascent_px(client_w) / 18.0
    # Base sum of tabular per-digit advances + slight drop-shadow overhang
    raw_w = sum(DIGIT_ADVANCE_AT_18.get(ch, 9.2) for ch in s) * scale
    return raw_w + max(1.5, 2.0 * scale)


_REF_BASELINE_TEXT = "(+034568/s)"
_REF_XHEIGHT_TEXT = "012"


def _measure_text_px(text: str, font_px: float, compact: bool = False) -> Tuple[int, int]:
    """Measure exact rendered pixel width/height using 2x supersampled font metrics & bold stroke."""
    f2, sw = _get_font_with_style(max(12, int(round(font_px * 2.0))), compact=compact)
    dummy = ImageDraw.Draw(Image.new("RGBA", (4, 4), (0, 0, 0, 0)))
    bbox = dummy.textbbox((0, 0), text, font=f2, stroke_width=sw)
    ref_bbox = dummy.textbbox((0, 0), _REF_BASELINE_TEXT, font=f2, stroke_width=sw)
    w = math.ceil((bbox[2] - bbox[0]) / 2.0)
    h = math.ceil(max(bbox[3] - bbox[1], ref_bbox[3] - ref_bbox[1]) / 2.0)
    return w, h


def build_rate_candidates(rate_per_sec: float, unit: str, is_xp: bool = False) -> List[str]:
    """
    Generate candidate strings ordered from richest to most compact so the label
    always stays cleanly inside the resource box without overlapping digits or borders.
    """
    r = max(0.0, float(rate_per_sec))
    prefix = "XP " if is_xp else ""

    if unit == "min":
        rpm = r * 60.0
        if rpm < 0.05:
            return [f"({prefix}+0/m)", f"(+0/m)", "(+0)"]
        if rpm >= 10000.0:
            k = rpm / 1000.0
            return [f"({prefix}+{k:.0f}k/m)", f"(+{k:.0f}k/m)", f"(+{k:.0f}k)"]
        if rpm >= 1000.0:
            k = rpm / 1000.0
            k_str = f"{k:.1f}".rstrip("0").rstrip(".")
            return [f"({prefix}+{k_str}k/m)", f"(+{k_str}k/m)", f"(+{k_str}k)", f"(+{int(round(k))}k)"]
        ri = int(round(rpm))
        return [f"({prefix}+{ri}/m)", f"(+{ri}/m)", f"(+{ri})"]
    else:
        if r < 0.05:
            return [f"({prefix}+0/s)", "(+0/s)", "(+0)"]
        if r >= 1000.0:
            k = r / 1000.0
            k_str = f"{k:.1f}".rstrip("0").rstrip(".")
            return [f"({prefix}+{k_str}k/s)", f"(+{k_str}k/s)", f"(+{k_str}k)"]
        if r >= 100.0:
            ri = int(round(r))
            return [f"({prefix}+{ri}/s)", f"(+{ri}/s)", f"(+{ri})"]
        if r >= 10.0:
            # Show 1 decimal when plenty of room, drop decimal when tight
            return [f"({prefix}+{r:.1f}/s)", f"(+{r:.1f}/s)", f"(+{int(round(r))}/s)", f"(+{int(round(r))})"]
        # < 10/s: precision really matters early game (e.g. +3.4/s, +0.8/s)
        r_round = int(round(r))
        return [f"({prefix}+{r:.1f}/s)", f"(+{r:.1f}/s)", f"(+{r:.1f})", f"(+{r_round})"]


def compute_row_layout(
    res_key: str,
    resource_value: float,
    rate_per_sec: float,
    unit: str,
    rect_1024: Tuple[float, float, float, float],
    client_w: int,
    client_h: int,
    nudge_x: int = 0,
    nudge_y: int = 0,
    max_font_px: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Compute exact client-relative `(x, y, w, h)`, chosen text, font_px, and overflow badge flag
    for a single resource row. Guarantees:
      - If rendered inside cell (`overflow=False`):
          `x >= num_end_x + gap_px` AND `x + w <= cell_right`
      - If extreme 6-7 digit count on a tiny window (`overflow=True`):
          clean mahogany micro-badge placed immediately outside the right golden panel border.
    """
    sx = client_w / 1024.0
    sy = client_h / 768.0
    x1, y1, x2, y2 = rect_1024

    box_left = x1 * sx
    box_right = x2 * sx
    box_top = y1 * sy
    box_bot = y2 * sy
    box_h = max(14.0, box_bot - box_top)
    # Match AoE3's vertical x-height midline measured directly on screen2.jpg (1080p '120'=+1.47*sy,
    # '133'=+1.3*sy, '686'=+1.1*sy) and live 768p capture ('411'/'112'/'150').
    row_cy = (box_top + box_bot) * 0.5 + (1.45 * sy)

    # Number left padding calibrated from screen2.jpg: 283*1.875=530.6, white digit starts at 534 (+3.4px)
    left_pad = max(2.0, 1.8 * sx)
    num_start_x = box_left + left_pad
    num_w = estimate_aoe3_number_width_px(resource_value, client_w)
    num_end_x = num_start_x + num_w

    # Clean breathing gap between white AoE3 digits and our '('
    gap_px = max(3.0, 2.8 * sx)
    min_gap_px = max(2.0, 1.6 * sx)
    pad_x = 2  # horizontal shadow + hit-area padding inside bitmap
    pad_y = 2

    # Ensure Formal436 BT probe ran once so base_font_px uses accurate optical scaling
    if _aoe3_font_bytes is None and not _aoe3_font_checked_static:
        load_aoe3_formal436_font("")

    # Base font size proportional to AoE3's own NumbersFont height (slightly sleeker so white totals stay primary).
    # Formal436 BT has a compact x-height relative to its em square (~0.56 vs ~0.70 for standard fonts),
    # so bump its em size moderately (~1.08x) to match AoE3's white digit height across 1080p & 768p.
    ascent = aoe3_numbers_ascent_px(client_w)
    native_boost = 1.08 if _aoe3_font_bytes is not None else 1.0
    base_font_px = max(9.0, min(18.0, ascent * 0.72 * (client_h / 1080.0 if client_h > 1080 else 1.0)))
    if client_w >= 1600 and client_h >= 900:
        base_font_px = max(11.5, min(16.5, 12.6 * (client_h / 1080.0)))
    elif client_w >= 1280:
        base_font_px = max(9.5, 10.2 * (client_h / 768.0))
    else:
        base_font_px = 9.0

    serif_base_px = min(20.0, base_font_px * native_boost)
    if max_font_px is not None and max_font_px > 0:
        serif_base_px = min(serif_base_px, float(max_font_px))
        base_font_px = min(base_font_px, float(max_font_px))
    min_font_px = max(7.4, min(base_font_px, serif_base_px) * 0.66)
    candidates = build_rate_candidates(rate_per_sec, unit, is_xp=False)

    # Remove duplicates preserving priority order
    seen = set()
    uniq_candidates = []
    for c in candidates:
        if c not in seen:
            seen.add(c)
            uniq_candidates.append(c)

    avail_full = box_right - (num_end_x + gap_px)
    avail_tight = box_right - (num_end_x + min_gap_px)

    chosen_text = uniq_candidates[-1]
    chosen_font = min_font_px
    chosen_compact = False
    chosen_tw, chosen_th = _measure_text_px(chosen_text, chosen_font, compact=False)
    chosen_gap = gap_px
    overflow = False

    # Pass 1: Authentic Formal436 BT (or lining serif fallback) at readable sizes (1-4 digits!)
    fitted = False
    serif_steps = [serif_base_px, serif_base_px * 0.92, serif_base_px * 0.84, serif_base_px * 0.77]
    compact_steps = [base_font_px, base_font_px * 0.92, base_font_px * 0.84, base_font_px * 0.78, min_font_px]

    for use_compact, steps in ((False, serif_steps), (True, compact_steps)):
        for cand in uniq_candidates:
            for fpx in steps:
                if fpx < min_font_px - 0.05:
                    continue
                tw, th = _measure_text_px(cand, fpx, compact=use_compact)
                if tw + pad_x * 2 <= avail_full:
                    chosen_text, chosen_font, chosen_compact = cand, fpx, use_compact
                    chosen_tw, chosen_th = tw, th
                    chosen_gap = gap_px
                    fitted = True
                    break
            if fitted:
                break
        if fitted:
            break

    # Pass 2: Try tight gap with compact narrow bold font (still guaranteed >= 2px clear of AoE3 digits!)
    if not fitted and avail_tight >= 18:
        for cand in uniq_candidates:
            for fpx in compact_steps:
                if fpx < min_font_px - 0.05:
                    continue
                tw, th = _measure_text_px(cand, fpx, compact=True)
                if tw + pad_x * 2 <= avail_tight:
                    chosen_text, chosen_font, chosen_compact = cand, fpx, True
                    chosen_tw, chosen_th = tw, th
                    chosen_gap = min_gap_px
                    fitted = True
                    break
            if fitted:
                break

    if fitted:
        win_w = chosen_tw + pad_x * 2 + 2
        win_h = max(int(math.ceil(chosen_th + pad_y * 2 + 2)), int(min(box_h - 2, chosen_th + 6)))
        win_x = int(math.ceil(num_end_x + chosen_gap))
        # Clamp strictly inside box_right (never crossing the golden vertical border!)
        if win_x + win_w > int(math.floor(box_right)):
            win_x = max(int(math.ceil(num_end_x + min_gap_px)), int(math.floor(box_right)) - win_w)
            win_w = max(1, int(math.floor(box_right)) - win_x)
        win_y = int(round(row_cy - win_h * 0.5))
    else:
        # Extreme overflow (e.g. 6-7 digits on tiny 1024x768 resolution):
        # Render a sleek native mahogany-and-bronze micro-badge right outside the golden vertical wall!
        overflow = True
        chosen_compact = True
        chosen_text = uniq_candidates[0]
        chosen_font = max(9.5, base_font_px * 0.88)
        chosen_tw, chosen_th = _measure_text_px(chosen_text, chosen_font, compact=True)
        win_w = chosen_tw + 10
        win_h = max(16, chosen_th + 6)
        win_x = int(round(EXTERIOR_RIGHT_1024 * sx))
        win_y = int(round(row_cy - win_h * 0.5))

    return {
        "key": res_key,
        "text": chosen_text,
        "font_px": round(chosen_font, 2),
        "compact_font": chosen_compact,
        "x": win_x + int(nudge_x),
        "y": win_y + int(nudge_y),
        "w": int(win_w),
        "h": int(win_h),
        "num_start_x": round(num_start_x, 1),
        "num_end_x": round(num_end_x, 1),
        "box_right": round(box_right, 1),
        "digits": len(str(max(0, int(math.floor(max(0.0, float(resource_value)) + 1e-6))))),
        "overflow": overflow,
    }


def harmonize_row_layouts(
    rows: Dict[str, Dict[str, Any]],
    values_and_rates: Dict[str, Tuple[float, float]],
    unit: str,
    panel_rects: Dict[str, Tuple[float, float, float, float]],
    client_w: int,
    client_h: int,
    nudge_x: int = 0,
    nudge_y: int = 0,
) -> Dict[str, Dict[str, Any]]:
    """
    Keep sibling non-overflow resource rows rendered at one uniform font size when using the
    same font style (e.g. prevents `(+0/s)` from looking bigger than `(+12.4/s)` or `(+3.5/s)`).
    If a single row had to shrink heavily due to a huge 6-digit resource total (>28% delta),
    other normal rows keep their clean size.
    """
    native_rows = [k for k, l in rows.items() if k != "xp" and not l.get("overflow") and not l.get("compact_font")]
    if len(native_rows) < 2:
        return rows
    sizes = [float(rows[k]["font_px"]) for k in native_rows]
    lo, hi = min(sizes), max(sizes)
    if hi - lo <= 0.15 or lo < hi * 0.72:
        return rows
    out = dict(rows)
    for k in native_rows:
        if float(out[k]["font_px"]) > lo + 0.1:
            val, rate = values_and_rates[k]
            out[k] = compute_row_layout(
                k, val, rate, unit, panel_rects[k], client_w, client_h,
                nudge_x=nudge_x, nudge_y=nudge_y, max_font_px=lo,
            )
    return out


def compute_xp_layout(
    xp_rate_per_sec: float,
    unit: str,
    client_w: int,
    client_h: int,
    nudge_x: int = 0,
    nudge_y: int = 0,
) -> Dict[str, Any]:
    """Place XP rate cleanly right beside the Home City flag & green XP bar (zero overlap with House icon or Pop)."""
    sx = client_w / 1024.0
    sy = client_h / 768.0
    x1, y1, x2, y2 = XP_LEFT_BOX_1024
    box_left = x1 * sx
    box_right = x2 * sx
    row_cy = ((y1 + y2) * 0.5) * sy
    max_w = max(16.0, box_right - box_left)

    if _aoe3_font_bytes is None and not _aoe3_font_checked_static:
        load_aoe3_formal436_font("")
    base_font_px = max(8.5, min(12.0, 10.5 * (client_h / 1080.0)))
    native_base_px = base_font_px * (1.06 if _aoe3_font_bytes is not None else 1.0)
    cands = build_rate_candidates(xp_rate_per_sec, unit, is_xp=False)
    chosen_text = cands[-1]
    chosen_font = max(6.8, base_font_px * 0.72)
    # Prefer keeping the full unit ('/s' or '/m'): try Formal436 BT first, then narrow compact bold
    for cand in cands:
        for use_compact, steps in (
            (False, (native_base_px, native_base_px * 0.90, native_base_px * 0.82)),
            (True, (base_font_px, base_font_px * 0.90, base_font_px * 0.80, max(6.8, base_font_px * 0.72))),
        ):
            for fpx in steps:
                if fpx < 6.7:
                    continue
                tw, th = _measure_text_px(cand, fpx, compact=use_compact)
                if tw + 4 <= max_w:
                    chosen_text, chosen_font = cand, fpx
                    win_w = min(int(math.ceil(max_w)), tw + 5)
                    win_h = max(13, th + 4)
                    win_x = int(round(box_left))
                    win_y = int(round(row_cy - win_h * 0.5))
                    return {
                        "key": "xp",
                        "text": chosen_text,
                        "font_px": round(chosen_font, 2),
                        "compact_font": use_compact,
                        "x": win_x + int(nudge_x),
                        "y": win_y + int(nudge_y),
                        "w": int(win_w),
                        "h": int(win_h),
                        "num_start_x": round(box_left, 1),
                        "num_end_x": round(box_left, 1),
                        "box_right": round(box_right, 1),
                        "digits": 0,
                        "overflow": False,
                    }
    tw, th = _measure_text_px(chosen_text, chosen_font, compact=True)
    win_w = min(int(max_w), tw + 6)
    win_h = max(13, th + 4)
    return {
        "key": "xp",
        "text": chosen_text,
        "font_px": round(chosen_font, 2),
        "compact_font": True,
        "x": int(round(box_left)) + int(nudge_x),
        "y": int(round(row_cy - win_h * 0.5)) + int(nudge_y),
        "w": int(win_w),
        "h": int(win_h),
        "num_start_x": round(box_left, 1),
        "num_end_x": round(box_left, 1),
        "box_right": round(box_right, 1),
        "digits": 0,
        "overflow": False,
    }


def render_rate_bitmap(
    text: str,
    w: int,
    h: int,
    font_px: float,
    color_rgba: Tuple[int, int, int, int],
    overflow_badge: bool = False,
    hovered: bool = False,
    clickable_hit_alpha: int = 8,
    compact_font: bool = False,
    theme_name: str = DEFAULT_THEME,
) -> Image.Image:
    """
    Render a 2x supersampled crisp anti-aliased RGBA image with AoE3's native `fonts3.xml`
    (+1, +1) dark drop-shadow and optional Formal436 BT faux-bold weight.
    Uses a constant reference string bbox so every row shares an identical vertical baseline.
    `clickable_hit_alpha` paints an imperceptible alpha (8/255 ≈ 3%) across the tight label
    so clicking anywhere on `(+12.4/s)` (even between strokes) triggers the toggle cleanly.
    """
    w = max(8, int(w))
    h = max(8, int(h))
    scale = 2
    sw, sh = w * scale, h * scale
    theme = get_theme(theme_name)

    bg_alpha = max(0, min(255, int(clickable_hit_alpha)))
    img = Image.new("RGBA", (sw, sh), (18, 10, 6, bg_alpha))
    draw = ImageDraw.Draw(img)

    if overflow_badge:
        # Native dark mahogany plate with sampled antique brass HUD border (#9C7542)
        draw.rounded_rectangle(
            [(1, 1), (sw - 2, sh - 2)],
            radius=6,
            fill=theme["badge_fill"],
            outline=theme["badge_border"],
            width=2,
        )
    elif hovered:
        # Subtle dark mahogany wash + antique brass hairline border signalling click-to-toggle
        draw.rounded_rectangle(
            [(0, 0), (sw - 1, sh - 1)],
            radius=4,
            fill=theme["hover_fill"],
            outline=theme["hover_border"],
            width=1,
        )

    font, stroke_w = _get_font_with_style(max(12, int(round(font_px * scale))), compact=compact_font)
    bbox = draw.textbbox((0, 0), text, font=font, stroke_width=stroke_w)
    ref_bbox = draw.textbbox((0, 0), _REF_BASELINE_TEXT, font=font, stroke_width=stroke_w)
    xh_bbox = draw.textbbox((0, 0), _REF_XHEIGHT_TEXT, font=font, stroke_width=stroke_w)
    tw = bbox[2] - bbox[0]

    if overflow_badge:
        tx = (sw - tw) / 2.0 - bbox[0]
    else:
        tx = 2.0 * scale - bbox[0]
    # Center the x-height digit midline ('012') on sh/2 so rate digits align dead-level with
    # AoE3's white resource digits, clamped safely so ascenders/descenders/shadow never clip.
    xh_mid = 0.5 * (xh_bbox[1] + xh_bbox[3])
    ty = (sh * 0.5) - xh_mid
    min_ty = 1.0 - min(bbox[1], ref_bbox[1])
    max_ty = (sh - 3.0) - max(bbox[3], ref_bbox[3])
    if min_ty <= max_ty:
        ty = max(min_ty, min(max_ty, ty))
    else:
        ty = (sh - (ref_bbox[3] - ref_bbox[1])) * 0.5 - ref_bbox[1]

    # Authentic AoE3 `fonts3.xml` crisp (+1, +1) drop shadow (no blurry 4-way glow)
    shadow_alpha = int(round(190 * (color_rgba[3] / 255.0)))
    shadow_main = (0, 0, 0, max(90, min(215, shadow_alpha)))
    draw.text(
        (tx + 2, ty + 2),
        text,
        font=font,
        fill=shadow_main,
        stroke_width=stroke_w,
        stroke_fill=shadow_main,
    )
    # Crisp foreground text (matching `Bold="true"` for Formal436 BT via stroke_width=1 at 2x)
    draw.text(
        (tx, ty),
        text,
        font=font,
        fill=color_rgba,
        stroke_width=stroke_w,
        stroke_fill=color_rgba,
    )

    return img.resize((w, h), Image.Resampling.LANCZOS)


def get_panel_rects_1024(
    show_villager_tasks: bool,
    civ_family: str,
    minimized_ui: bool,
) -> Dict[str, Tuple[float, float, float, float]]:
    fam = civ_family if civ_family in ("eur", "asi", "nat") else "eur"
    key = (bool(show_villager_tasks), fam, bool(minimized_ui))
    return PANEL_LAYOUTS_1024.get(key, PANEL_LAYOUTS_1024[(True, "eur", True)])


# ---------------------------------------------------------------------------
# Pure Win32 `UpdateLayeredWindow` Non-Activating Transparent Overlay Engine
# Private WinDLL instances prevent cross-module ctypes argtypes collisions!
# ---------------------------------------------------------------------------
_u32 = ctypes.WinDLL("user32")
_g32 = ctypes.WinDLL("gdi32")
_k32 = ctypes.WinDLL("kernel32")

WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
HWND_TOPMOST = -1
SWP_NOACTIVATE = 0x0010
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_SHOWWINDOW = 0x0040

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_SETCURSOR = 0x0020
WM_MOUSEACTIVATE = 0x0021
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_MOUSELEAVE = 0x02A3
MA_NOACTIVATE = 3
IDC_HAND = 32649
TME_LEAVE = 0x00000002

ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
BI_RGB = 0
DIB_RGB_COLORS = 0

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_long, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
if ctypes.sizeof(ctypes.c_void_p) == 8:
    LRESULT = ctypes.c_longlong
else:
    LRESULT = ctypes.c_long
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


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


class TRACKMOUSEEVENT(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("hwndTrack", wintypes.HWND),
        ("dwHoverTime", wintypes.DWORD),
    ]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]


_u32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_u32.DefWindowProcW.restype = LRESULT
_u32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
_u32.CreateWindowExW.restype = wintypes.HWND
_u32.UpdateLayeredWindow.argtypes = [
    wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT), ctypes.POINTER(SIZE),
    wintypes.HDC, ctypes.POINTER(wintypes.POINT), wintypes.COLORREF,
    ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD,
]
_u32.UpdateLayeredWindow.restype = wintypes.BOOL
_g32.CreateDIBSection.argtypes = [
    wintypes.HDC, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
]
_g32.CreateDIBSection.restype = wintypes.HBITMAP
_g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
_g32.SelectObject.restype = wintypes.HGDIOBJ
_g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_g32.DeleteDC.argtypes = [wintypes.HDC]
_u32.GetDC.argtypes = [wintypes.HWND]
_u32.GetDC.restype = wintypes.HDC
_u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
_g32.CreateCompatibleDC.argtypes = [wintypes.HDC]
_g32.CreateCompatibleDC.restype = wintypes.HDC
_u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
_u32.SetWindowPos.restype = wintypes.BOOL
_u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_u32.ShowWindow.restype = wintypes.BOOL
_u32.DestroyWindow.argtypes = [wintypes.HWND]
_u32.DestroyWindow.restype = wintypes.BOOL
_u32.GetForegroundWindow.argtypes = []
_u32.GetForegroundWindow.restype = wintypes.HWND
_u32.IsWindowVisible.argtypes = [wintypes.HWND]
_u32.IsWindowVisible.restype = wintypes.BOOL
_u32.IsIconic.argtypes = [wintypes.HWND]
_u32.IsIconic.restype = wintypes.BOOL
_u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_u32.GetWindowThreadProcessId.restype = wintypes.DWORD
_u32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_u32.GetClientRect.restype = wintypes.BOOL
_u32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
_u32.ClientToScreen.restype = wintypes.BOOL
_u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
_u32.GetWindowLongW.restype = ctypes.c_long
_u32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
_u32.FindWindowW.restype = wintypes.HWND
_u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_u32.PostMessageW.restype = wintypes.BOOL
_u32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
_u32.LoadCursorW.restype = wintypes.HANDLE
_u32.SetCursor.argtypes = [wintypes.HANDLE]
_u32.TrackMouseEvent.argtypes = [ctypes.POINTER(TRACKMOUSEEVENT)]
_k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
_k32.GetModuleHandleW.restype = wintypes.HMODULE
_k32.GetLastError.argtypes = []
_k32.GetLastError.restype = wintypes.DWORD

WM_APP_REENABLE = 0x8000 + 42  # Posted when user double-clicks shortcut while already running


def _pil_to_premultiplied_bgra(img: Image.Image) -> bytes:
    """Convert PIL RGBA image to top-down premultiplied BGRA bytes for UpdateLayeredWindow."""
    rgba = img.convert("RGBA")
    raw = rgba.tobytes()
    out = bytearray(len(raw))
    for i in range(0, len(raw), 4):
        a = raw[i + 3]
        if a == 255:
            out[i] = raw[i + 2]      # B
            out[i + 1] = raw[i + 1]  # G
            out[i + 2] = raw[i]      # R
            out[i + 3] = 255
        elif a > 0:
            out[i] = (raw[i + 2] * a) // 255
            out[i + 1] = (raw[i + 1] * a) // 255
            out[i + 2] = (raw[i] * a) // 255
            out[i + 3] = a
    return bytes(out)


def _upload_layered_bitmap(hwnd: int, img: Image.Image, screen_x: int, screen_y: int) -> bool:
    w, h = img.size
    if w <= 0 or h <= 0 or not hwnd:
        return False
    bgra = _pil_to_premultiplied_bgra(img)

    hdc_screen = _u32.GetDC(0)
    hdc_mem = _g32.CreateCompatibleDC(hdc_screen)
    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = w
    bmi.bmiHeader.biHeight = -h  # top-down DIB
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = BI_RGB
    bmi.bmiHeader.biSizeImage = len(bgra)

    bits_ptr = ctypes.c_void_p()
    hbmp = _g32.CreateDIBSection(hdc_mem, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits_ptr), None, 0)
    if not hbmp or not bits_ptr.value:
        _g32.DeleteDC(hdc_mem)
        _u32.ReleaseDC(0, hdc_screen)
        return False

    old_bmp = _g32.SelectObject(hdc_mem, hbmp)
    ctypes.memmove(bits_ptr.value, bgra, len(bgra))

    pt_dst = wintypes.POINT(int(screen_x), int(screen_y))
    sz = SIZE(w, h)
    pt_src = wintypes.POINT(0, 0)
    blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)

    ok = bool(
        _u32.UpdateLayeredWindow(
            hwnd, hdc_screen, ctypes.byref(pt_dst), ctypes.byref(sz),
            hdc_mem, ctypes.byref(pt_src), 0, ctypes.byref(blend), ULW_ALPHA,
        )
    )

    _g32.SelectObject(hdc_mem, old_bmp)
    _g32.DeleteObject(hbmp)
    _g32.DeleteDC(hdc_mem)
    _u32.ReleaseDC(0, hdc_screen)
    return ok


def find_aoe3_window_info(target_pid: int) -> Optional[Dict[str, Any]]:
    """
    Find the largest visible AoE3 main window belonging to `target_pid` and return its exact
    client area in physical screen coordinates, foreground state (accepting any foreground
    window owned by `target_pid`), and minimized state.
    """
    if not target_pid:
        return None
    best = [0, 0]  # [hwnd, client_area]

    def _cb(hwnd, _lp):
        if not _u32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == target_pid:
            rc = wintypes.RECT()
            _u32.GetClientRect(hwnd, ctypes.byref(rc))
            w = int(rc.right - rc.left)
            h = int(rc.bottom - rc.top)
            if w >= 320 and h >= 240 and (w * h) > best[1]:
                best[0] = int(hwnd)
                best[1] = w * h
        return True

    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    _u32.EnumWindows(enum_proc(_cb), 0)
    hwnd = best[0]
    if not hwnd:
        return None

    cc = wintypes.RECT()
    _u32.GetClientRect(hwnd, ctypes.byref(cc))
    pt = wintypes.POINT(0, 0)
    _u32.ClientToScreen(hwnd, ctypes.byref(pt))
    fg_raw = _u32.GetForegroundWindow()
    fg = int(fg_raw) if fg_raw else 0
    fg_pid = wintypes.DWORD(0)
    if fg:
        _u32.GetWindowThreadProcessId(fg, ctypes.byref(fg_pid))
    iconic = bool(_u32.IsIconic(hwnd))
    style = int(_u32.GetWindowLongW(hwnd, -16))  # GWL_STYLE
    has_caption = bool(style & 0x00C00000)

    return {
        "hwnd": hwnd,
        "client_x": int(pt.x),
        "client_y": int(pt.y),
        "client_w": int(cc.right - cc.left),
        "client_h": int(cc.bottom - cc.top),
        "is_foreground": (fg == hwnd or int(fg_pid.value) == int(target_pid)),
        "fg_hwnd": fg,
        "fg_pid": int(fg_pid.value),
        "is_minimized": iconic,
        "has_caption": has_caption,
    }


def notify_running_instance_reenable() -> bool:
    """Wake an existing AoE3Assistant instance to force-enable and refresh its overlay."""
    try:
        hwnd = _u32.FindWindowW(NativeRateOverlayManager.CLASS_NAME, "AoE3Rate_food")
        if hwnd:
            _u32.PostMessageW(hwnd, WM_APP_REENABLE, 0, 0)
            return True
    except Exception:
        pass
    return False


class NativeRateOverlayManager:
    """
    Manages the set of tiny non-activating layered overlay windows anchored directly
    beside Food, Wood, Coin, Export (Asian civs), and XP inside AoE3's native HUD.
    Clicking any label calls `on_toggle_unit()` without stealing focus from AoE3.
    """

    SLOTS = ("food", "wood", "coin", "export", "xp")
    CLASS_NAME = "AoE3NativeRateLabelWndClass_v2"

    def __init__(self, on_toggle_unit: Callable[[], None], on_reenable: Optional[Callable[[], None]] = None):
        self.on_toggle_unit = on_toggle_unit
        self.on_reenable = on_reenable
        self._lock = threading.Lock()
        self._running = False
        self._thread: Optional[threading.Thread] = None

        self._snapshot: Dict[str, Any] = {}
        self._config: Dict[str, Any] = dict(diag_logger.DEFAULT_CONFIG)
        self._enabled: bool = True

        self._hwnds: Dict[str, int] = {}
        self._hwnd_to_slot: Dict[int, str] = {}
        self._visible: Dict[str, bool] = {s: False for s in self.SLOTS}
        self._render_cache: Dict[str, Tuple[Any, ...]] = {}
        self._hovered_slot: Optional[str] = None
        self._flash_until: float = 0.0
        self._preview_until: float = 0.0
        self._last_topmost_ts: float = 0.0
        self._last_hide_reason: str = ""
        self._last_ulw_err_ts: float = 0.0
        self._fullscreen_suspected: bool = False
        self._wndproc_ref = None
        self._hand_cursor = _u32.LoadCursorW(None, ctypes.c_void_p(IDC_HAND))

        self._last_layout_diag: Dict[str, Any] = {}
        self._last_layout_log_key: Tuple[Any, ...] = ()
        self._warned_fullscreen = False

    def trigger_test_preview(self, seconds: float = 5.0) -> None:
        """Show sample native rate labels for `seconds` so the user can verify font/color/position anytime."""
        with self._lock:
            self._preview_until = time.time() + max(1.0, float(seconds))
            self._render_cache.clear()
        diag_logger.record_event("overlay", f"Triggered {seconds:.1f}s overlay test preview")

    def invalidate_cache(self) -> None:
        with self._lock:
            self._render_cache.clear()

    def is_fullscreen_suspected(self) -> bool:
        return self._fullscreen_suspected

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="AoE3NativeOverlay")
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    def update_state(self, snapshot: Dict[str, Any], config: Dict[str, Any], enabled: bool = True) -> None:
        with self._lock:
            self._snapshot = dict(snapshot) if snapshot else {}
            self._config = dict(config) if config else dict(diag_logger.DEFAULT_CONFIG)
            # Resource rates are locked ALWAYS ON during an active match (never removable by hotkey/config)
            self._enabled = True

    def get_layout_diagnostics(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._last_layout_diag)

    def _wnd_proc(self, hwnd, msg, wp, lp):
        if msg == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE
        if msg == WM_SETCURSOR:
            if self._hand_cursor:
                _u32.SetCursor(self._hand_cursor)
                return 1
        if msg == WM_MOUSEMOVE:
            slot = self._hwnd_to_slot.get(int(hwnd))
            if self._hovered_slot != slot:
                self._hovered_slot = slot
                tme = TRACKMOUSEEVENT(ctypes.sizeof(TRACKMOUSEEVENT), TME_LEAVE, hwnd, 0)
                _u32.TrackMouseEvent(ctypes.byref(tme))
            return 0
        if msg == WM_MOUSELEAVE:
            slot = self._hwnd_to_slot.get(int(hwnd))
            if self._hovered_slot == slot:
                self._hovered_slot = None
            return 0
        if msg == WM_LBUTTONDOWN:
            return 0
        if msg == WM_LBUTTONUP:
            self._flash_until = time.time() + 0.18
            try:
                self.on_toggle_unit()
            except Exception as exc:
                diag_logger.record_event("overlay", f"Toggle unit callback error: {exc}", level="WARNING")
            return 0
        if msg == WM_APP_REENABLE:
            self._render_cache.clear()
            self._flash_until = time.time() + 0.25
            if callable(self.on_reenable):
                try:
                    self.on_reenable()
                except Exception:
                    pass
            return 0
        if msg == WM_DESTROY:
            return 0
        return _u32.DefWindowProcW(hwnd, msg, wp, lp)

    def _create_windows(self) -> bool:
        hinst = _k32.GetModuleHandleW(None)
        self._wndproc_ref = WNDPROC(self._wnd_proc)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.hCursor = self._hand_cursor
        wc.lpszClassName = self.CLASS_NAME
        _u32.RegisterClassExW(ctypes.byref(wc))

        ex_style = WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        for slot in self.SLOTS:
            hwnd = _u32.CreateWindowExW(
                ex_style, self.CLASS_NAME, f"AoE3Rate_{slot}", WS_POPUP,
                0, 0, 10, 10, None, None, hinst, None,
            )
            if hwnd:
                self._hwnds[slot] = int(hwnd)
                self._hwnd_to_slot[int(hwnd)] = slot
                _u32.ShowWindow(hwnd, SW_HIDE)
        diag_logger.record_event("overlay", f"Created {len(self._hwnds)} Win32 native layered overlay windows")
        return bool(self._hwnds)

    def _hide_all(self, reason: str = "") -> None:
        for slot, hwnd in self._hwnds.items():
            if self._visible.get(slot):
                _u32.ShowWindow(hwnd, SW_HIDE)
                self._visible[slot] = False
        if reason and reason != self._last_hide_reason:
            self._last_hide_reason = reason
            diag_logger.record_event("overlay", f"Overlay hidden: {reason}")

    def _hide_slot(self, slot: str) -> None:
        hwnd = self._hwnds.get(slot)
        if hwnd and self._visible.get(slot):
            _u32.ShowWindow(hwnd, SW_HIDE)
            self._visible[slot] = False

    def _tick_render(self) -> None:
        now = time.time()
        with self._lock:
            snap = dict(self._snapshot)
            cfg = dict(self._config)
            enabled = self._enabled
            previewing = now < self._preview_until

        if previewing:
            # Render clear sample values over AoE3 window (if open) or primary screen bottom-left
            pid = int(snap.get("pid") or 0)
            win = find_aoe3_window_info(pid) if pid else None
            if not win or win["is_minimized"] or win["client_w"] < 640 or win["client_h"] < 480:
                sw = int(_u32.GetSystemMetrics(0)) or 1920
                sh = int(_u32.GetSystemMetrics(1)) or 1080
                win = {
                    "hwnd": 0, "client_x": 0, "client_y": 0, "client_w": sw, "client_h": sh,
                    "is_foreground": True, "is_minimized": False, "has_caption": True,
                }
            snap = dict(snap)
            snap.setdefault("ui_minimized", True)
            snap.setdefault("ui_show_villager_tasks", True)
            snap.setdefault("civ_family", "eur")
            snap["in_match"] = True
            snap["is_paused"] = False
            snap["food"], snap["wood"], snap["coin"], snap["export"] = 411.0, 112.0, 150.0, 0.0
            snap["food_per_sec"], snap["wood_per_sec"], snap["coin_per_sec"], snap["export_per_sec"], snap["xp_per_sec"] = 3.5, 0.5, 0.0, 0.0, 1.9
        else:
            if not snap.get("in_match"):
                self._hide_all(f"not_in_match (state={snap.get('match_state', 'UNKNOWN')})")
                return

            pid = int(snap.get("pid") or 0)
            win = find_aoe3_window_info(pid)
            if not win:
                self._hide_all(f"window_not_found (pid={pid})")
                return
            if win["is_minimized"]:
                self._hide_all(f"window_minimized (hwnd={win['hwnd']})")
                return
            if win["client_w"] < 640 or win["client_h"] < 480:
                self._hide_all(f"window_too_small ({win['client_w']}x{win['client_h']})")
                return

            # Warn once in log if user has exclusive fullscreen enabled in AoE3 profile
            self._fullscreen_suspected = (not snap.get("ui_windowed", True)) and (not win["has_caption"])
            if self._fullscreen_suspected and not self._warned_fullscreen:
                self._warned_fullscreen = True
                diag_logger.record_event(
                    "overlay",
                    "AoE3 appears to have optiongrfxwindowmode=false (exclusive fullscreen). "
                    "If native overlay labels aren't visible on top of DirectX 9 fullscreen, "
                    "enable 'Window Mode' in AoE3 Help & Tools -> Options -> Graphics Options.",
                    level="WARNING",
                )

            # Check foreground: allow ANY window belonging to AoE3's PID OR our own overlay label (during click)
            fg_raw = _u32.GetForegroundWindow()
            fg = int(fg_raw) if fg_raw else 0
            if not win["is_foreground"] and fg not in self._hwnd_to_slot:
                self._hide_all(f"not_foreground (aoe3_pid={pid} fg_pid={win.get('fg_pid', 0)})")
                return

        self._last_hide_reason = ""
        cw, ch = win["client_w"], win["client_h"]
        cx, cy = win["client_x"], win["client_y"]

        # Load AoE3's native Formal436 BT font in-memory once exe_path is known
        exe_path = str(snap.get("exe_path") or "")
        if not is_native_game_font_loaded():
            load_aoe3_formal436_font(exe_path)
        native_font_ready = is_native_game_font_loaded()

        ui_mode = cfg.get("ui_mode", "auto")
        minimized_ui = bool(snap.get("ui_minimized", True)) if ui_mode == "auto" else (ui_mode == "min")
        vt_mode = cfg.get("villager_tasks_mode", "auto")
        show_vt = bool(snap.get("ui_show_villager_tasks", True)) if vt_mode == "auto" else (vt_mode == "on")
        civ_fam = snap.get("civ_family", "eur")
        unit = cfg.get("rate_unit", "sec")
        theme_name = str(cfg.get("theme", DEFAULT_THEME))
        if theme_name not in THEMES:
            theme_name = DEFAULT_THEME
        theme = THEMES[theme_name]
        nudge_x = int(cfg.get("nudge_x", 0))
        nudge_y = int(cfg.get("nudge_y", 0))
        show_xp = bool(cfg.get("show_xp_rate", True))
        is_paused = bool(snap.get("is_paused", False))
        flashing = time.time() < self._flash_until

        panel_rects = get_panel_rects_1024(show_vt, civ_fam, minimized_ui)
        active_layouts: Dict[str, Dict[str, Any]] = {}
        vals_and_rates: Dict[str, Tuple[float, float]] = {}

        for rk in ("food", "wood", "coin", "export"):
            if rk not in panel_rects:
                self._hide_slot(rk)
                continue
            val = float(snap.get(rk, 0.0) or 0.0)
            rate = float(snap.get(f"{rk}_per_sec", 0.0) or 0.0)
            vals_and_rates[rk] = (val, rate)
            lay = compute_row_layout(rk, val, rate, unit, panel_rects[rk], cw, ch, nudge_x, nudge_y)
            active_layouts[rk] = lay

        active_layouts = harmonize_row_layouts(
            active_layouts, vals_and_rates, unit, panel_rects, cw, ch, nudge_x, nudge_y
        )

        if show_xp:
            xp_rate = float(snap.get("xp_per_sec", 0.0) or 0.0)
            active_layouts["xp"] = compute_xp_layout(xp_rate, unit, cw, ch, nudge_x, nudge_y)
        else:
            self._hide_slot("xp")

        reassert_topmost = (now - self._last_topmost_ts) >= 1.2
        if reassert_topmost:
            self._last_topmost_ts = now

        for slot, lay in active_layouts.items():
            hwnd = self._hwnds.get(slot)
            if not hwnd:
                continue
            rate_val = float(snap.get(f"{slot}_per_sec", 0.0) or 0.0)
            hovered = (self._hovered_slot == slot)
            if flashing:
                color = theme["flash"]
            elif hovered:
                color = theme["hover"]
            elif is_paused:
                color = theme["paused"]
            elif rate_val < 0.05:
                color = theme["zero"]
            elif slot == "xp":
                color = theme["xp"]
            elif slot == "export":
                color = theme["export"]
            else:
                color = theme["active"]

            sx = cx + lay["x"]
            sy = cy + lay["y"]
            is_compact = bool(lay.get("compact_font", False))
            cache_key = (
                lay["text"], lay["w"], lay["h"], lay["font_px"], is_compact,
                theme_name, native_font_ready, color, lay["overflow"], hovered, sx, sy,
            )
            if self._render_cache.get(slot) != cache_key:
                bmp = render_rate_bitmap(
                    lay["text"], lay["w"], lay["h"], lay["font_px"],
                    color, overflow_badge=lay["overflow"], hovered=hovered,
                    compact_font=is_compact, theme_name=theme_name,
                )
                ok = _upload_layered_bitmap(hwnd, bmp, sx, sy)
                if ok:
                    self._render_cache[slot] = cache_key
                elif now - self._last_ulw_err_ts >= 5.0:
                    self._last_ulw_err_ts = now
                    err = int(_k32.GetLastError())
                    diag_logger.record_event(
                        "overlay",
                        f"UpdateLayeredWindow failed for slot={slot} size={lay['w']}x{lay['h']}@({sx},{sy}) winerr={err}",
                        level="WARNING",
                    )

            if not self._visible.get(slot):
                _u32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                _u32.SetWindowPos(
                    hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                    SWP_NOACTIVATE | SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW,
                )
                self._visible[slot] = True
            elif reassert_topmost:
                # Re-assert TOPMOST periodically so DX9 windowed/borderless AoE3 never slips over our labels
                _u32.SetWindowPos(
                    hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                    SWP_NOACTIVATE | SWP_NOMOVE | SWP_NOSIZE,
                )

        # Store latest geometry for diagnostic report & log on resolution/layout change
        diag = {
            "window": win,
            "panel_key": f"vt={show_vt},fam={civ_fam},min={minimized_ui}",
            "unit": unit,
            "theme": theme_name,
            "font": get_loaded_font_info(),
            "nudge": [nudge_x, nudge_y],
            "slots": active_layouts,
        }
        with self._lock:
            self._last_layout_diag = diag

        log_key = (cw, ch, cx, cy, show_vt, civ_fam, minimized_ui, unit, theme_name, native_font_ready, nudge_x, nudge_y)
        if log_key != self._last_layout_log_key:
            self._last_layout_log_key = log_key
            diag_logger.record_event(
                "overlay",
                f"Anchored native overlay | client={cw}x{ch}@({cx},{cy}) panel=({show_vt},{civ_fam},{minimized_ui}) "
                f"unit=/{unit} theme={theme_name} font={get_loaded_font_info()} nudge=({nudge_x},{nudge_y}) food={active_layouts.get('food')}",
            )

    def _run_loop(self) -> None:
        if not self._create_windows():
            return
        msg = wintypes.MSG()
        last_render = 0.0
        try:
            while self._running:
                while _u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):  # PM_REMOVE = 1
                    _u32.TranslateMessage(ctypes.byref(msg))
                    _u32.DispatchMessageW(ctypes.byref(msg))
                now = time.time()
                if now - last_render >= 0.08:  # ~12 Hz lightweight position/hover check (dirty-cached!)
                    last_render = now
                    try:
                        self._tick_render()
                    except Exception as exc:
                        diag_logger.record_event("overlay", f"Tick render error: {exc}", level="WARNING")
                time.sleep(0.025)
        finally:
            self._hide_all()
            for hwnd in self._hwnds.values():
                try:
                    _u32.DestroyWindow(hwnd)
                except Exception:
                    pass
            self._hwnds.clear()
            self._hwnd_to_slot.clear()
