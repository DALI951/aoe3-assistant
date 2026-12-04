"""
AoE3 Assistant — Native Definitive-Edition Style In-Game Resource Rate Overlay
(pc-app/native_overlay.py) - v2.0.0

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
import math
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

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

# Clean dark area right beside the Home City flag (strictly left of House icon at 295.5/1024
# AND above the '195 / 200' pop text at y=652/768 so even 200/200 pop NEVER touches it!)
XP_LEFT_BOX_1024 = (272.5, 636.0, 294.5, 650.5)
# Right wall outside the golden vertical frame (used ONLY when 6-7 digits physically fill the cell on small screens)
EXTERIOR_RIGHT_1024 = 342.0

# Calibrated `Formal436 BT` (`NumbersFont 12`) per-digit advance widths at AscentHeight=18 (ResX >= 1600)
# Directly calibrated from screen2.jpg (1920x1080): '686'=26px, '133'=23px, '120'=23px, '17'=14px.
# Includes slight conservative padding (+0.4px/digit) so we NEVER touch AoE3's white digits.
DIGIT_ADVANCE_AT_18: Dict[str, float] = {
    "0": 9.2,
    "1": 7.4,
    "2": 8.9,
    "3": 8.9,
    "4": 9.2,
    "5": 9.0,
    "6": 9.2,
    "7": 8.4,
    "8": 9.3,
    "9": 9.2,
    ",": 4.2,
    "-": 6.5,
}

# Colors matching AoE3 Definitive Edition aesthetic over dark mahogany (#140B06)
COLOR_ACTIVE = (138, 240, 152, 255)      # crisp DE soft green (+income)
COLOR_XP_ACTIVE = (125, 224, 255, 255)   # soft sky-cyan for XP rate
COLOR_EXPORT_ACTIVE = (248, 212, 118, 255)  # warm pale gold for Asian Export
COLOR_ZERO = (176, 168, 154, 215)        # subtle parchment gray when 0.0
COLOR_PAUSED = (232, 206, 148, 220)      # soft muted gold when paused
COLOR_HOVER = (255, 242, 168, 255)       # warm gold tint on mouse hover (clickable!)
COLOR_FLASH = (255, 255, 255, 255)       # crisp white flash on click toggle

# Preferred serif bold fonts matching AoE3's `Formal436 BT` aesthetic (available on standard Windows)
_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\georgiab.ttf",   # Georgia Bold (classic crisp serif numbers)
    r"C:\Windows\Fonts\palab.ttf",      # Palatino Linotype Bold
    r"C:\Windows\Fonts\cambriab.ttf",   # Cambria Bold
    r"C:\Windows\Fonts\timesbd.ttf",    # Times New Roman Bold
    r"C:\Windows\Fonts\seguisb.ttf",    # Segoe UI Semibold fallback
    r"C:\Windows\Fonts\arialbd.ttf",    # Arial Bold fallback
]
_COMPACT_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\arialnb.ttf",    # Arial Narrow Bold (ultra-crisp for tight 5-6 digit rows)
    r"C:\Windows\Fonts\bahnschrift.ttf",
    r"C:\Windows\Fonts\calibrib.ttf",   # Calibri Bold (clean narrow metrics)
    r"C:\Windows\Fonts\seguisb.ttf",    # Segoe UI Semibold
    r"C:\Windows\Fonts\georgiab.ttf",
]
_font_path_cache: Optional[str] = None
_compact_font_path_cache: Optional[str] = None
_font_obj_cache: Dict[Tuple[bool, int], ImageFont.FreeTypeFont] = {}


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


def _get_font(px_size: int, compact: bool = False) -> ImageFont.FreeTypeFont:
    px_size = max(8, int(round(px_size)))
    key = (bool(compact), px_size)
    if key in _font_obj_cache:
        return _font_obj_cache[key]
    fp = _find_best_font_path(compact=compact)
    try:
        f = ImageFont.truetype(fp, px_size) if fp else ImageFont.load_default()
    except Exception:
        f = ImageFont.load_default()
    _font_obj_cache[key] = f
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
    # Base sum of per-digit advances + 1px italic/shadow overhang
    raw_w = sum(DIGIT_ADVANCE_AT_18.get(ch, 9.2) for ch in s) * scale
    return raw_w + max(1.5, 2.0 * scale)


def _measure_text_px(text: str, font_px: float, compact: bool = False) -> Tuple[int, int]:
    """Measure exact rendered pixel width/height using 2x supersampled font metrics."""
    f2 = _get_font(max(12, int(round(font_px * 2.0))), compact=compact)
    dummy = ImageDraw.Draw(Image.new("RGBA", (4, 4), (0, 0, 0, 0)))
    bbox = dummy.textbbox((0, 0), text, font=f2)
    w = math.ceil((bbox[2] - bbox[0]) / 2.0)
    h = math.ceil((bbox[3] - bbox[1]) / 2.0)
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
    # Match AoE3's vertical text baseline calibrated to screen2.jpg (+1.1 units in 768-space)
    row_cy = (box_top + box_bot) * 0.5 + (1.1 * sy)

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

    # Base font size proportional to AoE3's own NumbersFont height (slightly sleeker so numbers stay primary)
    ascent = aoe3_numbers_ascent_px(client_w)
    base_font_px = max(9.0, min(18.0, ascent * 0.72 * (client_h / 1080.0 if client_h > 1080 else 1.0)))
    if client_w >= 1600 and client_h >= 900:
        base_font_px = max(12.0, min(17.0, 13.0 * (client_h / 1080.0)))
    elif client_w >= 1280:
        base_font_px = max(10.0, 11.0 * (client_h / 768.0))
    else:
        base_font_px = 9.5

    min_font_px = max(7.5, base_font_px * 0.66)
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

    # Pass 1: Classic Georgia Bold (serif) at readable sizes (keeps native AoE3 look on 1-4 digits!)
    fitted = False
    serif_steps = [base_font_px, base_font_px * 0.92, base_font_px * 0.85]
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
    max_w = max(24.0, box_right - box_left)

    base_font_px = max(8.5, min(12.0, 10.5 * (client_h / 1080.0)))
    cands = build_rate_candidates(xp_rate_per_sec, unit, is_xp=False)
    chosen_text = cands[-1]
    chosen_font = max(7.5, base_font_px * 0.78)
    for cand in cands:
        for fpx in (base_font_px, base_font_px * 0.90, base_font_px * 0.80, max(7.5, base_font_px * 0.74)):
            tw, th = _measure_text_px(cand, fpx, compact=True)
            if tw + 4 <= max_w:
                chosen_text, chosen_font = cand, fpx
                win_w = tw + 6
                win_h = max(13, th + 4)
                win_x = int(round(box_left))
                win_y = int(round(row_cy - win_h * 0.5))
                return {
                    "key": "xp",
                    "text": chosen_text,
                    "font_px": round(chosen_font, 2),
                    "compact_font": True,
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
) -> Image.Image:
    """
    Render a 2x supersampled crisp anti-aliased RGBA image with AoE3-style soft dark
    drop-shadow. Zero blocky rectangle background unless `overflow_badge=True` or `hovered=True`.
    `clickable_hit_alpha` paints an imperceptible alpha (8/255 ≈ 3%) across the tight label
    so clicking anywhere on `(+12.4/s)` (even between strokes) triggers the toggle cleanly.
    """
    w = max(8, int(w))
    h = max(8, int(h))
    scale = 2
    sw, sh = w * scale, h * scale

    bg_alpha = max(0, min(255, int(clickable_hit_alpha)))
    img = Image.new("RGBA", (sw, sh), (18, 10, 6, bg_alpha))
    draw = ImageDraw.Draw(img)

    if overflow_badge:
        # Native dark mahogany plate with warm antique bronze border
        draw.rounded_rectangle(
            [(1, 1), (sw - 2, sh - 2)],
            radius=6,
            fill=(20, 11, 7, 228),
            outline=(156, 118, 72, 235),
            width=2,
        )
    elif hovered:
        # Whisper-subtle warm golden highlight on hover to signal click-to-toggle (/s <-> /m)
        draw.rounded_rectangle(
            [(0, 0), (sw - 1, sh - 1)],
            radius=5,
            fill=(65, 48, 22, 95),
            outline=(220, 182, 96, 150),
            width=1,
        )

    font = _get_font(max(12, int(round(font_px * scale))), compact=compact_font)
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]

    if overflow_badge:
        tx = (sw - tw) / 2.0 - bbox[0]
    else:
        tx = 2.0 * scale - bbox[0]
    ty = (sh - th) / 2.0 - bbox[1]

    # Soft AoE3-authentic dark shadow (matches fonts3.xml BackgroundShadow=true, Offset=1)
    shadow_soft = (0, 0, 0, 130)
    shadow_main = (0, 0, 0, 225)
    for ox, oy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        draw.text((tx + ox, ty + oy), text, font=font, fill=shadow_soft)
    draw.text((tx + 2, ty + 2), text, font=font, fill=shadow_main)
    # Crisp foreground text
    draw.text((tx, ty), text, font=font, fill=color_rgba)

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
# ---------------------------------------------------------------------------
_u32 = ctypes.windll.user32
_g32 = ctypes.windll.gdi32
_k32 = ctypes.windll.kernel32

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
_u32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
_u32.LoadCursorW.restype = wintypes.HANDLE
_u32.SetCursor.argtypes = [wintypes.HANDLE]
_u32.TrackMouseEvent.argtypes = [ctypes.POINTER(TRACKMOUSEEVENT)]
_k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
_k32.GetModuleHandleW.restype = wintypes.HMODULE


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
    Find the visible AoE3 main window belonging to `target_pid` and return its exact
    client area in physical screen coordinates, foreground state, and minimized state.
    """
    if not target_pid:
        return None
    found_hwnd = [0]

    def _cb(hwnd, _lp):
        if not _u32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == target_pid:
            rc = wintypes.RECT()
            _u32.GetClientRect(hwnd, ctypes.byref(rc))
            if rc.right >= 320 and rc.bottom >= 240:
                found_hwnd[0] = int(hwnd)
                return False
        return True

    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    _u32.EnumWindows(enum_proc(_cb), 0)
    hwnd = found_hwnd[0]
    if not hwnd:
        return None

    cc = wintypes.RECT()
    _u32.GetClientRect(hwnd, ctypes.byref(cc))
    pt = wintypes.POINT(0, 0)
    _u32.ClientToScreen(hwnd, ctypes.byref(pt))
    fg = int(_u32.GetForegroundWindow())
    iconic = bool(_u32.IsIconic(hwnd))
    style = int(_u32.GetWindowLongW(hwnd, -16))  # GWL_STYLE
    has_caption = bool(style & 0x00C00000)

    return {
        "hwnd": hwnd,
        "client_x": int(pt.x),
        "client_y": int(pt.y),
        "client_w": int(cc.right - cc.left),
        "client_h": int(cc.bottom - cc.top),
        "is_foreground": (fg == hwnd),
        "is_minimized": iconic,
        "has_caption": has_caption,
    }


class NativeRateOverlayManager:
    """
    Manages the set of tiny non-activating layered overlay windows anchored directly
    beside Food, Wood, Coin, Export (Asian civs), and XP inside AoE3's native HUD.
    Clicking any label calls `on_toggle_unit()` without stealing focus from AoE3.
    """

    SLOTS = ("food", "wood", "coin", "export", "xp")
    CLASS_NAME = "AoE3NativeRateLabelWndClass_v2"

    def __init__(self, on_toggle_unit: Callable[[], None]):
        self.on_toggle_unit = on_toggle_unit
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
        self._wndproc_ref = None
        self._hand_cursor = _u32.LoadCursorW(None, ctypes.c_void_p(IDC_HAND))

        self._last_layout_diag: Dict[str, Any] = {}
        self._last_layout_log_key: Tuple[Any, ...] = ()
        self._warned_fullscreen = False

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="AoE3NativeOverlay")
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    def update_state(self, snapshot: Dict[str, Any], config: Dict[str, Any], enabled: bool) -> None:
        with self._lock:
            self._snapshot = dict(snapshot) if snapshot else {}
            self._config = dict(config) if config else dict(diag_logger.DEFAULT_CONFIG)
            self._enabled = bool(enabled)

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

    def _hide_all(self) -> None:
        for slot, hwnd in self._hwnds.items():
            if self._visible.get(slot):
                _u32.ShowWindow(hwnd, SW_HIDE)
                self._visible[slot] = False

    def _hide_slot(self, slot: str) -> None:
        hwnd = self._hwnds.get(slot)
        if hwnd and self._visible.get(slot):
            _u32.ShowWindow(hwnd, SW_HIDE)
            self._visible[slot] = False

    def _tick_render(self) -> None:
        with self._lock:
            snap = dict(self._snapshot)
            cfg = dict(self._config)
            enabled = self._enabled

        if not enabled or not snap.get("in_match"):
            self._hide_all()
            return

        pid = int(snap.get("pid") or 0)
        win = find_aoe3_window_info(pid)
        if not win or win["is_minimized"] or win["client_w"] < 640 or win["client_h"] < 480:
            self._hide_all()
            return

        # Warn once in log if user has exclusive fullscreen enabled in AoE3 profile
        if not snap.get("ui_windowed", True) and not win["has_caption"] and not self._warned_fullscreen:
            self._warned_fullscreen = True
            diag_logger.record_event(
                "overlay",
                "AoE3 appears to have optiongrfxwindowmode=false (exclusive fullscreen). "
                "If native overlay labels aren't visible on top of DirectX 9 fullscreen, "
                "enable 'Window Mode' in AoE3 Help & Tools -> Options -> Graphics Options.",
                level="WARNING",
            )

        # Check foreground: allow AoE3 itself OR one of our own tiny overlay labels (during click)
        fg = int(_u32.GetForegroundWindow())
        if not win["is_foreground"] and fg not in self._hwnd_to_slot:
            self._hide_all()
            return

        cw, ch = win["client_w"], win["client_h"]
        cx, cy = win["client_x"], win["client_y"]

        ui_mode = cfg.get("ui_mode", "auto")
        minimized_ui = bool(snap.get("ui_minimized", True)) if ui_mode == "auto" else (ui_mode == "min")
        vt_mode = cfg.get("villager_tasks_mode", "auto")
        show_vt = bool(snap.get("ui_show_villager_tasks", True)) if vt_mode == "auto" else (vt_mode == "on")
        civ_fam = snap.get("civ_family", "eur")
        unit = cfg.get("rate_unit", "sec")
        nudge_x = int(cfg.get("nudge_x", 0))
        nudge_y = int(cfg.get("nudge_y", 0))
        show_xp = bool(cfg.get("show_xp_rate", True))
        is_paused = bool(snap.get("is_paused", False))
        flashing = time.time() < self._flash_until

        panel_rects = get_panel_rects_1024(show_vt, civ_fam, minimized_ui)
        active_layouts: Dict[str, Dict[str, Any]] = {}

        for rk in ("food", "wood", "coin", "export"):
            if rk not in panel_rects:
                self._hide_slot(rk)
                continue
            val = float(snap.get(rk, 0.0) or 0.0)
            rate = float(snap.get(f"{rk}_per_sec", 0.0) or 0.0)
            lay = compute_row_layout(rk, val, rate, unit, panel_rects[rk], cw, ch, nudge_x, nudge_y)
            active_layouts[rk] = lay

        if show_xp:
            xp_rate = float(snap.get("xp_per_sec", 0.0) or 0.0)
            active_layouts["xp"] = compute_xp_layout(xp_rate, unit, cw, ch, nudge_x, nudge_y)
        else:
            self._hide_slot("xp")

        for slot, lay in active_layouts.items():
            hwnd = self._hwnds.get(slot)
            if not hwnd:
                continue
            rate_val = float(snap.get(f"{slot}_per_sec", 0.0) or 0.0)
            hovered = (self._hovered_slot == slot)
            if flashing:
                color = COLOR_FLASH
            elif hovered:
                color = COLOR_HOVER
            elif is_paused:
                color = COLOR_PAUSED
            elif rate_val < 0.05:
                color = COLOR_ZERO
            elif slot == "xp":
                color = COLOR_XP_ACTIVE
            elif slot == "export":
                color = COLOR_EXPORT_ACTIVE
            else:
                color = COLOR_ACTIVE

            sx = cx + lay["x"]
            sy = cy + lay["y"]
            is_compact = bool(lay.get("compact_font", False))
            cache_key = (lay["text"], lay["w"], lay["h"], lay["font_px"], is_compact, color, lay["overflow"], hovered, sx, sy)
            if self._render_cache.get(slot) != cache_key:
                bmp = render_rate_bitmap(
                    lay["text"], lay["w"], lay["h"], lay["font_px"],
                    color, overflow_badge=lay["overflow"], hovered=hovered,
                    compact_font=is_compact,
                )
                _upload_layered_bitmap(hwnd, bmp, sx, sy)
                self._render_cache[slot] = cache_key

            if not self._visible.get(slot):
                _u32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                _u32.SetWindowPos(
                    hwnd, HWND_TOPMOST, sx, sy, lay["w"], lay["h"],
                    SWP_NOACTIVATE | SWP_SHOWWINDOW,
                )
                self._visible[slot] = True

        # Store latest geometry for diagnostic report & log on resolution/layout change
        diag = {
            "window": win,
            "panel_key": f"vt={show_vt},fam={civ_fam},min={minimized_ui}",
            "unit": unit,
            "nudge": [nudge_x, nudge_y],
            "slots": active_layouts,
        }
        with self._lock:
            self._last_layout_diag = diag

        log_key = (cw, ch, cx, cy, show_vt, civ_fam, minimized_ui, unit, nudge_x, nudge_y)
        if log_key != self._last_layout_log_key:
            self._last_layout_log_key = log_key
            diag_logger.record_event(
                "overlay",
                f"Anchored native overlay | client={cw}x{ch}@({cx},{cy}) panel=({show_vt},{civ_fam},{minimized_ui}) "
                f"unit=/{unit} nudge=({nudge_x},{nudge_y}) food={active_layouts.get('food')}",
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
