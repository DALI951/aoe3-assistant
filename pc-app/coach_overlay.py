"""
AoE3 Assistant — Ultra-Minimal Floating Coach Label & Quick Ask Box
(pc-app/coach_overlay.py) - v2.1.0

100% independent from `native_overlay.py` (separate Win32 window class, thread,
renderer, and lifecycle) so the resource-rate overlay is never affected.

Design goals:
- Tiny, unobtrusive single-line floating text pill styled to match AoE3's native
  mahogany-and-brass HUD with crisp white text and (+1, +1) drop shadow.
- Completely hidden (`SW_HIDE`) when idle — zero screen clutter, zero CPU.
- Non-activating (`WS_EX_NOACTIVATE` + `MA_NOACTIVATE`): never steals game focus.
- Left-drag to move anywhere on screen (persists relative coords in config.json).
- Right-click to dismiss current tip immediately.
- Smooth auto-fade via Win32 `BLENDFUNCTION.SourceConstantAlpha` (no bitmap rebuild).
- Instant `F10` Quick Ask single-line bar that returns focus straight back to AoE3
  on Enter or Esc.
"""

import ctypes
from ctypes import wintypes
import math
import os
import threading
import time
import tkinter as tk
from typing import Any, Callable, Dict, Optional, Tuple
import webbrowser

from PIL import Image, ImageDraw, ImageFont

import diag_logger

# ---------------------------------------------------------------------------
# Win32 Constants & Typed Signatures (64-bit safe, private WinDLL instances!)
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
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040

WM_DESTROY = 0x0002
WM_SETCURSOR = 0x0020
WM_MOUSEACTIVATE = 0x0021
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
MA_NOACTIVATE = 3
IDC_SIZEALL = 32646

ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
BI_RGB = 0
DIB_RGB_COLORS = 0

LRESULT = ctypes.c_longlong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_long
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class _WNDCLASSEXW(ctypes.Structure):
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


class _BITMAPINFOHEADER(ctypes.Structure):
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


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_byte),
        ("BlendFlags", ctypes.c_byte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_byte),
    ]


class _SIZE(ctypes.Structure):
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
    wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT), ctypes.POINTER(_SIZE),
    wintypes.HDC, ctypes.POINTER(wintypes.POINT), wintypes.COLORREF,
    ctypes.POINTER(_BLENDFUNCTION), wintypes.DWORD,
]
_u32.UpdateLayeredWindow.restype = wintypes.BOOL
_u32.SetWindowPos.argtypes = [
    wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT,
]
_u32.SetWindowPos.restype = wintypes.BOOL
_u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_u32.ShowWindow.restype = wintypes.BOOL
_u32.DestroyWindow.argtypes = [wintypes.HWND]
_u32.DestroyWindow.restype = wintypes.BOOL
_u32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
_u32.GetCursorPos.restype = wintypes.BOOL
_u32.SetCapture.argtypes = [wintypes.HWND]
_u32.SetCapture.restype = wintypes.HWND
_u32.ReleaseCapture.argtypes = []
_u32.ReleaseCapture.restype = wintypes.BOOL
_u32.GetForegroundWindow.argtypes = []
_u32.GetForegroundWindow.restype = wintypes.HWND
_u32.SetForegroundWindow.argtypes = [wintypes.HWND]
_u32.SetForegroundWindow.restype = wintypes.BOOL
_u32.IsWindow.argtypes = [wintypes.HWND]
_u32.IsWindow.restype = wintypes.BOOL
_u32.GetDC.argtypes = [wintypes.HWND]
_u32.GetDC.restype = wintypes.HDC
_u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
_u32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
_u32.LoadCursorW.restype = wintypes.HANDLE
_u32.SetCursor.argtypes = [wintypes.HANDLE]
_g32.CreateCompatibleDC.argtypes = [wintypes.HDC]
_g32.CreateCompatibleDC.restype = wintypes.HDC
_g32.CreateDIBSection.argtypes = [
    wintypes.HDC, ctypes.POINTER(_BITMAPINFO), wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
]
_g32.CreateDIBSection.restype = wintypes.HBITMAP
_g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
_g32.SelectObject.restype = wintypes.HGDIOBJ
_g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_g32.DeleteDC.argtypes = [wintypes.HDC]
_k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
_k32.GetModuleHandleW.restype = wintypes.HMODULE

# ---------------------------------------------------------------------------
# Crisp Pill Renderer (2x supersampled RGBA, AoE3 mahogany + brass + white)
# ---------------------------------------------------------------------------
_PILL_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\seguisb.ttf",
    r"C:\Windows\Fonts\segoeui.ttf",
    r"C:\Windows\Fonts\cambriab.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
]
_pill_font_path: Optional[str] = None
_pill_font_cache: Dict[int, ImageFont.FreeTypeFont] = {}

KIND_STYLES: Dict[str, Dict[str, Tuple[int, int, int, int]]] = {
    "tip": {
        "dot": (238, 220, 168, 255),      # antique gold dot
        "text": (255, 255, 255, 255),     # crisp native white text
        "border": (156, 117, 66, 175),    # sampled AoE3 brass
        "bg": (18, 10, 6, 188),           # subtle translucent mahogany
    },
    "warn": {
        "dot": (244, 200, 96, 255),
        "text": (255, 246, 218, 255),
        "border": (196, 148, 70, 210),
        "bg": (24, 14, 7, 204),
    },
    "urgent": {
        "dot": (245, 118, 96, 255),
        "text": (255, 244, 240, 255),
        "border": (205, 102, 82, 220),
        "bg": (34, 12, 9, 214),
    },
    "answer": {
        "dot": (196, 223, 155, 255),      # muted antique sage dot for Q&A reply
        "text": (255, 255, 255, 255),
        "border": (156, 117, 66, 200),
        "bg": (18, 11, 7, 208),
    },
    "info": {
        "dot": (186, 174, 154, 230),
        "text": (230, 224, 214, 245),
        "border": (132, 104, 68, 155),
        "bg": (18, 10, 6, 182),
    },
    "thinking": {
        "dot": (238, 220, 168, 210),
        "text": (222, 214, 196, 235),
        "border": (132, 104, 68, 145),
        "bg": (18, 10, 6, 170),
    },
}


def _get_pill_font(px_size: int) -> ImageFont.FreeTypeFont:
    global _pill_font_path
    px_size = max(12, int(px_size))
    if px_size in _pill_font_cache:
        return _pill_font_cache[px_size]
    if _pill_font_path is None:
        _pill_font_path = ""
        for p in _PILL_FONT_CANDIDATES:
            if os.path.isfile(p):
                _pill_font_path = p
                break
    try:
        f = ImageFont.truetype(_pill_font_path, px_size) if _pill_font_path else ImageFont.load_default()
    except Exception:
        f = ImageFont.load_default()
    _pill_font_cache[px_size] = f
    return f


def render_coach_pill(
    text: str,
    kind: str = "tip",
    client_h: int = 1080,
    max_width_px: int = 560,
) -> Image.Image:
    """Render a sleek, unobtrusive 2x supersampled single-line floating text pill."""
    txt = str(text or "").strip() or " "
    style = KIND_STYLES.get(kind, KIND_STYLES["tip"])
    scale = 2

    base_px = max(10.5, min(14.5, 12.6 * (client_h / 1080.0)))
    font = _get_pill_font(int(round(base_px * scale)))
    dummy = ImageDraw.Draw(Image.new("RGBA", (8, 8), (0, 0, 0, 0)))

    # Truncate gracefully if even single line exceeds max_width_px
    pad_l = 18 * scale  # room for small accent dot
    pad_r = 10 * scale
    pad_y = 5 * scale
    max_tw = max(120, int(max_width_px * scale) - pad_l - pad_r)

    bbox = dummy.textbbox((0, 0), txt, font=font)
    tw = bbox[2] - bbox[0]
    while tw > max_tw and len(txt) > 12:
        txt = txt[:-4].rstrip() + "…"
        bbox = dummy.textbbox((0, 0), txt, font=font)
        tw = bbox[2] - bbox[0]

    ref_bbox = dummy.textbbox((0, 0), "Ag(+09/s)", font=font)
    th = max(bbox[3] - bbox[1], ref_bbox[3] - ref_bbox[1])

    sw = max(48 * scale, int(math.ceil(tw + pad_l + pad_r)))
    sh = max(20 * scale, int(math.ceil(th + pad_y * 2)))
    w = max(24, int(math.ceil(sw / scale)))
    h = max(14, int(math.ceil(sh / scale)))
    sw, sh = w * scale, h * scale

    img = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Dark translucent mahogany strip + razor-thin antique brass border
    draw.rounded_rectangle(
        [(1, 1), (sw - 2, sh - 2)],
        radius=4 * scale,
        fill=style["bg"],
        outline=style["border"],
        width=2,
    )

    # Tiny accent dot on the left (zero bulky icon clutter)
    dot_r = max(2.5, 2.8 * (base_px / 12.6)) * scale
    dot_cx = 9.0 * scale
    dot_cy = sh * 0.5
    draw.ellipse(
        [(dot_cx - dot_r, dot_cy - dot_r), (dot_cx + dot_r, dot_cy + dot_r)],
        fill=style["dot"],
    )

    tx = pad_l - bbox[0]
    ty = (sh - (ref_bbox[3] - ref_bbox[1])) * 0.5 - ref_bbox[1]

    # Native (+1, +1) dark drop shadow
    draw.text((tx + 2, ty + 2), txt, font=font, fill=(0, 0, 0, 200))
    draw.text((tx, ty), txt, font=font, fill=style["text"])

    return img.resize((w, h), Image.Resampling.LANCZOS)


def _pil_to_premultiplied_bgra(img: Image.Image) -> bytes:
    rgba = img.convert("RGBA")
    raw = rgba.tobytes()
    out = bytearray(len(raw))
    for i in range(0, len(raw), 4):
        a = raw[i + 3]
        if a == 255:
            out[i] = raw[i + 2]
            out[i + 1] = raw[i + 1]
            out[i + 2] = raw[i]
            out[i + 3] = 255
        elif a > 0:
            out[i] = (raw[i + 2] * a) // 255
            out[i + 1] = (raw[i + 1] * a) // 255
            out[i + 2] = (raw[i] * a) // 255
            out[i + 3] = a
    return bytes(out)


def _upload_layered(hwnd: int, bgra: bytes, w: int, h: int, sx: int, sy: int, const_alpha: int = 255) -> bool:
    if not hwnd or w <= 0 or h <= 0 or not bgra:
        return False
    hdc_screen = _u32.GetDC(0)
    hdc_mem = _g32.CreateCompatibleDC(hdc_screen)
    bmi = _BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = w
    bmi.bmiHeader.biHeight = -h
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

    pt_dst = wintypes.POINT(int(sx), int(sy))
    sz = _SIZE(int(w), int(h))
    pt_src = wintypes.POINT(0, 0)
    blend = _BLENDFUNCTION(AC_SRC_OVER, 0, max(0, min(255, int(const_alpha))), AC_SRC_ALPHA)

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


# ---------------------------------------------------------------------------
# Independent Coach Pill Overlay Manager
# ---------------------------------------------------------------------------
class CoachOverlayManager:
    """
    Single tiny non-activating Win32 layered text label floating over AoE3.
    Completely hidden when idle or when `coach_enabled` is False.
    Supports left-drag repositioning and right-click dismiss.
    """

    CLASS_NAME = "AoE3CoachPillWndClass_v1"

    def __init__(
        self,
        find_window_fn: Optional[Callable[[int], Optional[Dict[str, Any]]]] = None,
        on_position_saved: Optional[Callable[[float, float], None]] = None,
    ) -> None:
        self._find_window_fn = find_window_fn
        self._on_position_saved = on_position_saved
        self._lock = threading.Lock()
        self._running = False
        self._thread: Optional[threading.Thread] = None

        self._hwnd: int = 0
        self._visible: bool = False
        self._wndproc_ref = None
        self._move_cursor = _u32.LoadCursorW(None, ctypes.c_void_p(IDC_SIZEALL))

        self._enabled: bool = True
        self._pid: int = 0
        self._in_match: bool = False
        self._pos_rx: float = 0.50
        self._pos_ry: float = 0.055

        # Active message state
        self._msg_text: str = ""
        self._msg_kind: str = "tip"
        self._msg_expires: float = 0.0
        self._msg_force_screen: bool = False  # allow display outside match (test preview / Q&A)

        # Cached BGRA bitmap (avoids re-rasterizing during fade-out or drag!)
        self._bmp_key: Tuple[Any, ...] = ()
        self._bmp_bgra: bytes = b""
        self._bmp_w: int = 0
        self._bmp_h: int = 0
        self._last_upload_key: Tuple[Any, ...] = ()
        self._last_topmost_ts: float = 0.0
        self._last_anchor_rect: Tuple[int, int, int, int] = (0, 0, 1920, 1080)

        # Drag state
        self._dragging: bool = False
        self._drag_off_x: int = 0
        self._drag_off_y: int = 0
        self._cur_sx: int = 0
        self._cur_sy: int = 0

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="AoE3CoachOverlay")
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    def update_state(self, snapshot: Dict[str, Any], config: Dict[str, Any]) -> None:
        with self._lock:
            self._enabled = bool(config.get("coach_enabled", True))
            self._pid = int(snapshot.get("pid", 0) or 0) if snapshot else 0
            self._in_match = bool(snapshot.get("in_match", False)) if snapshot else False
            if not self._dragging:
                try:
                    self._pos_rx = max(0.05, min(0.95, float(config.get("coach_pos_rx", 0.50))))
                    self._pos_ry = max(0.015, min(0.92, float(config.get("coach_pos_ry", 0.055))))
                except Exception:
                    pass

    def show_message(self, text: str, kind: str = "tip", ttl_sec: float = 7.0, force_screen: bool = False) -> None:
        txt = str(text or "").strip()
        if not txt:
            return
        with self._lock:
            self._msg_text = txt
            self._msg_kind = kind if kind in KIND_STYLES else "tip"
            self._msg_expires = time.time() + max(1.0, float(ttl_sec))
            # Always let direct user answers, thinking indicator, or explicit previews show even outside focus
            self._msg_force_screen = bool(force_screen or kind in ("answer", "thinking", "info"))
            self._last_upload_key = ()

    def clear_message(self) -> None:
        with self._lock:
            self._msg_text = ""
            self._msg_expires = 0.0
            self._msg_force_screen = False

    def get_anchor_point(self) -> Tuple[int, int]:
        """Return current screen `(center_x, top_y)` where the Ask box should appear cleanly."""
        with self._lock:
            ax, ay, aw, ah = self._last_anchor_rect
            rx, ry = self._pos_rx, self._pos_ry
            pid = self._pid
        if pid and callable(self._find_window_fn):
            try:
                w = self._find_window_fn(pid)
                if w and not w.get("is_minimized") and w.get("client_w", 0) >= 640:
                    ax, ay, aw, ah = w["client_x"], w["client_y"], w["client_w"], w["client_h"]
            except Exception:
                pass
        return int(round(ax + aw * rx)), int(round(ay + ah * ry))

    def _wnd_proc(self, hwnd, msg, wp, lp):
        if msg == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE
        if msg == WM_SETCURSOR:
            if self._move_cursor:
                _u32.SetCursor(self._move_cursor)
                return 1
        if msg == WM_RBUTTONUP:
            self.clear_message()
            return 0
        if msg == WM_LBUTTONDOWN:
            pt = wintypes.POINT()
            _u32.GetCursorPos(ctypes.byref(pt))
            with self._lock:
                self._dragging = True
                self._drag_off_x = int(pt.x) - self._cur_sx
                self._drag_off_y = int(pt.y) - self._cur_sy
                # Pause fade while dragging
                self._msg_expires = max(self._msg_expires, time.time() + 4.0)
            _u32.SetCapture(hwnd)
            return 0
        if msg == WM_MOUSEMOVE:
            with self._lock:
                dragging = self._dragging
                dx, dy = self._drag_off_x, self._drag_off_y
                bgra, bw, bh = self._bmp_bgra, self._bmp_w, self._bmp_h
                ax, ay, aw, ah = self._last_anchor_rect
            if dragging and bgra:
                pt = wintypes.POINT()
                _u32.GetCursorPos(ctypes.byref(pt))
                nx = max(ax + 4, min(ax + aw - bw - 4, int(pt.x) - dx))
                ny = max(ay + 4, min(ay + ah - bh - 4, int(pt.y) - dy))
                _upload_layered(hwnd, bgra, bw, bh, nx, ny, 255)
                with self._lock:
                    self._cur_sx, self._cur_sy = nx, ny
                    self._pos_rx = max(0.05, min(0.95, (nx + bw * 0.5 - ax) / max(1.0, float(aw))))
                    self._pos_ry = max(0.015, min(0.92, (ny - ay) / max(1.0, float(ah))))
            return 0
        if msg == WM_LBUTTONUP:
            save_coords: Optional[Tuple[float, float]] = None
            with self._lock:
                if self._dragging:
                    self._dragging = False
                    save_coords = (round(self._pos_rx, 4), round(self._pos_ry, 4))
                    self._last_upload_key = ()
            _u32.ReleaseCapture()
            if save_coords and callable(self._on_position_saved):
                try:
                    self._on_position_saved(save_coords[0], save_coords[1])
                except Exception:
                    pass
            return 0
        if msg == WM_DESTROY:
            return 0
        return _u32.DefWindowProcW(hwnd, msg, wp, lp)

    def _create_window(self) -> bool:
        hinst = _k32.GetModuleHandleW(None)
        self._wndproc_ref = WNDPROC(self._wnd_proc)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.hCursor = self._move_cursor
        wc.lpszClassName = self.CLASS_NAME
        _u32.RegisterClassExW(ctypes.byref(wc))

        ex_style = WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        hwnd = _u32.CreateWindowExW(
            ex_style, self.CLASS_NAME, "AoE3CoachPill", WS_POPUP,
            0, 0, 10, 10, None, None, hinst, None,
        )
        if hwnd:
            self._hwnd = int(hwnd)
            _u32.ShowWindow(hwnd, SW_HIDE)
            diag_logger.record_event("coach", "Created Win32 floating coach label window")
            return True
        return False

    def _hide(self) -> None:
        if self._hwnd and self._visible:
            _u32.ShowWindow(self._hwnd, SW_HIDE)
            self._visible = False
            self._last_upload_key = ()

    def _tick(self) -> None:
        now = time.time()
        with self._lock:
            enabled = self._enabled
            text = self._msg_text
            kind = self._msg_kind
            expires = self._msg_expires
            force_screen = self._msg_force_screen
            pid = self._pid
            rx, ry = self._pos_rx, self._pos_ry
            dragging = self._dragging

        if dragging:
            return
        if not text or now >= expires:
            self._hide()
            return
        if not enabled and not force_screen:
            self._hide()
            return

        # Find target rect (AoE3 window if open; primary screen fallback for preview/manual Q&A)
        win = None
        if pid and callable(self._find_window_fn):
            try:
                win = self._find_window_fn(pid)
            except Exception:
                win = None

        if win and not win.get("is_minimized") and win.get("client_w", 0) >= 640:
            fg_raw = _u32.GetForegroundWindow()
            fg = int(fg_raw) if fg_raw else 0
            if not force_screen and not win.get("is_foreground") and fg != self._hwnd:
                self._hide()
                return
            ax, ay, aw, ah = int(win["client_x"]), int(win["client_y"]), int(win["client_w"]), int(win["client_h"])
        elif force_screen:
            ax, ay = 0, 0
            aw = int(_u32.GetSystemMetrics(0)) or 1920
            ah = int(_u32.GetSystemMetrics(1)) or 1080
        else:
            self._hide()
            return

        with self._lock:
            self._last_anchor_rect = (ax, ay, aw, ah)

        max_w = max(260, min(680, int(aw * 0.56)))
        bmp_key = (text, kind, ah, max_w)
        if bmp_key != self._bmp_key:
            pil_img = render_coach_pill(text, kind=kind, client_h=ah, max_width_px=max_w)
            self._bmp_w, self._bmp_h = pil_img.size
            self._bmp_bgra = _pil_to_premultiplied_bgra(pil_img)
            self._bmp_key = bmp_key

        sx = int(round(ax + aw * rx - self._bmp_w * 0.5))
        sy = int(round(ay + ah * ry))
        sx = max(ax + 6, min(ax + aw - self._bmp_w - 6, sx))
        sy = max(ay + 4, min(ay + ah - self._bmp_h - 4, sy))

        # Smooth 0.6s fade-out at end of TTL (zero bitmap rebuild!)
        rem = expires - now
        if rem < 0.6:
            const_alpha = max(12, int(round(255 * (rem / 0.6))))
        else:
            const_alpha = 255

        upload_key = (bmp_key, sx, sy, const_alpha // 12)
        if upload_key != self._last_upload_key:
            ok = _upload_layered(self._hwnd, self._bmp_bgra, self._bmp_w, self._bmp_h, sx, sy, const_alpha)
            if ok:
                self._last_upload_key = upload_key
                with self._lock:
                    self._cur_sx, self._cur_sy = sx, sy

        if not self._visible:
            _u32.ShowWindow(self._hwnd, SW_SHOWNOACTIVATE)
            _u32.SetWindowPos(
                self._hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                SWP_NOACTIVATE | SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW,
            )
            self._visible = True
            self._last_topmost_ts = now
        elif (now - self._last_topmost_ts) >= 1.2:
            self._last_topmost_ts = now
            _u32.SetWindowPos(
                self._hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                SWP_NOACTIVATE | SWP_NOMOVE | SWP_NOSIZE,
            )

    def _run_loop(self) -> None:
        if not self._create_window():
            return
        msg = wintypes.MSG()
        last_tick = 0.0
        try:
            while self._running:
                while _u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    _u32.TranslateMessage(ctypes.byref(msg))
                    _u32.DispatchMessageW(ctypes.byref(msg))
                now = time.time()
                # Sleep longer when completely idle for ultra-low CPU on low-end PCs
                cadence = 0.06 if self._visible else 0.18
                if now - last_tick >= cadence:
                    last_tick = now
                    try:
                        self._tick()
                    except Exception as exc:
                        diag_logger.record_event("coach", f"Coach overlay tick error: {exc}", level="WARNING")
                time.sleep(0.03 if self._visible else 0.10)
        finally:
            self._hide()
            if self._hwnd:
                try:
                    _u32.DestroyWindow(self._hwnd)
                except Exception:
                    pass
                self._hwnd = 0


# ---------------------------------------------------------------------------
# Instant F10 Quick Ask Floating Bar (Tkinter Toplevel, restores AoE3 focus!)
# ---------------------------------------------------------------------------
class QuickAskBar:
    """Tiny single-line AoE3-themed ask popup. Returns focus to AoE3 immediately on Enter/Esc."""

    def __init__(self, root: tk.Tk, on_submit: Callable[[str, bool, Optional[bytes]], None]) -> None:
        self.root = root
        self.on_submit = on_submit
        self._win: Optional[tk.Toplevel] = None
        self._prev_hwnd: int = 0
        self._pre_jpeg: Optional[bytes] = None
        self._last_question: str = ""
        self._include_screen = tk.BooleanVar(value=True)

    def is_open(self) -> bool:
        return self._win is not None and bool(self._win.winfo_exists())

    def close(self, restore_focus: bool = True) -> None:
        w = self._win
        self._win = None
        if w is not None:
            try:
                w.destroy()
            except Exception:
                pass
        if restore_focus and self._prev_hwnd and _u32.IsWindow(self._prev_hwnd):
            try:
                _u32.SetForegroundWindow(self._prev_hwnd)
            except Exception:
                pass
        self._pre_jpeg = None

    def open(
        self,
        anchor_cx: int,
        anchor_top_y: int,
        default_screen: bool = True,
        has_api_key: bool = True,
        pre_jpeg: Optional[bytes] = None,
        prev_hwnd: int = 0,
    ) -> None:
        if self.is_open():
            self.close(restore_focus=True)
            return

        self._prev_hwnd = int(prev_hwnd) if prev_hwnd else int(_u32.GetForegroundWindow() or 0)
        self._pre_jpeg = pre_jpeg
        self._include_screen.set(bool(default_screen and has_api_key))

        win = tk.Toplevel(self.root)
        self._win = win
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        try:
            win.attributes("-alpha", 0.94)
        except Exception:
            pass
        win.configure(bg="#9c7542")  # crisp 1px antique brass frame

        bar_w, bar_h = 390, 34
        sw = win.winfo_screenwidth()
        sh = win.winfo_screenheight()
        px = max(12, min(sw - bar_w - 12, int(anchor_cx - bar_w // 2)))
        py = max(12, min(sh - bar_h - 12, int(anchor_top_y + 30)))
        win.geometry(f"{bar_w}x{bar_h}+{px}+{py}")

        inner = tk.Frame(win, bg="#140b06", padx=8, pady=4)
        inner.pack(fill=tk.BOTH, expand=True, padx=1, pady=1)

        tag = tk.Label(inner, text="?", bg="#140b06", fg="#eedca8", font=("Segoe UI", 10, "bold"))
        tag.pack(side=tk.LEFT, padx=(0, 6))

        entry = tk.Entry(
            inner,
            bg="#1f130a",
            fg="#ffffff",
            insertbackground="#eedca8",
            relief=tk.FLAT,
            font=("Segoe UI", 10),
        )
        entry.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, ipady=1)

        scr_btn = tk.Label(
            inner,
            text="+SCR" if self._include_screen.get() else "TXT",
            bg="#2b1c10" if self._include_screen.get() else "#1a110a",
            fg="#eedca8" if self._include_screen.get() else "#8c7f6a",
            font=("Segoe UI", 7, "bold"),
            padx=5,
            pady=2,
            cursor="hand2",
        )
        scr_btn.pack(side=tk.LEFT, padx=(6, 0))

        def _toggle_scr(_e=None):
            nxt = not self._include_screen.get()
            self._include_screen.set(nxt)
            scr_btn.config(
                text="+SCR" if nxt else "TXT",
                bg="#2b1c10" if nxt else "#1a110a",
                fg="#eedca8" if nxt else "#8c7f6a",
            )
            entry.focus_set()

        scr_btn.bind("<Button-1>", _toggle_scr)

        hint_lbl = tk.Label(inner, text="⏎", bg="#140b06", fg="#94866d", font=("Segoe UI", 9))
        hint_lbl.pack(side=tk.LEFT, padx=(5, 0))

        def _submit(_e=None):
            q = entry.get().strip()
            inc = bool(self._include_screen.get())
            jpg = self._pre_jpeg
            self.close(restore_focus=True)
            if q:
                self._last_question = q
                self.on_submit(q, inc, jpg)

        def _cancel(_e=None):
            self.close(restore_focus=True)

        def _recall(_e=None):
            if self._last_question and not entry.get().strip():
                entry.insert(0, self._last_question)
                entry.icursor(tk.END)

        entry.bind("<Return>", _submit)
        entry.bind("<Escape>", _cancel)
        entry.bind("<Up>", _recall)
        win.bind("<Escape>", _cancel)

        # Auto-close cleanly if user clicks back into game
        opened_at = time.time()

        def _on_focus_out(_e=None):
            if time.time() - opened_at < 0.25:
                return
            try:
                if win.focus_get() is None:
                    self.close(restore_focus=False)
            except Exception:
                self.close(restore_focus=False)

        win.bind("<FocusOut>", _on_focus_out)
        win.lift()
        win.focus_force()
        entry.focus_force()


# ---------------------------------------------------------------------------
# AoE3-Themed Gemini API Key Dialog
# ---------------------------------------------------------------------------
def open_api_key_dialog(
    root: tk.Tk,
    current_key: str,
    on_save: Callable[[str], bool],
    on_test: Callable[[str], Tuple[bool, str]],
) -> None:
    """Open a clean native-themed dialog to paste, test, and save the user's Gemini API key."""
    dlg = tk.Toplevel(root)
    dlg.title("AoE3 AI Coach — Gemini API Key")
    dlg.configure(bg="#140b06")
    dlg.resizable(False, False)
    dlg.attributes("-topmost", True)

    w, h = 450, 228
    sw = dlg.winfo_screenwidth()
    sh = dlg.winfo_screenheight()
    dlg.geometry(f"{w}x{h}+{(sw - w)//2}+{(sh - h)//2}")

    frame = tk.Frame(dlg, bg="#140b06", highlightbackground="#9c7542", highlightthickness=1, padx=16, pady=14)
    frame.pack(fill=tk.BOTH, expand=True)

    tk.Label(
        frame,
        text="Gemini API Key (AI Coach + Live Screen Watcher)",
        bg="#140b06",
        fg="#eedca8",
        font=("Segoe UI", 10, "bold"),
    ).pack(anchor="w")

    tk.Label(
        frame,
        text="Stored locally only (never uploaded or logged). Free keys work at aistudio.google.com.\n"
             "Offline macro alerts & unit counters still work with no key.",
        bg="#140b06",
        fg="#b8aa94",
        font=("Segoe UI", 8),
        justify=tk.LEFT,
    ).pack(anchor="w", pady=(4, 10))

    row = tk.Frame(frame, bg="#140b06")
    row.pack(fill=tk.X)

    key_var = tk.StringVar(value=current_key or "")
    entry = tk.Entry(
        row,
        textvariable=key_var,
        show="•",
        bg="#1f130a",
        fg="#ffffff",
        insertbackground="#eedca8",
        relief=tk.FLAT,
        highlightbackground="#6b4521",
        highlightthickness=1,
        font=("Consolas", 9),
    )
    entry.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=5)

    showing = [False]

    def _toggle_show():
        showing[0] = not showing[0]
        entry.config(show="" if showing[0] else "•")
        btn_show.config(text="Hide" if showing[0] else "Show")

    btn_show = tk.Button(
        row, text="Show", command=_toggle_show,
        bg="#2b1c10", fg="#eedca8", relief=tk.FLAT, padx=8, pady=3, cursor="hand2", font=("Segoe UI", 8),
    )
    btn_show.pack(side=tk.LEFT, padx=(6, 0))

    status_lbl = tk.Label(frame, text="", bg="#140b06", fg="#c4df9b", font=("Segoe UI", 8), anchor="w")
    status_lbl.pack(fill=tk.X, pady=(8, 10))

    btns = tk.Frame(frame, bg="#140b06")
    btns.pack(fill=tk.X)

    tk.Button(
        btns,
        text="Get Free Key ↗",
        command=lambda: webbrowser.open("https://aistudio.google.com/apikey"),
        bg="#24160c",
        fg="#eedca8",
        relief=tk.FLAT,
        padx=10,
        pady=5,
        cursor="hand2",
        font=("Segoe UI", 8),
    ).pack(side=tk.LEFT)

    def _do_test():
        k = key_var.get().strip()
        if not k:
            status_lbl.config(text="Paste a key first.", fg="#f0ce86")
            return
        status_lbl.config(text="Testing with Gemini Interactions API…", fg="#eedca8")

        def _w():
            ok, msg = on_test(k)
            try:
                dlg.after(0, lambda: status_lbl.config(text=("✓ " if ok else "✕ ") + msg, fg="#c4df9b" if ok else "#f57660"))
            except Exception:
                pass

        threading.Thread(target=_w, daemon=True).start()

    def _do_save():
        on_save(key_var.get().strip())
        dlg.destroy()

    def _do_clear():
        key_var.set("")
        on_save("")
        status_lbl.config(text="Cleared (offline coach still works).", fg="#b8aa94")

    tk.Button(
        btns, text="Save", command=_do_save,
        bg="#9c7542", fg="#140b06", relief=tk.FLAT, padx=14, pady=5, cursor="hand2", font=("Segoe UI", 8, "bold"),
    ).pack(side=tk.RIGHT)
    tk.Button(
        btns, text="Test Key", command=_do_test,
        bg="#2b1c10", fg="#ffffff", relief=tk.FLAT, padx=10, pady=5, cursor="hand2", font=("Segoe UI", 8),
    ).pack(side=tk.RIGHT, padx=(0, 6))
    tk.Button(
        btns, text="Clear", command=_do_clear,
        bg="#24160c", fg="#b8aa94", relief=tk.FLAT, padx=8, pady=5, cursor="hand2", font=("Segoe UI", 8),
    ).pack(side=tk.RIGHT, padx=(0, 6))

    entry.focus_set()
