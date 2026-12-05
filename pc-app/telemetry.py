"""
AoE3 Live Read-Only Memory Telemetry Reader (pc-app/telemetry.py) - v2.0.0
Strictly READ-ONLY (`PROCESS_VM_READ | PROCESS_QUERY_INFORMATION`) telemetry engine for
Age of Empires III: Complete Collection (`age3y.exe`, `age3x.exe`, `age3.exe`).

v2.0.0 Fixes & Upgrades:
- Dynamic PE Syscall & AOB Offset Resolver:
  * Works across age3y.exe (TAD), age3x.exe (TWC), age3.exe (Vanilla), Steam/CD/ESOC patches.
  * Reads actual process module_base via Toolhelp32 (TH32CS_SNAPMODULE32) instead of assuming 0x400000.
  * Detects ERROR_ACCESS_DENIED (WinError 5) if AoE3 is run as Administrator.
- TRUE Engine Simulation Clock:
  * Uses official `trTimeMS()` address `*(BWorld + 0x108)` instead of stale `BPlayer + 0x104`.
  * Eliminates false pause flapping & crazy dt spikes on every machine.
  * Only marks PAUSED after >= 2.2 real seconds of strictly zero clock advance, and holds steady rates
    instead of flickering to 0.
- TRUE Local Human Player Index:
  * Uses official `trCurrentPlayer()` address `*(g_game + 0x3C0)` so multiplayer / team games
    always track YOUR player slot (1..8), never blindly Player 1.
- TRUE Civ ID & Family Detection:
  * Uses `BPlayer::getCiv()` (`*(*(BPlayer + 0x20))`) with HomeCity XML fallback so European,
    Asian (with Export!), and Native HUD panel layouts are detected accurately.
- Monotonic Total-Gathered Rate Calculation:
  * Uses `*(BPlayer + total_res_off)` (`+0x240` TAD / `+0x22C` TWC / `+0x220` Vanilla) so spending
    Food/Wood/Coin during rapid unit spam NEVER drops income rate to 0!
  * Self-healing per-resource fallback to spend-filtered stockpile (`+0x230`) if a slot doesn't
    increment in total_gathered.
  * High cheat/tribute jump filter (`> 450/s`) preserves accurate late-game 99-villager + Factory rates.
  * Responsive 4.0 in-game second sliding window outputs both `/s` and `/m` rates (including Export!).
- Strict Anti-Garbage Validation & Rotating Diagnostic Logging (`%LOCALAPPDATA%\\AoE3Assistant\\logs\\`).
"""

import argparse
from collections import deque
import ctypes
from ctypes import wintypes
import json
import math
import os
import re
import struct
import sys
import time
from typing import Any, Deque, Dict, List, Optional, Tuple
import urllib.error
import urllib.request

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

from coach import (
    CARD_BY_DBID,
    CoachEngine,
    DEFAULT_HOMECITY_XML_PATH,
    ECO_INSTANT_SPAM_CARDS,
    load_deck_from_homecity_xml,
)
import diag_logger

# Strictly READ-ONLY Win32 process access flags (NEVER write or suspend!)
PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
READ_ONLY_ACCESS = PROCESS_VM_READ | PROCESS_QUERY_INFORMATION

MEM_COMMIT = 0x1000
PAGE_READWRITE = 0x04
PAGE_WRITECOPY = 0x08
PAGE_EXECUTE_READWRITE = 0x40
PAGE_GUARD = 0x100
PAGE_NOACCESS = 0x01

TH32CS_SNAPPROCESS = 0x00000002
TH32CS_SNAPMODULE = 0x00000008
TH32CS_SNAPMODULE32 = 0x00000010

DEFAULT_IMAGE_BASE = 0x00400000

DEFAULT_XOR_KEY_TABLE: Tuple[int, ...] = (
    0x2848AC4F,  # [0] Coin (Gold)
    0x94F83A35,  # [1] Wood
    0x8BD84C3F,  # [2] Food
    0xAB12FBAF,  # [3] Fame
    0x20B35BCA,  # [4] SkillPoints
    0xF9ABC42A,  # [5] Current Match XP
    0xB1A1CFDA,  # [6] Total Shipments Earned
    0xF2E48210,  # [7] Export (Trade)
)

# Verified fallback offset profiles for stock Complete Collection executables
KNOWN_EXE_PROFILES: Dict[str, Dict[str, int]] = {
    "age3y.exe": {
        "g_game_rva": 0x00866234,
        "xor_table_rva": 0x0086DF14,
        "bworld_off": 0x13C,
        "gametime_off": 0x108,
        "cur_player_off": 0x3C0,
        "players_arr_off": 0x58,
        "players_cnt_off": 0x5C,
        "age_off": 0x50,
        "pop_off": 0x70,
        "pop_cap_off": 0x74,
        "bkb_off": 0x80,
        "bhc_off": 0x84,
        "hc_file_off": 0xAC,
        "res_off": 0x230,
        "total_res_off": 0x240,
        "trickle_off": 0x248,
        "shipments_avail_off": 0x46C,
        "xp_next_off": 0x480,
        "xp_prev_off": 0x484,
        "vtable_bhomecity": 0x00BA3B20,
        "vtable_bdeck": 0x00BA3B14,
    },
    "age3x.exe": {
        "g_game_rva": 0x0082C564,
        "xor_table_rva": 0x008316A0,
        "bworld_off": 0x13C,
        "gametime_off": 0x108,
        "cur_player_off": 0x3C0,
        "players_arr_off": 0x58,
        "players_cnt_off": 0x5C,
        "age_off": 0x4C,
        "pop_off": 0x64,
        "pop_cap_off": 0x68,
        "bkb_off": 0x6C,
        "bhc_off": 0x70,
        "hc_file_off": 0x98,
        "res_off": 0x21C,
        "total_res_off": 0x22C,
        "trickle_off": 0x234,
        "shipments_avail_off": 0x458,
        "xp_next_off": 0x46C,
        "xp_prev_off": 0x470,
        "vtable_bhomecity": 0,
        "vtable_bdeck": 0,
    },
    "age3.exe": {
        "g_game_rva": 0x00807050,
        "xor_table_rva": 0x0080DACC,
        "bworld_off": 0x13C,
        "gametime_off": 0x108,
        "cur_player_off": 0x3C0,
        "players_arr_off": 0x58,
        "players_cnt_off": 0x5C,
        "age_off": 0x40,
        "pop_off": 0x58,
        "pop_cap_off": 0x5C,
        "bkb_off": 0x60,
        "bhc_off": 0x64,
        "hc_file_off": 0x8C,
        "res_off": 0x210,
        "total_res_off": 0x220,
        "trickle_off": 0x228,
        "shipments_avail_off": 0x44C,
        "xp_next_off": 0x460,
        "xp_prev_off": 0x464,
        "vtable_bhomecity": 0,
        "vtable_bdeck": 0,
    },
}

# Official 0-indexed civs.xml table (TAD / Complete Collection)
CIV_INFO: Dict[int, Tuple[str, str]] = {
    0: ("Spanish", "eur"),
    1: ("British", "eur"),
    2: ("French", "eur"),
    3: ("Portuguese", "eur"),
    4: ("Dutch", "eur"),
    5: ("Russians", "eur"),
    6: ("Germans", "eur"),
    7: ("Ottomans", "eur"),
    8: ("Spanish", "eur"),
    9: ("British", "eur"),
    10: ("French", "eur"),
    11: ("Pirates", "eur"),
    12: ("Circle of Ossus", "eur"),
    13: ("Native American", "nat"),
    14: ("Iroquois", "nat"),
    15: ("Sioux", "nat"),
    16: ("Aztec", "nat"),
    17: ("Iroquois", "nat"),
    18: ("Japanese", "asi"),
    19: ("Chinese", "asi"),
    20: ("Indians", "asi"),
    21: ("Japanese", "asi"),
    22: ("Chinese", "asi"),
    23: ("Indians", "asi"),
    24: ("British", "eur"),
    25: ("Japanese", "asi"),
}

AGE_ROMAN = {0: "", 1: "I", 2: "II", 3: "III", 4: "IV", 5: "V"}
AGE_NAME = {
    0: "",
    1: "Discovery Age",
    2: "Colonial Age",
    3: "Fortress Age",
    4: "Industrial Age",
    5: "Imperial Age",
}

MAX_VALID_RESOURCE = 9_999_999.0
MAX_SINGLE_TICK_RATE = 450.0  # Filters cheats (+10000) & big bulk Market sells, allows 99-vill + 2-Factory booms!
MAX_SINGLE_TICK_JUMP = 450.0
PAUSE_HOLD_WALL_SEC = 2.2     # Must see strictly frozen BWorld clock for >= 2.2 real sec before reporting PAUSED
RES_KEYS = ("food", "wood", "coin", "xp", "export")


class MEMORY_BASIC_INFORMATION32(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", wintypes.DWORD),
        ("AllocationBase", wintypes.DWORD),
        ("AllocationProtect", wintypes.DWORD),
        ("RegionSize", wintypes.DWORD),
        ("State", wintypes.DWORD),
        ("Protect", wintypes.DWORD),
        ("Type", wintypes.DWORD),
    ]


class MEMORY_BASIC_INFORMATION64(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_ulonglong),
        ("AllocationBase", ctypes.c_ulonglong),
        ("AllocationProtect", wintypes.DWORD),
        ("__alignment1", wintypes.DWORD),
        ("RegionSize", ctypes.c_ulonglong),
        ("State", wintypes.DWORD),
        ("Protect", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("__alignment2", wintypes.DWORD),
    ]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


class MODULEENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("th32ModuleID", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("GlblcntUsage", wintypes.DWORD),
        ("ProccntUsage", wintypes.DWORD),
        ("modBaseAddr", ctypes.POINTER(ctypes.c_byte)),
        ("modBaseSize", wintypes.DWORD),
        ("hModule", wintypes.HMODULE),
        ("szModule", wintypes.WCHAR * 256),
        ("szExePath", wintypes.WCHAR * 260),
    ]


class GatherRateFilter:
    """
    Accurate, responsive per-second and per-minute gather rate tracker.

    Prefers AoE3's monotonic `total_gathered` resource array (`BPlayer + 0x240` in TAD)
    so spending resources during rapid unit spam NEVER drops income to 0.0/s.
    Automatically self-heals to spend-filtered `stockpile` (`BPlayer + 0x230`) per resource
    if `stockpile` rises while `total_gathered` stays flat (e.g. XP or unpatched layouts).
    Uses the TRUE in-game simulation clock (`BWorld + 0x108`) over a responsive sliding window.
    """

    def __init__(self, window_sec: float = 4.0):
        self.window_sec = max(1.5, float(window_sec))
        self._last_game_time: Optional[float] = None
        self._last_stock: Dict[str, float] = {}
        self._last_total: Optional[Dict[str, float]] = None
        self._deltas: Dict[str, Deque[Tuple[float, float, float]]] = {
            k: deque(maxlen=60) for k in RES_KEYS
        }
        self._rates_sec: Dict[str, float] = {k: 0.0 for k in RES_KEYS}
        # Self-healing tracker: how many ticks stock increased while total_gathered stayed flat
        self._total_flat_strikes: Dict[str, int] = {k: 0 for k in RES_KEYS}
        self._use_total: Dict[str, bool] = {k: True for k in RES_KEYS}
        self.source_summary: Dict[str, str] = {k: "init" for k in RES_KEYS}

    def set_window(self, window_sec: float) -> None:
        self.window_sec = max(1.5, min(15.0, float(window_sec)))

    def reset(self) -> None:
        self._last_game_time = None
        self._last_stock.clear()
        self._last_total = None
        for q in self._deltas.values():
            q.clear()
        self._rates_sec = {k: 0.0 for k in RES_KEYS}
        self._total_flat_strikes = {k: 0 for k in RES_KEYS}
        self._use_total = {k: True for k in RES_KEYS}
        self.source_summary = {k: "init" for k in RES_KEYS}

    def update(
        self,
        game_time_sec: float,
        stock: Dict[str, float],
        total_gathered: Optional[Dict[str, float]] = None,
        trickle: Optional[Dict[str, float]] = None,
        is_paused: bool = False,
    ) -> Dict[str, float]:
        # When truly paused, HOLD last steady rates cleanly (do NOT wipe to 0 or accumulate garbage dt!)
        if is_paused:
            return dict(self._rates_sec)

        # Match restart / clock jumped backwards -> full clean reset
        if self._last_game_time is None or game_time_sec < self._last_game_time - 1.0:
            self.reset()
            self._last_game_time = game_time_sec
            self._last_stock = {k: float(stock.get(k, 0.0)) for k in RES_KEYS}
            self._last_total = (
                {k: float(total_gathered.get(k, 0.0)) for k in RES_KEYS}
                if total_gathered is not None
                else None
            )
            return dict(self._rates_sec)

        dt = game_time_sec - self._last_game_time
        # Clock hasn't moved since previous sub-second poll: wait for next advancing tick
        if dt < 0.08:
            return dict(self._rates_sec)

        # Huge jump (e.g. save-game reload or long lag spike > 15s) -> reset reference cleanly
        if dt > 15.0:
            diag_logger.record_event(
                "rate",
                f"Large game_time jump dt={dt:.2f}s ({self._last_game_time:.2f} -> {game_time_sec:.2f}); re-anchoring filter",
                level="INFO",
            )
            self._last_game_time = game_time_sec
            self._last_stock = {k: float(stock.get(k, 0.0)) for k in RES_KEYS}
            self._last_total = (
                {k: float(total_gathered.get(k, 0.0)) for k in RES_KEYS}
                if total_gathered is not None
                else None
            )
            return dict(self._rates_sec)

        has_total = total_gathered is not None and self._last_total is not None

        for key in RES_KEYS:
            cur_s = float(stock.get(key, 0.0))
            prev_s = self._last_stock.get(key, cur_s)
            d_stock = cur_s - prev_s

            chosen_delta: Optional[float] = None

            if has_total and self._use_total[key]:
                cur_t = float(total_gathered[key])
                prev_t = self._last_total[key]
                d_total = cur_t - prev_t

                # Check if total_gathered unexpectedly went backwards (invalid array)
                if d_total < -1.0:
                    self._use_total[key] = False
                    self.source_summary[key] = "stock_fallback(neg_total)"
                    diag_logger.record_event(
                        "rate",
                        f"[{key}] total_gathered dropped by {d_total:.2f}; switching to stockpile filter",
                        level="WARNING",
                    )
                else:
                    # Detect if stockpile rises noticeably while total_gathered stays flat
                    if d_stock > 0.25 and d_total <= 0.01:
                        self._total_flat_strikes[key] += 1
                        if self._total_flat_strikes[key] >= 3:
                            self._use_total[key] = False
                            self.source_summary[key] = "stock_fallback(flat_total)"
                            diag_logger.record_event(
                                "rate",
                                f"[{key}] stockpile gained +{d_stock:.2f} while total_gathered stayed flat (3x); switching to stockpile filter",
                                level="INFO",
                            )
                    elif d_total > 0.05:
                        self._total_flat_strikes[key] = 0

                if self._use_total[key]:
                    self.source_summary[key] = "total_gathered"
                    inst = d_total / dt
                    if 0.0 <= d_total <= MAX_SINGLE_TICK_JUMP and inst <= MAX_SINGLE_TICK_RATE:
                        chosen_delta = d_total
                    elif d_total < 0.0:
                        chosen_delta = 0.0
                    # else: instant cheat / tribute / bulk market spike -> skip adding this sample

            if chosen_delta is None and not (has_total and self._use_total[key]):
                self.source_summary[key] = "stockpile_filtered"
                inst_s = d_stock / dt
                is_spend = d_stock < -0.5
                is_huge_spike = d_stock > MAX_SINGLE_TICK_JUMP or inst_s > MAX_SINGLE_TICK_RATE
                if not is_spend and not is_huge_spike:
                    chosen_delta = max(0.0, d_stock)
                # Note: on a spend tick (e.g. -270F), we do NOT append 0 and do NOT wipe prior samples,
                # so existing valid samples in the window smoothly carry the rate!

            q = self._deltas[key]
            if chosen_delta is not None:
                q.append((game_time_sec, chosen_delta, dt))

            # Evict samples older than sliding window
            while q and (game_time_sec - q[0][0]) > self.window_sec:
                q.popleft()

            if q:
                sum_d = sum(item[1] for item in q)
                sum_dt = sum(item[2] for item in q)
                raw_rate = (sum_d / sum_dt) if sum_dt > 0.05 else 0.0
                # Tiny noise clamp (< 0.02/s treated as 0.0)
                self._rates_sec[key] = 0.0 if raw_rate < 0.02 else round(raw_rate, 2)
            else:
                # If queue expired completely (e.g. all ticks were spend ticks or idle),
                # fall back to trickle rate if known and positive, else 0.0
                tr_val = float((trickle or {}).get(key, 0.0))
                self._rates_sec[key] = round(tr_val, 2) if 0.02 <= tr_val <= 200.0 else 0.0

        self._last_game_time = game_time_sec
        self._last_stock = {k: float(stock.get(k, 0.0)) for k in RES_KEYS}
        self._last_total = (
            {k: float(total_gathered.get(k, 0.0)) for k in RES_KEYS}
            if total_gathered is not None
            else None
        )
        return dict(self._rates_sec)


def _resolve_offsets_from_pe_bytes(
    exe_bytes: bytes,
    exe_name: str,
    runtime_base: int,
) -> Tuple[Dict[str, int], Tuple[int, ...], Dict[str, str]]:
    """
    Parse PE sections and extract exact engine RVAs & struct offsets using
    official AoE3 XS syscall registrations (`trTimeMS`, `trCurrentPlayer`,
    `kbGetAgeForPlayer`, `trPlayerResourceCount`) and the XOR-table AOB pattern.
    Works across age3y.exe, age3x.exe, age3.exe, and variant patches!
    """
    low = (exe_name or "age3y.exe").lower()
    base_profile = dict(KNOWN_EXE_PROFILES.get(low, KNOWN_EXE_PROFILES["age3y.exe"]))
    sources: Dict[str, str] = {k: "known_fallback" for k in ("g_game", "xor_table", "gametime", "cur_player", "players_arr", "age", "res_off")}
    xor_keys = DEFAULT_XOR_KEY_TABLE

    try:
        if len(exe_bytes) < 0x1000 or exe_bytes[:2] != b"MZ":
            return base_profile, xor_keys, sources
        pe_off = struct.unpack_from("<I", exe_bytes, 0x3C)[0]
        if exe_bytes[pe_off : pe_off + 4] != b"PE\x00\x00":
            return base_profile, xor_keys, sources
        num_sec = struct.unpack_from("<H", exe_bytes, pe_off + 6)[0]
        opt_sz = struct.unpack_from("<H", exe_bytes, pe_off + 20)[0]
        preferred_base = struct.unpack_from("<I", exe_bytes, pe_off + 24 + 28)[0]
        sec_off = pe_off + 24 + opt_sz

        secs: List[Tuple[int, int, int]] = []
        for i in range(num_sec):
            o = sec_off + i * 40
            if o + 40 > len(exe_bytes):
                break
            _vsz, vaddr, rsize, raddr = struct.unpack_from("<4I", exe_bytes, o + 8)
            secs.append((preferred_base + vaddr, rsize, raddr))

        def v2r(va: int) -> Optional[int]:
            for s_va, rsz, raw in secs:
                if s_va <= va < s_va + rsz:
                    return raw + (va - s_va)
            return None

        def r2v(raw_pos: int) -> Optional[int]:
            for s_va, rsz, raw in secs:
                if raw <= raw_pos < raw + rsz:
                    return s_va + (raw_pos - raw)
            return None

        def follow_rel32(op_va: int) -> Optional[int]:
            rr = v2r(op_va)
            if rr is None or rr + 5 > len(exe_bytes):
                return None
            rel = struct.unpack_from("<i", exe_bytes, rr + 1)[0]
            return (op_va + 5 + rel) & 0xFFFFFFFF

        def find_syscall_func(sym: bytes) -> Optional[int]:
            si = exe_bytes.find(sym + b"\x00")
            if si == -1:
                return None
            sva = r2v(si)
            if sva is None:
                return None
            xi = exe_bytes.find(struct.pack("<I", sva))
            if xi == -1 or xi < 6:
                return None
            if exe_bytes[xi - 6] == 0x68:
                fva = struct.unpack_from("<I", exe_bytes, xi - 5)[0]
                if v2r(fva) is not None:
                    return fva
            return None

        # 1. XOR table via AOB: 8B 04 8D [imm32] 33 04 8A 89 44 24
        m_xor = re.search(rb"\x8b\x04\x8d(....)\x33\x04\x8a\x89\x44\x24", exe_bytes, re.S)
        if m_xor:
            xor_va = struct.unpack("<I", m_xor.group(1))[0]
            xr = v2r(xor_va)
            if xr is not None and xr + 32 <= len(exe_bytes):
                base_profile["xor_table_rva"] = xor_va - preferred_base
                xor_keys = struct.unpack_from("<8I", exe_bytes, xr)
                sources["xor_table"] = f"aob(0x{xor_va:08X})"

        # 2. trTimeMS: A1 [g_game] 8B 80 [bworld_off] ... 8B 80 [gametime_off] C3
        f_time = find_syscall_func(b"trTimeMS")
        if f_time:
            fr = v2r(f_time)
            code = exe_bytes[fr : fr + 32]
            if code[0] == 0xA1 and code[5:7] == b"\x8b\x80":
                gg_va = struct.unpack_from("<I", code, 1)[0]
                bw_off = struct.unpack_from("<I", code, 7)[0]
                base_profile["g_game_rva"] = gg_va - preferred_base
                base_profile["bworld_off"] = bw_off
                sources["g_game"] = f"trTimeMS(0x{gg_va:08X})"
            m_gt = re.search(rb"\x8b\x80(....)\xc3", code[11:], re.S)
            if m_gt:
                gt_off = struct.unpack("<I", m_gt.group(1))[0]
                if 0x20 <= gt_off <= 0x400:
                    base_profile["gametime_off"] = gt_off
                    sources["gametime"] = f"trTimeMS(+0x{gt_off:X})"
        else:
            m_gg = re.search(rb"\xa1(....)\x85\xc0\x0f\x84....\x8b\x80\x3c\x01\x00\x00", exe_bytes, re.S)
            if m_gg:
                gg_va = struct.unpack("<I", m_gg.group(1))[0]
                base_profile["g_game_rva"] = gg_va - preferred_base
                sources["g_game"] = f"aob(0x{gg_va:08X})"

        # 3. trCurrentPlayer: A1 [g_game] 8B 80 [cur_player_off] C3
        f_cp = find_syscall_func(b"trCurrentPlayer")
        if f_cp:
            fr = v2r(f_cp)
            code = exe_bytes[fr : fr + 16]
            if code[0] == 0xA1 and code[5:7] == b"\x8b\x80" and code[11] == 0xC3:
                cp_off = struct.unpack_from("<I", code, 7)[0]
                if 0x100 <= cp_off <= 0x1000:
                    base_profile["cur_player_off"] = cp_off
                    sources["cur_player"] = f"trCurrentPlayer(+0x{cp_off:X})"

        # 4. kbGetAgeForPlayer: ... 8B 40 [age_off:u8] C3
        f_age = find_syscall_func(b"kbGetAgeForPlayer")
        if f_age:
            fr = v2r(f_age)
            code = exe_bytes[fr : fr + 48]
            m_a = re.search(rb"\x8b\x40(.)\xc3", code[24:], re.S)
            if m_a:
                ao = m_a.group(1)[0]
                if 0x20 <= ao <= 0xC0:
                    base_profile["age_off"] = ao
                    sources["age"] = f"kbGetAgeForPlayer(+0x{ao:X})"

        # 5. trPlayerResourceCount -> BWorld::getPlayer & BPlayer::getResource
        f_res = find_syscall_func(b"trPlayerResourceCount")
        if f_res:
            fr = v2r(f_res)
            code = exe_bytes[fr : fr + 130]
            gp_idx = code.find(b"\x56\x52\xe8")
            if gp_idx != -1:
                gp_va = follow_rel32(f_res + gp_idx + 2)
                if gp_va and v2r(gp_va) is not None:
                    gpc = exe_bytes[v2r(gp_va) : v2r(gp_va) + 32]
                    m_pc = re.search(rb"\x3b\x41(.).*?\x8b\x49(.)\x8b\x04\x81", gpc, re.S)
                    if m_pc:
                        base_profile["players_cnt_off"] = m_pc.group(1)[0]
                        base_profile["players_arr_off"] = m_pc.group(2)[0]
                        sources["players_arr"] = f"getPlayer(+0x{base_profile['players_arr_off']:X}/+0x{base_profile['players_cnt_off']:X})"

            tail_idx = code.find(b"\x83\xf8\x05\x8b\xce")
            if tail_idx != -1:
                sub = code[tail_idx + 10 : tail_idx + 40]
                p_e8 = sub.find(b"\x50\xe8")
                if p_e8 != -1:
                    rfn_va = follow_rel32(f_res + tail_idx + 10 + p_e8 + 1)
                    if rfn_va and v2r(rfn_va) is not None:
                        rfc = exe_bytes[v2r(rfn_va) : v2r(rfn_va) + 20]
                        m_ro = re.search(rb"\x81\xc1(....)\xe8", rfc, re.S)
                        if m_ro:
                            ro = struct.unpack("<I", m_ro.group(1))[0]
                            if 0x150 <= ro <= 0x400:
                                base_profile["res_off"] = ro
                                base_profile["total_res_off"] = ro + 0x10
                                base_profile["trickle_off"] = ro + 0x18
                                sources["res_off"] = f"getResource(+0x{ro:X})"
    except Exception as exc:
        diag_logger.record_event("resolver", f"PE signature scan exception: {exc}", level="WARNING")

    return base_profile, xor_keys, sources


def _read_civ_from_homecity_xml(hc_filename: str) -> Optional[Tuple[str, str]]:
    if not hc_filename:
        return None
    docs_base = os.path.join(os.path.expanduser("~"), "Documents", "My Games", "Age of Empires 3", "Savegame")
    cand = os.path.join(docs_base, os.path.basename(hc_filename))
    if not os.path.isfile(cand):
        return None
    try:
        with open(cand, "rb") as f:
            raw = f.read(1024)
        txt = raw[2:].decode("utf-16-le", errors="ignore") if raw[:2] == b"\xff\xfe" else raw.decode("utf-8", errors="ignore")
        m = re.search(r"<civ>([^<]+)</civ>", txt, re.I)
        if not m:
            return None
        cname = m.group(1).strip()
        low = cname.lower()
        if any(k in low for k in ("japan", "chin", "india")):
            return cname, "asi"
        if any(k in low for k in ("aztec", "sioux", "lakota", "iroquois", "hauden")):
            return cname, "nat"
        return cname, "eur"
    except Exception:
        return None


class TelemetryReader:
    """
    Strictly Read-Only Live Memory Telemetry Reader for Age of Empires III Complete Collection.
    Supports `age3y.exe`, `age3x.exe`, and `age3.exe` across single-player and multiplayer team games.
    """

    def __init__(
        self,
        process_name: str = "age3y.exe",
        homecity_xml_path: str = DEFAULT_HOMECITY_XML_PATH,
        rate_window_sec: float = 4.0,
    ):
        self.process_name = process_name
        self.homecity_xml_path = homecity_xml_path
        self.coach = CoachEngine(homecity_xml_path=homecity_xml_path)
        self.rate_filter = GatherRateFilter(window_sec=rate_window_sec)

        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._setup_win32()

        self.pid: Optional[int] = None
        self.exe_name: str = ""
        self.exe_path: str = ""
        self.exe_sha16: str = ""
        self.handle: Optional[int] = None
        self.module_base: int = DEFAULT_IMAGE_BASE
        self.offsets: Dict[str, int] = dict(KNOWN_EXE_PROFILES["age3y.exe"])
        self.offset_sources: Dict[str, str] = {}
        self.xor_table: Tuple[int, ...] = DEFAULT_XOR_KEY_TABLE
        self.last_error: str = ""
        self.access_denied_admin: bool = False

        # Active match cached pointers
        self.bworld_addr: int = 0
        self.bplayer_addr: int = 0
        self.local_player_id: int = 0
        self.bhomecity_addr: int = 0
        self.bdeck_addr: int = 0
        self._last_deck_scan_ts: float = 0.0
        self._cached_deck: Tuple[str, List[Dict[str, Any]]] = ("", [])
        self._last_deck_read_ts: float = 0.0
        self._cached_profile: Dict[str, Any] = {}
        self._last_profile_read_ts: float = 0.0
        self._cached_hc_civ: Dict[str, Tuple[str, str]] = {}

        # True pause detection state (requires >= PAUSE_HOLD_WALL_SEC of zero BWorld clock advance)
        self._last_clock_ms: Optional[int] = None
        self._last_clock_change_wall: float = 0.0

        # Diagnostic logging throttle
        self._last_logged_state: str = ""
        self._last_heartbeat_ts: float = 0.0
        self._last_access_denied_log_ts: float = 0.0
        self._last_invalid_log_ts: float = 0.0

    def _setup_win32(self) -> None:
        k = self._kernel32
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE

        k.ReadProcessMemory.argtypes = [
            wintypes.HANDLE,
            wintypes.LPCVOID,
            wintypes.LPVOID,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        k.ReadProcessMemory.restype = wintypes.BOOL

        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.CloseHandle.restype = wintypes.BOOL

        k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE

        k.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k.Process32FirstW.restype = wintypes.BOOL
        k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k.Process32NextW.restype = wintypes.BOOL

        k.Module32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32W)]
        k.Module32FirstW.restype = wintypes.BOOL
        k.Module32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32W)]
        k.Module32NextW.restype = wintypes.BOOL

        k.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        k.QueryFullProcessImageNameW.restype = wintypes.BOOL

    def close(self) -> None:
        if self.handle:
            diag_logger.record_event("telemetry", f"Detached from {self.exe_name} (PID {self.pid})")
            try:
                self._kernel32.CloseHandle(self.handle)
            except Exception:
                pass
            self.handle = None
        self.pid = None
        self.exe_name = ""
        self.exe_path = ""
        self.exe_sha16 = ""
        self.access_denied_admin = False
        self._reset_match_cache()

    def _reset_match_cache(self) -> None:
        self.bworld_addr = 0
        self.bplayer_addr = 0
        self.local_player_id = 0
        self.bhomecity_addr = 0
        self.bdeck_addr = 0
        self._cached_deck = ("", [])
        self._last_clock_ms = None
        self._last_clock_change_wall = 0.0
        self.rate_filter.reset()

    def find_age3_process(self) -> Tuple[Optional[int], str]:
        """Locate running age3y.exe / age3x.exe / age3.exe via read-only Toolhelp32 snapshot."""
        snap = self._kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == wintypes.HANDLE(-1).value:
            return None, ""
        try:
            pe = PROCESSENTRY32W()
            pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            # Prefer TAD (age3y.exe), then TWC (age3x.exe), then Vanilla (age3.exe)
            matches: List[Tuple[int, int, str]] = []
            prio = {"age3y.exe": 0, "age3x.exe": 1, "age3.exe": 2}
            if self._kernel32.Process32FirstW(snap, ctypes.byref(pe)):
                while True:
                    exe = pe.szExeFile.lower()
                    if exe in prio:
                        matches.append((prio[exe], int(pe.th32ProcessID), pe.szExeFile))
                    if not self._kernel32.Process32NextW(snap, ctypes.byref(pe)):
                        break
            if matches:
                matches.sort()
                return matches[0][1], matches[0][2]
        finally:
            self._kernel32.CloseHandle(snap)
        return None, ""

    def find_age3_pid(self) -> Optional[int]:
        pid, _ = self.find_age3_process()
        return pid

    def _query_module_base_and_path(self, pid: int, exe_name: str, handle: int) -> Tuple[int, str]:
        mod_base = DEFAULT_IMAGE_BASE
        exe_path = ""

        # 1. Try Toolhelp32 module snapshot (supports 32-bit AoE3 from 64-bit Python via SNAPMODULE32)
        snap = self._kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, pid)
        if snap and snap != wintypes.HANDLE(-1).value:
            try:
                me = MODULEENTRY32W()
                me.dwSize = ctypes.sizeof(MODULEENTRY32W)
                if self._kernel32.Module32FirstW(snap, ctypes.byref(me)):
                    low_target = exe_name.lower()
                    while True:
                        if me.szModule.lower() == low_target:
                            mod_base = ctypes.cast(me.modBaseAddr, ctypes.c_void_p).value or DEFAULT_IMAGE_BASE
                            exe_path = me.szExePath
                            break
                        if not self._kernel32.Module32NextW(snap, ctypes.byref(me)):
                            break
            finally:
                self._kernel32.CloseHandle(snap)

        # 2. Fallback path query via QueryFullProcessImageNameW
        if not exe_path and handle:
            buf = ctypes.create_unicode_buffer(1024)
            sz = wintypes.DWORD(1024)
            if self._kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(sz)):
                exe_path = buf.value

        return mod_base, exe_path

    def attach(self, pid: Optional[int] = None, exe_name: str = "") -> bool:
        """Open target process strictly READ-ONLY (PROCESS_VM_READ | PROCESS_QUERY_INFORMATION)."""
        if pid is None:
            pid, exe_name = self.find_age3_process()
        if not pid:
            if self.handle:
                self.close()
            return False

        if self.handle and self.pid == pid:
            # Verify process is still alive and readable
            if self.read_bytes(self.module_base, 2) == b"MZ":
                return True
            self.close()

        ctypes.set_last_error(0)
        h = self._kernel32.OpenProcess(READ_ONLY_ACCESS, False, pid)
        if not h:
            err = ctypes.get_last_error()
            self.last_error = f"OpenProcess(PID={pid}, {exe_name}) failed: WinError {err}"
            self.access_denied_admin = (err == 5)
            now = time.time()
            if now - self._last_access_denied_log_ts > 30.0:
                self._last_access_denied_log_ts = now
                hint = " -> AoE3 is likely running as Administrator! Restart AoE3Assistant as Administrator." if err == 5 else ""
                diag_logger.record_event("telemetry", f"{self.last_error}{hint}", level="ERROR")
            return False

        self.pid = pid
        self.exe_name = exe_name or "age3y.exe"
        self.handle = h
        self.access_denied_admin = False
        self.last_error = ""
        self.module_base, self.exe_path = self._query_module_base_and_path(pid, self.exe_name, h)
        self.exe_sha16 = diag_logger.compute_file_sha256_prefix(self.exe_path)

        # Dynamically resolve exact engine offsets from PE binary (supports ANY patch / expansion!)
        exe_bytes = b""
        if self.exe_path and os.path.isfile(self.exe_path):
            try:
                with open(self.exe_path, "rb") as f:
                    exe_bytes = f.read()
            except Exception as exc:
                diag_logger.record_event("resolver", f"Could not read exe on disk ({exc}); using known table", level="WARNING")

        self.offsets, self.xor_table, self.offset_sources = _resolve_offsets_from_pe_bytes(
            exe_bytes, self.exe_name, self.module_base
        )

        # Double-check live XOR table straight from running process RAM!
        live_xor_raw = self.read_bytes(self.module_base + self.offsets["xor_table_rva"], 32)
        if len(live_xor_raw) == 32:
            live_keys = struct.unpack("<8I", live_xor_raw)
            if any(k != 0 for k in live_keys):
                self.xor_table = live_keys

        # Refresh AoE3 profile settings for this expansion
        self._cached_profile = diag_logger.read_aoe3_profile_settings(self.exe_name)
        self._last_profile_read_ts = time.time()

        diag_logger.record_event(
            "telemetry",
            (
                f"Attached READ-ONLY to {self.exe_name} (PID={pid}) | base=0x{self.module_base:08X} "
                f"| sha={self.exe_sha16 or 'n/a'} | path='{self.exe_path}' "
                f"| g_game=0x{self.module_base + self.offsets['g_game_rva']:08X} "
                f"| xor_table=0x{self.module_base + self.offsets['xor_table_rva']:08X} "
                f"| res_off=+0x{self.offsets['res_off']:X} | total_off=+0x{self.offsets['total_res_off']:X} "
                f"| age_off=+0x{self.offsets['age_off']:X} | gametime_off=+0x{self.offsets['gametime_off']:X} "
                f"| cur_player_off=+0x{self.offsets['cur_player_off']:X} "
                f"| sources={json.dumps(self.offset_sources)}"
            ),
            level="INFO",
        )
        return True

    def read_bytes(self, addr: int, size: int) -> bytes:
        if not self.handle or addr <= 0x10000 or size <= 0:
            return b""
        buf = ctypes.create_string_buffer(size)
        n_read = ctypes.c_size_t(0)
        ok = self._kernel32.ReadProcessMemory(
            self.handle,
            ctypes.c_void_p(addr),
            buf,
            size,
            ctypes.byref(n_read),
        )
        if ok and n_read.value > 0:
            return buf.raw[: n_read.value]
        return b""

    def read_u32(self, addr: int) -> Optional[int]:
        b = self.read_bytes(addr, 4)
        return struct.unpack("<I", b)[0] if len(b) == 4 else None

    def read_i32(self, addr: int) -> Optional[int]:
        b = self.read_bytes(addr, 4)
        return struct.unpack("<i", b)[0] if len(b) == 4 else None

    def read_f32(self, addr: int) -> Optional[float]:
        b = self.read_bytes(addr, 4)
        if len(b) == 4:
            val = struct.unpack("<f", b)[0]
            if math.isfinite(val):
                return val
        return None

    def read_utf16(self, addr: int, max_chars: int = 64) -> str:
        if not addr or addr < 0x10000:
            return ""
        b = self.read_bytes(addr, max_chars * 2)
        if not b:
            return ""
        try:
            text = b.decode("utf-16-le", errors="ignore")
            return text.split("\x00")[0].strip()
        except Exception:
            return ""

    def decode_xor_resources(self, res_array_ptr: int, allow_negative: bool = False) -> Optional[Dict[str, float]]:
        """Decode AoE3's 8-DWORD XOR-obfuscated BResourceArray strictly validating every float."""
        if not res_array_ptr or res_array_ptr < 0x10000 or (res_array_ptr & 3) != 0:
            return None
        raw = self.read_bytes(res_array_ptr, 32)
        if len(raw) != 32:
            return None
        enc = struct.unpack("<8I", raw)
        dec: List[float] = []
        lo = -5000.0 if allow_negative else -50.0
        for i in range(8):
            u = enc[i] ^ self.xor_table[i]
            f = struct.unpack("<f", struct.pack("<I", u))[0]
            if not math.isfinite(f) or f < lo or f > MAX_VALID_RESOURCE:
                return None
            # Reject subnormal garbage floats like 1.2e-38
            if 0.0 < abs(f) < 1e-6:
                f = 0.0
            dec.append(f)
        return {
            "coin": max(0.0, dec[0]),
            "wood": max(0.0, dec[1]),
            "food": max(0.0, dec[2]),
            "fame": max(0.0, dec[3]),
            "skill_points": max(0.0, dec[4]),
            "xp": max(0.0, dec[5]),
            "shipments_earned": max(0.0, dec[6]),
            "export": max(0.0, dec[7]),
        }

    def _validate_bplayer(self, bp_addr: int, expected_pid: Optional[int] = None) -> bool:
        if not bp_addr or bp_addr < 0x10000 or (bp_addr & 3) != 0:
            return False
        res_off = self.offsets["res_off"]
        hdr = self.read_bytes(bp_addr, res_off + 0x20)
        if len(hdr) < res_off + 0x08:
            return False
        pid_val = struct.unpack_from("<I", hdr, 0x000)[0]
        if not (1 <= pid_val <= 16):
            return False
        if expected_pid is not None and pid_val != expected_pid:
            return False
        pop = struct.unpack_from("<I", hdr, self.offsets["pop_off"])[0]
        pop_cap = struct.unpack_from("<I", hdr, self.offsets["pop_cap_off"])[0]
        if pop > 600 or pop_cap > 600:
            return False
        res_ptr = struct.unpack_from("<I", hdr, res_off)[0]
        res = self.decode_xor_resources(res_ptr)
        return res is not None

    def _resolve_active_match(self) -> Tuple[int, int, int, int]:
        """
        Resolve `(bworld, bplayer, local_player_id, game_time_ms)` via official static chain.
        Returns `(0, 0, 0, 0)` cleanly whenever not in an active match.
        """
        g_game = self.read_u32(self.module_base + self.offsets["g_game_rva"]) or 0
        if g_game < 0x10000:
            return 0, 0, 0, 0

        bworld = self.read_u32(g_game + self.offsets["bworld_off"]) or 0
        if bworld < 0x10000:
            return 0, 0, 0, 0

        p_arr = self.read_u32(bworld + self.offsets["players_arr_off"]) or 0
        p_cnt = self.read_u32(bworld + self.offsets["players_cnt_off"]) or 0
        if p_arr < 0x10000 or not (2 <= p_cnt <= 16):
            return 0, 0, 0, 0

        # Official trTimeMS(): *(BWorld + 0x108)
        gt_ms = self.read_i32(bworld + self.offsets["gametime_off"])
        if gt_ms is None or gt_ms < 0 or gt_ms > 24 * 3600 * 1000:
            return 0, 0, 0, 0

        # Official trCurrentPlayer(): *(g_game + 0x3C0) -> exact local human player slot (1..8)!
        cur_pid = self.read_i32(g_game + self.offsets["cur_player_off"]) or 0

        chosen_bp = 0
        chosen_pid = 0

        # 1. Prefer exact local human player ID from trCurrentPlayer()
        if 1 <= cur_pid < p_cnt:
            cand = self.read_u32(p_arr + cur_pid * 4) or 0
            if self._validate_bplayer(cand, expected_pid=cur_pid):
                chosen_bp = cand
                chosen_pid = cur_pid

        # 2. Fallback (e.g. observer / replay mode where cur_pid == 0): first valid player
        if not chosen_bp:
            for idx in range(1, p_cnt):
                cand = self.read_u32(p_arr + idx * 4) or 0
                if self._validate_bplayer(cand, expected_pid=idx):
                    chosen_bp = cand
                    chosen_pid = idx
                    break

        if not chosen_bp:
            now = time.time()
            if now - self._last_invalid_log_ts > 15.0:
                self._last_invalid_log_ts = now
                diag_logger.record_event(
                    "telemetry",
                    f"BWorld=0x{bworld:08X} p_cnt={p_cnt} cur_pid={cur_pid} gt_ms={gt_ms} but no valid BPlayer found (possible offset mismatch on this exe build)",
                    level="WARNING",
                )
            return 0, 0, 0, 0

        return bworld, chosen_bp, chosen_pid, int(gt_ms)

    def _validate_bdeck(self, deck_addr: int) -> bool:
        vt_expected = self.offsets.get("vtable_bdeck", 0)
        if not vt_expected or not deck_addr or deck_addr < 0x10000:
            return False
        raw = self.read_bytes(deck_addr, 0x24)
        if len(raw) < 0x24:
            return False
        vt, _, name_ptr, _, tech_ptr, count, _, _state_ptr = struct.unpack_from("<8I", raw, 0)
        return vt == vt_expected and 1 <= count <= 60 and tech_ptr > 0x10000 and name_ptr > 0x10000

    def _scan_bdeck_once(self) -> int:
        vt_deck = self.offsets.get("vtable_bdeck", 0)
        if not vt_deck:
            return 0
        pat_deck = struct.pack("<I", vt_deck)
        is_64 = ctypes.sizeof(ctypes.c_void_p) == 8
        mbi = MEMORY_BASIC_INFORMATION64() if is_64 else MEMORY_BASIC_INFORMATION32()
        mbi_size = ctypes.sizeof(mbi)
        addr = 0x01000000
        best_deck = 0
        best_score = -1
        while addr < 0x7FFF0000:
            if not self._kernel32.VirtualQueryEx(self.handle, ctypes.c_void_p(addr), ctypes.byref(mbi), mbi_size):
                break
            base = int(mbi.BaseAddress)
            size = int(mbi.RegionSize)
            if size <= 0:
                break
            prot = int(mbi.Protect)
            if (
                int(mbi.State) == MEM_COMMIT
                and size <= 16 * 1024 * 1024
                and not (prot & (PAGE_GUARD | PAGE_NOACCESS))
                and (prot & (PAGE_READWRITE | PAGE_WRITECOPY))
            ):
                raw = self.read_bytes(base, size)
                pos = 0
                while True:
                    idx = raw.find(pat_deck, pos)
                    if idx == -1:
                        break
                    if (idx & 3) == 0 and idx + 0x24 <= len(raw):
                        cand = base + idx
                        _vt, active_flag, name_ptr, _gid, tech_ptr, cnt, _cap, _sp = struct.unpack_from("<8I", raw, idx)
                        if 10 <= cnt <= 60 and tech_ptr > 0x10000 and name_ptr > 0x10000:
                            nm = self.read_utf16(name_ptr, 32)
                            if nm:
                                sc = (100 if active_flag == 1 else 0) + cnt
                                if sc > best_score:
                                    best_score = sc
                                    best_deck = cand
                    pos = idx + 4
            addr = base + size
        return best_deck

    def _read_live_deck_cached(self) -> Tuple[str, List[Dict[str, Any]]]:
        now = time.time()
        # Only refresh deck every 2.0 seconds to keep CPU near 0%!
        if self._cached_deck[1] and (now - self._last_deck_read_ts < 2.0):
            return self._cached_deck

        self._last_deck_read_ts = now
        cards = load_deck_from_homecity_xml(self.homecity_xml_path, "Eco Instant Spam")
        deck_name = "Eco Instant Spam"

        if not self._validate_bdeck(self.bdeck_addr) and (now - self._last_deck_scan_ts > 12.0):
            self._last_deck_scan_ts = now
            self.bdeck_addr = self._scan_bdeck_once()

        if self._validate_bdeck(self.bdeck_addr):
            raw = self.read_bytes(self.bdeck_addr, 0x60)
            if len(raw) >= 0x24:
                name_ptr = struct.unpack_from("<I", raw, 0x08)[0]
                tech_ptr = struct.unpack_from("<I", raw, 0x10)[0]
                count = struct.unpack_from("<I", raw, 0x14)[0]
                state_ptr = struct.unpack_from("<I", raw, 0x1C)[0]
                live_name = self.read_utf16(name_ptr, 40)
                if live_name:
                    deck_name = live_name
                dbids: List[int] = []
                if tech_ptr > 0x10000 and 1 <= count <= 60:
                    tb = self.read_bytes(tech_ptr, count * 4)
                    if len(tb) == count * 4:
                        dbids = list(struct.unpack(f"<{count}I", tb))
                # Inspect BCard state entries gently (guard against interpreting raw pointers/IDs as used_count)
                used_map: Dict[int, int] = {}
                if state_ptr > 0x10000 and 1 <= count <= 60:
                    sb = self.read_bytes(state_ptr, count * 4)
                    if len(sb) == count * 4:
                        svals = struct.unpack(f"<{count}I", sb)
                        if all(v <= 10 for v in svals):
                            for idx, v in enumerate(svals):
                                if v > 0:
                                    used_map[idx] = v
                for idx, c in enumerate(cards):
                    if idx < len(dbids) and dbids[idx] in CARD_BY_DBID:
                        meta = CARD_BY_DBID[dbids[idx]]
                        c["dbid"] = meta["dbid"]
                        c["tech"] = meta["tech"]
                        c["code"] = meta["tech"]
                        c["name"] = meta["name"]
                        c["short_desc"] = meta["short_desc"]
                        c["category"] = meta["category"]
                    uc = used_map.get(idx, 0)
                    c["used_count"] = uc
                    c["used"] = uc > 0

        self._cached_deck = (deck_name, cards)
        return self._cached_deck

    def _get_profile_cached(self) -> Dict[str, Any]:
        now = time.time()
        if not self._cached_profile or (now - self._last_profile_read_ts > 30.0):
            self._cached_profile = diag_logger.read_aoe3_profile_settings(self.exe_name or "age3y.exe")
            self._last_profile_read_ts = now
        return self._cached_profile

    def _make_empty_snapshot(
        self,
        match_state: str,
        status_text: str,
        game_running: bool,
        pid: int = 0,
    ) -> Dict[str, Any]:
        prof = self._get_profile_cached()
        base: Dict[str, Any] = {
            "connected": game_running,
            "process_attached": bool(self.handle),
            "game_running": game_running,
            "in_match": False,
            "is_playing": False,
            "is_paused": False,
            "match_state": match_state,
            "status_text": status_text,
            "access_denied_admin": self.access_denied_admin,
            "last_error": self.last_error,
            "process_name": self.exe_name or "age3y.exe",
            "pid": pid,
            "local_player_id": 0,
            "player_name": "",
            "civ": "",
            "civ_id": -1,
            "civ_family": "eur",
            "homecity": "",
            "homecity_file": "",
            "homecity_xml": "",
            "food": 0.0,
            "wood": 0.0,
            "coin": 0.0,
            "fame": 0.0,
            "export": 0.0,
            "food_per_sec": 0.0,
            "wood_per_sec": 0.0,
            "coin_per_sec": 0.0,
            "xp_per_sec": 0.0,
            "export_per_sec": 0.0,
            "food_per_min": 0.0,
            "wood_per_min": 0.0,
            "coin_per_min": 0.0,
            "xp_per_min": 0.0,
            "export_per_min": 0.0,
            "rate_source": {},
            "trickle": {},
            "pop": 0,
            "pop_cap": 0,
            "pop_headroom": 0,
            "villagers": 0,
            "shipments_available": 0,
            "total_shipments_earned": 0,
            "next_shipment_number": 0,
            "xp_current": 0.0,
            "xp_needed_next": 0,
            "xp_needed": 0,
            "xp_next_threshold": 0.0,
            "xp_prev_threshold": 0.0,
            "xp_progress_pct": 0.0,
            "age": 0,
            "age_roman": "",
            "age_name": "",
            "game_time_ms": 0,
            "game_time_sec": 0.0,
            "ui_minimized": bool(prof.get("optionminimizedui", True)),
            "ui_show_villager_tasks": bool(prof.get("optionuishowvillagertasks", True)),
            "ui_windowed": bool(prof.get("optiongrfxwindowmode", True)),
            "deck_name": "",
            "deck_card_count": 0,
            "cards": [],
            "cards_used_count": 0,
            "cards_remaining_count": 0,
            "cards_used_names": [],
            "cards_unused_names": [],
            "next_recommended_card": "",
            "recommended_card": None,
            "coach_advice": status_text,
            "coach_advice_list": [status_text],
            "alerts": [],
            "in_war": False,
            "war_status": "PEACE",
            "unit_loss_count": 0,
            "tc_idle_sec": 0.0,
            "tc_batch_timer_sec": 0.0,
            "tc_batch_cycle_sec": 0.0,
            "tc_batch_remaining_sec": 0.0,
            "tc_idle_warning": False,
            "tc_status": "",
            "tc_batch_status": "",
        }
        try:
            coach_res = self.coach.evaluate(base)
            if isinstance(coach_res, dict):
                base.update(coach_res)
        except Exception:
            pass
        return base

    def get_game_not_running_snapshot(self) -> Dict[str, Any]:
        self._reset_match_cache()
        if self.access_denied_admin:
            msg = "Access denied — AoE3 is running as Admin. Run AoE3Assistant as Administrator."
        else:
            msg = "Game not running — run a game (waiting for match...)"
        return self._make_empty_snapshot("GAME_NOT_RUNNING", msg, game_running=False, pid=0)

    def get_waiting_for_match_snapshot(self) -> Dict[str, Any]:
        self._reset_match_cache()
        return self._make_empty_snapshot(
            "WAITING_FOR_MATCH",
            "AoE3 running — waiting for a match to start...",
            game_running=True,
            pid=self.pid or 0,
        )

    def _log_state_transition(self, snap: Dict[str, Any]) -> None:
        st = snap["match_state"]
        now = time.time()
        if st != self._last_logged_state:
            self._last_logged_state = st
            diag_logger.record_event(
                "state",
                (
                    f"State -> {st} | exe={snap['process_name']} pid={snap['pid']} "
                    f"player={snap['local_player_id']}:'{snap['player_name']}' civ={snap['civ']}({snap['civ_family']}) "
                    f"age={snap['age']} t={snap['game_time_sec']:.1f}s "
                    f"F={snap['food']:.1f}({snap['food_per_sec']:.2f}/s) "
                    f"W={snap['wood']:.1f}({snap['wood_per_sec']:.2f}/s) "
                    f"C={snap['coin']:.1f}({snap['coin_per_sec']:.2f}/s) "
                    f"XP={snap['xp_current']:.1f}({snap['xp_per_sec']:.2f}/s)"
                ),
            )
        if snap["in_match"] and (now - self._last_heartbeat_ts >= 30.0):
            self._last_heartbeat_ts = now
            summary = {
                "state": st,
                "t": round(snap["game_time_sec"], 1),
                "pid_slot": snap["local_player_id"],
                "civ": f"{snap['civ']}({snap['civ_family']})",
                "age": snap["age"],
                "F": round(snap["food"], 1),
                "W": round(snap["wood"], 1),
                "C": round(snap["coin"], 1),
                "E": round(snap["export"], 1),
                "XP": round(snap["xp_current"], 1),
                "F/s": snap["food_per_sec"],
                "W/s": snap["wood_per_sec"],
                "C/s": snap["coin_per_sec"],
                "E/s": snap["export_per_sec"],
                "XP/s": snap["xp_per_sec"],
                "pop": f"{snap['pop']}/{snap['pop_cap']}",
                "vills": snap["villagers"],
                "src": snap["rate_source"],
            }
            diag_logger.record_snapshot_summary(summary)
            diag_logger.get_logger("heartbeat").info(json.dumps(summary))

    def get_runtime_diagnostics(self) -> Dict[str, Any]:
        return {
            "pid": self.pid,
            "exe_name": self.exe_name,
            "exe_path": self.exe_path,
            "exe_sha16": self.exe_sha16,
            "module_base": f"0x{self.module_base:08X}",
            "offsets": {k: f"0x{v:X}" for k, v in self.offsets.items()},
            "offset_sources": self.offset_sources,
            "xor_table": [f"0x{k:08X}" for k in self.xor_table],
            "bworld_addr": f"0x{self.bworld_addr:08X}",
            "bplayer_addr": f"0x{self.bplayer_addr:08X}",
            "local_player_id": self.local_player_id,
            "bdeck_addr": f"0x{self.bdeck_addr:08X}",
            "rate_source": dict(self.rate_filter.source_summary),
            "access_denied_admin": self.access_denied_admin,
            "last_error": self.last_error,
            "profile": self._cached_profile,
        }

    def read_snapshot(self) -> Dict[str, Any]:
        """
        Read complete live telemetry snapshot (strictly READ-ONLY).
        Guaranteed clean 0 defaults whenever game is closed or not in an active match.
        """
        target_pid, target_exe = self.find_age3_process()
        if not target_pid:
            if self.handle:
                self.close()
            self.access_denied_admin = False
            snap = self.get_game_not_running_snapshot()
            self._log_state_transition(snap)
            return snap

        if not self.attach(target_pid, target_exe):
            snap = self.get_game_not_running_snapshot()
            self._log_state_transition(snap)
            return snap

        bworld, bp, local_pid, game_time_ms = self._resolve_active_match()
        if not bworld or not bp:
            snap = self.get_waiting_for_match_snapshot()
            self._log_state_transition(snap)
            return snap

        # Detect new match / player switch -> clean filter reset!
        if bworld != self.bworld_addr or bp != self.bplayer_addr or local_pid != self.local_player_id:
            diag_logger.record_event(
                "match",
                f"Active match attached: BWorld=0x{bworld:08X} BPlayer=0x{bp:08X} local_player_id={local_pid} gt_ms={game_time_ms}",
            )
            self._reset_match_cache()
            self.bworld_addr = bworld
            self.bplayer_addr = bp
            self.local_player_id = local_pid
            self.bhomecity_addr = self.read_u32(bp + self.offsets["bhc_off"]) or 0

        live = self._read_live_bplayer_snapshot(bp, local_pid, game_time_ms)
        if live is None:
            snap = self.get_waiting_for_match_snapshot()
            self._log_state_transition(snap)
            return snap

        try:
            coach_fields = self.coach.evaluate(live)
            if isinstance(coach_fields, dict):
                live.update(coach_fields)
        except Exception as exc:
            diag_logger.record_event("coach", f"Coach evaluate error: {exc}", level="WARNING")

        self._log_state_transition(live)
        return live

    def _read_civ(self, bp: int, data: bytes, hc_file: str) -> Tuple[int, str, str]:
        # Official BPlayer::getCiv(): if *(bp+0x24) > 0 -> *(*(bp+0x20))
        try:
            civ_cnt = struct.unpack_from("<i", data, 0x24)[0]
            civ_ptr = struct.unpack_from("<I", data, 0x20)[0]
            if 1 <= civ_cnt <= 8 and civ_ptr > 0x10000:
                cid = self.read_i32(civ_ptr)
                if cid is not None and cid in CIV_INFO:
                    nm, fam = CIV_INFO[cid]
                    return cid, nm, fam
        except Exception:
            pass
        # Fallback: parse <civ> from local HomeCity XML filename
        if hc_file:
            if hc_file not in self._cached_hc_civ:
                parsed = _read_civ_from_homecity_xml(hc_file)
                if parsed:
                    self._cached_hc_civ[hc_file] = parsed
            if hc_file in self._cached_hc_civ:
                nm, fam = self._cached_hc_civ[hc_file]
                return -1, nm, fam
        return -1, "Unknown", "eur"

    def _read_live_bplayer_snapshot(self, bp: int, local_pid: int, game_time_ms: int) -> Optional[Dict[str, Any]]:
        read_len = max(0x4A0, self.offsets["xp_prev_off"] + 0x10)
        data = self.read_bytes(bp, read_len)
        if len(data) < self.offsets["total_res_off"] + 0x10:
            return None

        res_ptr = struct.unpack_from("<I", data, self.offsets["res_off"])[0]
        total_ptr = struct.unpack_from("<I", data, self.offsets["total_res_off"])[0]
        trickle_ptr = struct.unpack_from("<I", data, self.offsets["trickle_off"])[0]

        stock = self.decode_xor_resources(res_ptr)
        if stock is None:
            return None

        total_gathered = self.decode_xor_resources(total_ptr) if total_ptr > 0x10000 else None
        trickle = self.decode_xor_resources(trickle_ptr, allow_negative=True) if trickle_ptr > 0x10000 else None

        # True pause detection against official BWorld simulation clock (+0x108)
        now_wall = time.time()
        if self._last_clock_ms is None or game_time_ms != self._last_clock_ms:
            self._last_clock_ms = game_time_ms
            self._last_clock_change_wall = now_wall
            is_paused = False
        else:
            is_paused = (now_wall - self._last_clock_change_wall) >= PAUSE_HOLD_WALL_SEC

        is_playing = not is_paused
        match_state = "PAUSED" if is_paused else "PLAYING"
        status_text = "In Match — Paused" if is_paused else "In Match — Playing"

        game_time_sec = round(game_time_ms / 1000.0, 3)
        rates = self.rate_filter.update(
            game_time_sec=game_time_sec,
            stock=stock,
            total_gathered=total_gathered,
            trickle=trickle,
            is_paused=is_paused,
        )

        name_ptr = struct.unpack_from("<I", data, 0x004)[0]
        raw_age = struct.unpack_from("<i", data, self.offsets["age_off"])[0]
        age = max(1, min(5, raw_age + 1)) if 0 <= raw_age <= 5 else 1
        pop = struct.unpack_from("<I", data, self.offsets["pop_off"])[0]
        pop_cap = struct.unpack_from("<I", data, self.offsets["pop_cap_off"])[0]
        hc_file_ptr = struct.unpack_from("<I", data, self.offsets["hc_file_off"])[0]

        vills_58 = struct.unpack_from("<I", data, 0x058)[0] if len(data) >= 0x5C else 0
        vills_350 = struct.unpack_from("<I", data, 0x350)[0] if len(data) >= 0x354 else 0
        villagers = vills_350 if 0 <= vills_350 <= 120 else (vills_58 if vills_58 <= 120 else 0)

        shipments_avail = 0
        xp_next = 0.0
        xp_prev = 0.0
        if len(data) >= self.offsets["xp_prev_off"] + 4:
            sa = struct.unpack_from("<I", data, self.offsets["shipments_avail_off"])[0]
            shipments_avail = sa if sa <= 100 else 0
            xn = struct.unpack_from("<f", data, self.offsets["xp_next_off"])[0]
            xp = struct.unpack_from("<f", data, self.offsets["xp_prev_off"])[0]
            if math.isfinite(xn) and 0.0 < xn < 1e7:
                xp_next = xn
            if math.isfinite(xp) and 0.0 <= xp < 1e7:
                xp_prev = xp

        xp_cur = round(stock["xp"], 2)
        ships_earned = int(round(stock["shipments_earned"]))
        xp_needed = max(0, int(round(xp_next - xp_cur))) if xp_next > 0 else 0
        span = max(1.0, xp_next - xp_prev) if xp_next > xp_prev else 1.0
        xp_pct = round(min(100.0, max(0.0, ((xp_cur - xp_prev) / span) * 100.0)), 1) if xp_next > 0 else 0.0

        player_name = self.read_utf16(name_ptr, 32) or f"Player {local_pid}"
        hc_file = self.read_utf16(hc_file_ptr, 64)
        civ_id, civ_name, civ_family = self._read_civ(bp, data, hc_file)
        prof = self._get_profile_cached()

        deck_name, cards = self._read_live_deck_cached()
        cards_used_count = sum(1 for c in cards if c.get("used", False))
        cards_remaining_count = len(cards) - cards_used_count

        fps = rates["food"]
        wps = rates["wood"]
        cps = rates["coin"]
        xps = rates["xp"]
        eps = rates["export"]

        return {
            "connected": True,
            "process_attached": True,
            "game_running": True,
            "in_match": True,
            "is_playing": is_playing,
            "is_paused": is_paused,
            "match_state": match_state,
            "status_text": status_text,
            "access_denied_admin": False,
            "last_error": "",
            "process_name": self.exe_name,
            "exe_path": self.exe_path,
            "pid": self.pid or 0,
            "local_player_id": local_pid,
            "player_name": player_name,
            "civ": civ_name,
            "civ_id": civ_id,
            "civ_family": civ_family,
            "homecity": os.path.basename(hc_file).replace("sp_", "").replace("_homecity.xml", "") if hc_file else "",
            "homecity_file": hc_file,
            "homecity_xml": hc_file,
            "food": round(stock["food"], 2),
            "wood": round(stock["wood"], 2),
            "coin": round(stock["coin"], 2),
            "fame": round(stock["fame"], 2),
            "export": round(stock["export"], 2),
            "food_per_sec": round(fps, 2),
            "wood_per_sec": round(wps, 2),
            "coin_per_sec": round(cps, 2),
            "xp_per_sec": round(xps, 2),
            "export_per_sec": round(eps, 2),
            "food_per_min": round(fps * 60.0, 1),
            "wood_per_min": round(wps * 60.0, 1),
            "coin_per_min": round(cps * 60.0, 1),
            "xp_per_min": round(xps * 60.0, 1),
            "export_per_min": round(eps * 60.0, 1),
            "rate_source": dict(self.rate_filter.source_summary),
            "trickle": {k: round(trickle[k], 2) for k in ("food", "wood", "coin", "xp", "export")} if trickle else {},
            "pop": int(pop),
            "pop_cap": int(pop_cap),
            "pop_headroom": max(0, int(pop_cap) - int(pop)),
            "villagers": int(villagers),
            "shipments_available": int(shipments_avail),
            "total_shipments_earned": ships_earned,
            "next_shipment_number": ships_earned + 1,
            "xp_current": xp_cur,
            "xp_needed_next": xp_needed,
            "xp_needed": xp_needed,
            "xp_next_threshold": round(xp_next, 2),
            "xp_prev_threshold": round(xp_prev, 2),
            "xp_progress_pct": xp_pct,
            "age": age,
            "age_roman": AGE_ROMAN.get(age, str(age)),
            "age_name": AGE_NAME.get(age, f"Age {age}"),
            "game_time_ms": game_time_ms,
            "game_time_sec": game_time_sec,
            "ui_minimized": bool(prof.get("optionminimizedui", True)),
            "ui_show_villager_tasks": bool(prof.get("optionuishowvillagertasks", True)),
            "ui_windowed": bool(prof.get("optiongrfxwindowmode", True)),
            "deck_name": deck_name,
            "deck_card_count": len(cards),
            "cards": cards,
            "cards_used_count": cards_used_count,
            "cards_remaining_count": cards_remaining_count,
            "cards_used_names": [c["name"] for c in cards if c.get("used", False)],
            "cards_unused_names": [c["name"] for c in cards if not c.get("used", False)],
        }

    get_telemetry = read_snapshot
    read = read_snapshot
    poll = read_snapshot
    snapshot = read_snapshot
    get_state = read_snapshot


_default_reader: Optional[TelemetryReader] = None


def get_reader() -> TelemetryReader:
    global _default_reader
    if _default_reader is None:
        _default_reader = TelemetryReader()
    return _default_reader


def read_snapshot() -> Dict[str, Any]:
    return get_reader().read_snapshot()


get_telemetry = read_snapshot
read_telemetry = read_snapshot
get_snapshot = read_snapshot

AoE3Telemetry = TelemetryReader
MemoryReader = TelemetryReader


def push_telemetry_snapshot(
    snapshot: Dict[str, Any],
    server_urls: List[str],
    timeout: float = 0.8,
) -> bool:
    payload = json.dumps(snapshot).encode("utf-8")
    ok_any = False
    for base_url in server_urls:
        if not base_url:
            continue
        url = base_url.rstrip("/")
        if not url.endswith("/api/telemetry"):
            url = f"{url}/api/telemetry"
        try:
            req = urllib.request.Request(
                url,
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "AoE3Assistant-Telemetry/2.0.0",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if 200 <= resp.status < 300:
                    ok_any = True
        except Exception:
            pass
    return ok_any


def main() -> None:
    parser = argparse.ArgumentParser(description="AoE3 Read-Only Live Memory Telemetry Daemon v2.0.0")
    parser.add_argument("--server", default=os.environ.get("AOE3_SERVER_URL", "http://127.0.0.1:8765"))
    parser.add_argument("--remote-url", default=os.environ.get("AOE3_REMOTE_URL", ""))
    parser.add_argument("--interval", type=float, default=0.5)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()

    diag_logger.log_startup_banner("2.0.0-cli")
    reader = TelemetryReader()
    targets = [args.server] + ([args.remote_url] if args.remote_url else [])

    if args.once:
        snap = reader.read_snapshot()
        push_telemetry_snapshot(snap, targets)
        print(json.dumps(snap, indent=2))
        return

    print(f"[telemetry.py v2.0.0] Read-only AoE3 telemetry loop -> {targets}")
    try:
        while True:
            t0 = time.time()
            snap = reader.read_snapshot()
            pushed = push_telemetry_snapshot(snap, targets)
            st = snap.get("match_state", "UNKNOWN")
            print(
                f"[{st}] {snap.get('process_name')} PID={snap.get('pid')} P{snap.get('local_player_id')} "
                f"t={snap.get('game_time_sec'):.1f}s "
                f"F={snap.get('food'):.0f}(+{snap.get('food_per_sec'):.1f}/s) "
                f"W={snap.get('wood'):.0f}(+{snap.get('wood_per_sec'):.1f}/s) "
                f"C={snap.get('coin'):.0f}(+{snap.get('coin_per_sec'):.1f}/s) "
                f"XP={snap.get('xp_current'):.0f}(+{snap.get('xp_per_sec'):.1f}/s) "
                f"Pop={snap.get('pop')}/{snap.get('pop_cap')} Push={pushed}"
            )
            elapsed = time.time() - t0
            time.sleep(max(0.1, args.interval - elapsed))
    except KeyboardInterrupt:
        pass
    finally:
        reader.close()


if __name__ == "__main__":
    main()
