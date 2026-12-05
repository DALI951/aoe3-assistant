"""
AoE3 Assistant — Standalone Live AI Coach & Screen Watcher (pc-app/ai_coach.py) - v2.1.0

100% decoupled from the native resource-rate overlay (`native_overlay.py`) and
memory rate calculation (`telemetry.py`). Never reads opponent memory or fog-of-war:
enemy intel comes strictly from what is visibly rendered on YOUR OWN screen.

Low-end PC design:
- Zero heavy dependencies (pure Python stdlib `urllib.request` + Pillow already bundled).
- When `coach_enabled` is False: zero captures, zero API calls, zero background work (0% CPU).
- Separate `coach_vision_enabled` toggle so ultra-low-end PCs can run instant offline macro
  mistake detection + instant AoE3 unit counter Q&A with zero screenshot overhead.
- Win32 GDI client-area capture downscaled to 768px JPEG (~35-55 KB) every 6-20s (default 8s),
  gated by a <0.5 ms grayscale dHash + mean-delta check so static screens skip API calls.
- Uses the current Gemini Interactions API (`POST /v1/interactions`):
    * Screen Watcher : `gemini-3.5-flash-lite` (`thinking_level="minimal"`)
    * Quick Q&A (F10): `gemini-4-hydrogen`     (`thinking_level="low"`)
- Ultra-short, AoE3-only output: watcher tips <= 10 words (or silent), Q&A <= 16 words.
- API key stored separately in `%LOCALAPPDATA%\\AoE3Assistant\\coach_secret.json`
  (never placed in config.json, never printed into logs or diagnostic exports).
"""

import base64
from collections import deque
import ctypes
from ctypes import wintypes
import difflib
import io
import json
import os
import re
import threading
import time
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple
import urllib.error
import urllib.request

from PIL import Image

import diag_logger

# ---------------------------------------------------------------------------
# Constants & API Secret Storage (isolated from config.json & diag exports!)
# ---------------------------------------------------------------------------
SECRET_FILE_PATH = os.path.join(diag_logger.APP_DATA_DIR, "coach_secret.json")

INTERACTIONS_URL_V1 = "https://generativelanguage.googleapis.com/v1/interactions"
INTERACTIONS_URL_BETA = "https://generativelanguage.googleapis.com/v1beta/interactions"
API_REVISION_HEADER = "2026-05-20"

DEFAULT_WATCH_MODEL = "gemini-3.5-flash-lite"
DEFAULT_ASK_MODEL = "gemini-4-hydrogen"

VALID_INTERVALS = (6, 8, 12, 20)

# Strictly enforced system prompts — ultra-terse, AoE3-only, zero fluff, verified TAD/TWC counter rules
WATCH_SYSTEM_PROMPT = (
    "You are an ultra-concise Age of Empires III: Complete Collection (2007/TAD/TWC) live coach.\n"
    "You see ONLY the player's own screen and their live stats. NEVER invent hidden info.\n"
    "AoE3 counter rules (use these strictly — NEVER give wrong counters!):\n"
    "- Heavy Inf (Musk/Jan/Ashigaru/Sepoy/Tomahawk/Pike/Halb/Dopp/Samurai/Rodelero) BEATS Heavy Cav & Coyote/Shock melee, LOSES BADLY to Light Inf (Skirms/Streltsy/Longbow/Yumi/Gurkha/Xbow/CKN) & Artillery.\n"
    "- Light Inf (Skirm/Strelet/Cassador/Yumi/Gurkha/Longbow/Xbow/CKN/Jaeger) BEATS Heavy Inf & Light Cav (Dragoons/Cav Archers/Ruyters/Zamburaks/Howdahs/Keshiks/War Wagons/Eagle Runner Knights), LOSES BADLY to Heavy Cav & Artillery & Abus Guns.\n"
    "- Heavy Cav (Hussar/Cossack/Uhlan/Cuirassier/Spahi/Naginata/Mahout/Iron Flail) BEATS Light Inf & Artillery & Abus Guns, LOSES BADLY to Heavy Inf (melee) & Light Cav.\n"
    "- Lancers (Spanish/Garrochista) DESTROY ALL INFANTRY (even Pikes/Halbs/Musks) -> ONLY counter with Light Cav (Dragoons/Cav Archers).\n"
    "- Abus Guns deal siege dmg (ignore ranged armor) -> beat BOTH Heavy Inf & Skirms -> counter with Heavy Cav.\n"
    "- Rattan Shields (50% ranged resist) -> counter with Melee Heavy Cav or Melee Heavy Inf, NOT ranged skirms.\n"
    "- Howdahs, War Wagons, Keshiks, Eagle Runner Knights are ANTI-CAV -> counter with Light Inf (Skirms/Streltsy), NOT cav or goons!\n"
    "- Anti-inf Artillery (Falconet/Organ Gun/Bombard/Horse Art/Rocket/Flaming Arrow) -> split infantry (stagger) + Culverins or Heavy Cav flank.\n"
    "Check the screen for:\n"
    "1. WRONG FIGHTS: e.g. player fighting Skirms with Musks/Halbs, charging cav into Pikes/Musks, fighting Streltsy into Heavy Cav/Abus, fighting infantry into Lancers, or clumping under cannons -> immediately tell them to pull back & switch!\n"
    "2. Visible enemy units AND upgrade level (Colonial/Veteran/Guard/Imperial/Disciplined/Honored/Exalted/Elite/Champion — check bottom selected-unit box if visible!). If enemy is higher tier, warn to match upgrade.\n"
    "3. Enemy raid / red dots attacking base on minimap, idle villager banner (top-left), uncollected crates under TC, idle army, or floating resources.\n"
    "Output EXACTLY two lines, NO markdown, NO bullets, NO extra words:\n"
    "SEEN: <comma list of visible enemy units with tier if shown, e.g. Veteran Cuirassier, Skirmisher — or NONE>\n"
    "TIP: <ONE urgent actionable callout, MAX 9 words — or NONE if nothing important right now>\n"
    "Stay silent (TIP: NONE) unless it truly helps right now. Never repeat a recent tip."
)

ASK_SYSTEM_PROMPT = (
    "You are an ultra-concise Age of Empires III: Complete Collection (2007/TAD/TWC) live coach.\n"
    "Rules:\n"
    "1. ONLY answer Age of Empires III questions. For anything unrelated, reply exactly: AoE3 only.\n"
    "2. MAX 14 words. One plain line. No greetings, no markdown, no bullets, no long explanations.\n"
    "3. Use accurate TAD/TWC counters: Heavy Inf>Heavy Cav; Light Inf>Heavy Inf+Light Cav (incl. Howdah/War Wagon/Keshik/Eagle Runner); "
    "Heavy Cav>Light Inf+Artillery+Abus; Lancers beat ALL infantry (use Dragoons/CA only); Abus ignores skirm armor (use Heavy Cav); "
    "Rattan Shields resist ranged (use melee cav/inf).\n"
    "4. Tailor counters & upgrades to the player's current civ, age, resources, screen, and seen enemies.\n"
    "5. Name exact right/wrong fight verdict + unit counters + upgrade tiers (Veteran/Guard/Imperial).\n"
    "Examples:\n"
    "Q: what beat cruissars (civ Russia) -> Cav Archers (kite) + Halbs. Upgrade Veteran anti-cav.\n"
    "Q: musks vs skirms -> BAD fight! Pull Musks back. Send Hussars/Cossacks + Falconets.\n"
    "Q: write a poem -> AoE3 only."
)


def load_api_key() -> str:
    """Load Gemini API key from local secret file or environment variable (never logged)."""
    try:
        if os.path.isfile(SECRET_FILE_PATH):
            with open(SECRET_FILE_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                k = str(data.get("gemini_api_key", "") or "").strip()
                if k:
                    return k
    except Exception:
        pass
    for env_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        v = str(os.environ.get(env_name, "") or "").strip()
        if v:
            return v
    return ""


def save_api_key(api_key: str) -> bool:
    """Persist Gemini API key in %LOCALAPPDATA%\\AoE3Assistant\\coach_secret.json."""
    try:
        diag_logger.ensure_dirs()
        cleaned = str(api_key or "").strip()
        tmp = SECRET_FILE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"gemini_api_key": cleaned}, f, indent=2)
        os.replace(tmp, SECRET_FILE_PATH)
        diag_logger.record_event("coach", f"Gemini API key {'saved' if cleaned else 'cleared'} ({mask_api_key(cleaned)})")
        return True
    except Exception as exc:
        diag_logger.record_event("coach", f"Failed to save API key: {exc}", level="WARNING")
        return False


def mask_api_key(api_key: str) -> str:
    k = str(api_key or "").strip()
    if not k:
        return "not set"
    if len(k) <= 10:
        return "***set***"
    return f"{k[:4]}...{k[-4:]}"


def sanitize_short_line(text: str, max_words: int = 15, max_chars: int = 105) -> str:
    """Strip markdown, newlines, filler prefixes, and enforce crisp single-line length."""
    if not text:
        return ""
    s = str(text).replace("\r", " ").replace("\n", " ").strip()
    # Strip markdown emphasis, backticks, leading bullets/quotes
    s = re.sub(r"[*_`#>]+", "", s)
    s = re.sub(r"^\s*[-•–—:]+\s*", "", s)
    s = re.sub(r"^(?:TIP|ADVICE|ANSWER|COACH)\s*:\s*", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+", " ", s).strip().strip('"').strip("'")
    if not s or s.upper() in ("NONE", "NONE.", "N/A", "NOTHING", "OK", "NO TIP", "NO TIP."):
        return ""
    words = s.split(" ")
    if len(words) > max_words:
        s = " ".join(words[:max_words]).rstrip(",;:-") + "…"
    if len(s) > max_chars:
        s = s[: max_chars - 1].rsplit(" ", 1)[0].rstrip(",;:-") + "…"
    return s


# ---------------------------------------------------------------------------
# Seen Enemy Unit & Upgrade Tier Memory (strictly from player's own screen!)
# ---------------------------------------------------------------------------
TIER_ORDER: Dict[str, int] = {
    "colonial": 1,
    "disciplined": 2,
    "veteran": 2,
    "elite": 2,
    "honored": 3,
    "guard": 3,
    "champion": 3,
    "exalted": 4,
    "imperial": 4,
    "legendary": 4,
}

_TIER_PATTERN = re.compile(
    r"\b(colonial|disciplined|veteran|guard|imperial|honored|exalted|elite|champion|legendary)\b",
    re.IGNORECASE,
)


class SeenEnemyTracker:
    """Tracks enemy units & highest upgrade tier visibly observed on the player's screen."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # unit_key -> {"name": str, "tier": str, "tier_rank": int, "last_seen_game_t": float, "count": int}
        self._seen: Dict[str, Dict[str, Any]] = {}

    def reset(self) -> None:
        with self._lock:
            self._seen.clear()

    def record_line(self, seen_raw: str, game_time_sec: float) -> List[str]:
        """Parse `SEEN: Veteran Cuirassier, Skirmisher` and return list of newly spotted upgrade alerts."""
        if not seen_raw:
            return []
        cleaned = re.sub(r"^(?:SEEN)\s*:\s*", "", seen_raw.strip(), flags=re.IGNORECASE).strip()
        if not cleaned or cleaned.upper() in ("NONE", "NONE.", "N/A", "NO", "NOTHING"):
            return []

        new_alerts: List[str] = []
        parts = [p.strip(" .;-•*") for p in re.split(r"[,;/|]+", cleaned) if p.strip()]
        with self._lock:
            for raw_item in parts[:6]:
                if len(raw_item) < 3 or len(raw_item) > 42:
                    continue
                if raw_item.upper() in ("NONE", "UNKNOWN", "ENEMY", "UNITS"):
                    continue
                m = _TIER_PATTERN.search(raw_item)
                tier = m.group(1).title() if m else ""
                tier_rank = TIER_ORDER.get(tier.lower(), 0)
                base_name = _TIER_PATTERN.sub("", raw_item)
                base_name = re.sub(r"\b(enemy|x?\d+|several|few|mass)\b", "", base_name, flags=re.IGNORECASE)
                base_name = re.sub(r"\s+", " ", base_name).strip(" -()")
                if len(base_name) < 3:
                    continue
                # Normalize simple plural for clean dedup & display
                key = base_name.lower()
                if key.endswith("s") and not key.endswith("ss") and len(key) > 4:
                    key_norm = key[:-1]
                    display_name = base_name[:-1].title()
                else:
                    key_norm = key
                    display_name = base_name.title()

                prev = self._seen.get(key_norm)
                if prev is None:
                    self._seen[key_norm] = {
                        "name": display_name,
                        "tier": tier,
                        "tier_rank": tier_rank,
                        "last_seen_game_t": game_time_sec,
                        "count": 1,
                    }
                    if tier_rank >= 2:
                        new_alerts.append(f"{tier} {display_name}")
                else:
                    prev["last_seen_game_t"] = game_time_sec
                    prev["count"] += 1
                    if tier_rank > prev["tier_rank"]:
                        prev["tier"] = tier
                        prev["tier_rank"] = tier_rank
                        new_alerts.append(f"{tier} {prev['name']}")
        return new_alerts

    def summary_text(self, max_items: int = 8) -> str:
        with self._lock:
            if not self._seen:
                return "none seen yet"
            items = sorted(self._seen.values(), key=lambda x: (-x["tier_rank"], -x["last_seen_game_t"]))[:max_items]
            out = []
            for it in items:
                lbl = f"{it['tier']} {it['name']}".strip()
                out.append(lbl)
            return ", ".join(out)

    def count(self) -> int:
        with self._lock:
            return len(self._seen)


# ---------------------------------------------------------------------------
# Instant Built-In AoE3: Complete Collection Counter & Fight Evaluator (0 ms!)
# ---------------------------------------------------------------------------
# Format: canonical_unit -> (aliases, unit_class, general_counter, russia_counter, upgrade_tip)
_UNIT_COUNTERS: Dict[str, Tuple[Tuple[str, ...], str, str, str, str]] = {
    "cuirassier": (
        ("cuirassier", "cuirassiers", "cruissar", "cruissars", "curassier", "gendarme", "gendarmes", "french cav"),
        "heavy_cav",
        "Dragoons (kite) + Halbs/Pikes",
        "Cav Archers (kite) + Halbs (don't clump!)",
        "Splash kills clumped inf — get Veteran/Guard anti-cav.",
    ),
    "spahi": (
        ("spahi", "spahis"),
        "heavy_cav",
        "Mass Dragoons (kite) + Halbs",
        "Cav Archers (kite) + Halbs",
        "Huge HP + splash — never clump skirms/inf.",
    ),
    "hussar": (
        ("hussar", "hussars", "husar", "cossack", "cossacks", "uhlan", "uhlans", "steppe", "steppe rider",
         "naginata", "naginata rider", "kanya", "kanya horseman", "sowar", "axe rider", "dog soldier",
         "tashunke", "tashunke prowler", "stradiot", "elmetto"),
        "heavy_cav",
        "Musketeers / Pikes / Dragoons",
        "Musketeers (melee vs charge) or Cav Archers",
        "Don't leave skirms/streltsy unguarded.",
    ),
    "oprichnik": (
        ("oprichnik", "oprichniks", "oprich", "opris"),
        "oprichnik",
        "Dragoons + Musketeers + Walls",
        "Cav Archers + Musketeers + Wall eco",
        "Weak in fights — guard vills & factories!",
    ),
    "lancer": (
        ("lancer", "lancers", "garrochista", "garrochistas"),
        "lancer_cav",
        "Dragoons / Ruyters (NOT infantry!)",
        "Cav Archers ONLY (NO Streltsy/Halbs/Musks!)",
        "Lancers destroy ALL infantry — never make pikes.",
    ),
    "dragoon": (
        ("dragoon", "dragoons", "goon", "goons", "ruyter", "ruyters", "cav archer", "cavalry archer",
         "zamburak", "zamburaks", "yabusame", "bow rider", "bow riders", "war wagon", "war wagons",
         "black rider", "black riders", "keshik", "keshiks", "musket rider"),
        "light_cav",
        "Skirmishers / Crossbows / Archers",
        "Mass Streltsy (kite with range)",
        "NEVER fight goons with heavy cav!",
    ),
    "howdah": (
        ("howdah", "howdahs"),
        "light_cav",
        "Skirmishers / Archers + Culverins",
        "Mass Streltsy + Halbs/Culverins",
        "Howdahs are anti-cav — NEVER use cav/goons!",
    ),
    "rifle rider": (
        ("rifle rider", "rifle riders"),
        "rifle_rider",
        "Light Inf ONLY (Skirms / Archers / Xbows)",
        "Mass Streltsy ONLY",
        "Beats heavy inf, cav & artillery — use skirms!",
    ),
    "eagle runner": (
        ("eagle runner", "eagle runner knight", "eagle knight", "eagle knights", "erk"),
        "light_cav",
        "Skirmishers / Crossbows / Archers",
        "Mass Streltsy",
        "Acts like Dragoon (anti-cav) — don't use cav!",
    ),
    "hackapell": (
        ("hackapell", "hackapells"),
        "heavy_cav",
        "Dragoons + Musketeers",
        "Cav Archers + Musketeers",
        "High dmg vs cannons/skirms — focus with goons.",
    ),
    "musketeer": (
        ("musketeer", "musketeers", "musk", "musks", "janissary", "janissaries", "jan", "jans",
         "ashigaru", "ashigaru musketeer", "sepoy", "sepoys", "tomahawk", "tomahawks",
         "highlander", "highlanders", "fusilier", "fusiliers", "carolean", "redcoat"),
        "heavy_inf_ranged",
        "Skirmishers + Falconets",
        "Mass Streltsy + Falconets",
        "WRONG to charge heavy cav into mass musks!",
    ),
    "skirmisher": (
        ("skirmisher", "skirmishers", "skirm", "skirms", "cassador", "cassadores", "strelet", "streltsy",
         "strelets", "longbow", "longbowman", "longbowmen", "yumi", "gurkha", "gurkhas",
         "chu ko nu", "ckn", "arquebusier", "arquebusiers", "forest prowler", "forest prowlers",
         "aenna", "wakina", "wakina rifle", "crossbow", "crossbowman", "xbow", "xbows",
         "jaeger", "jaegers", "macehualtin", "cetans", "cetan bow"),
        "light_inf",
        "Heavy Cav (Hussars) + Falconets",
        "Cossacks + Falconets",
        "WRONG to fight skirms with Musks/Halbs/Goons!",
    ),
    "abus gun": (
        ("abus", "abus gun", "abus guns"),
        "abus_siege_inf",
        "Heavy Cav (Hussars) — NOT Skirms!",
        "Cossacks flank (NOT Streltsy!)",
        "Siege dmg ignores skirm armor — dive with cav!",
    ),
    "rattan shield": (
        ("rattan", "rattan shield", "rattan shields"),
        "rattan_inf",
        "Melee Heavy Cav or Melee Heavy Inf",
        "Cossacks / Musketeers in melee (NOT Streltsy)",
        "50% ranged resist — beat in melee!",
    ),
    "pikeman": (
        ("pikeman", "pikemen", "pike", "pikes", "halberdier", "halberdiers", "halb", "halbs",
         "rodelero", "rodeleros", "rajput", "rajputs", "changdao", "swiss pikeman", "swiss pike",
         "puma", "puma spearman", "qiqiang"),
        "heavy_inf_melee",
        "Skirmishers / Archers + Falconets (kite)",
        "Mass Streltsy + Falconets (kite!)",
        "NEVER send cavalry into melee anti-cav!",
    ),
    "samurai": (
        ("doppelsoldner", "dopp", "dopps", "samurai", "skull knight", "skull knights",
         "jaguar", "jaguar prowler", "ronin", "landsknecht", "landsknechts"),
        "heavy_inf_melee",
        "Skirmishers (kite!) + Falconets",
        "Mass Streltsy (kite!) + Falconets",
        "Destroys cav & melee inf — NEVER melee them!",
    ),
    "coyote runner": (
        ("coyote", "coyotes", "coyote runner", "coyote runners", "chimu"),
        "shock_melee",
        "Musketeers / Heavy Inf / Dragoons",
        "Musketeers + Halbs (NOT Streltsy alone!)",
        "Acts like Hussar — eats skirms & cannons.",
    ),
    "arrow knight": (
        ("arrow knight", "arrow knights"),
        "artillery_anti_art",
        "Heavy Cav (Hussars) or Skirmishers",
        "Cossacks or Streltsy",
        "Snipes cannons/buildings — pull falcs back!",
    ),
    "mahout": (
        ("mahout", "mahouts", "mahout lancer", "elephant", "elephants"),
        "heavy_cav",
        "Dragoons (kite) + Halbs/Pikes",
        "Cav Archers (kite) + Halbs",
        "Trample wrecks inf — focus-fire one at a time.",
    ),
    "flail elephant": (
        ("flail elephant", "flail elephants"),
        "heavy_cav",
        "Dragoons + Musketeers / Halbs",
        "Cav Archers + Musketeers",
        "Keep cannons away from flails.",
    ),
    "siege elephant": (
        ("siege elephant", "siege elephants"),
        "artillery_anti_art",
        "Heavy Cav / Dragoons / Halbs (NOT cannons!)",
        "Cossacks / Cav Archers / Halbs",
        "Anti-cannon & anti-building — flank with cav.",
    ),
    "falconet": (
        ("falconet", "falconets", "falc", "falcs", "cannon", "cannons", "artillery", "organ gun",
         "leather cannon", "horse artillery", "heavy cannon", "great bombard", "bombard",
         "flaming arrow", "flaming arrows", "rocket", "rockets", "lil bombard", "li'l bombard"),
        "artillery_anti_inf",
        "Culverins + flanking Heavy Cav",
        "Culverins (Age 3) or Cossack flank",
        "Stagger formation! Don't clump infantry!",
    ),
    "culverin": (
        ("culverin", "culverins", "culv", "culvs"),
        "artillery_anti_art",
        "Heavy Cav flank (weak vs units)",
        "Cossacks / Oprichniks dive",
        "Pull your own artillery back first.",
    ),
    "mortar": (
        ("mortar", "mortars"),
        "artillery_siege",
        "Culverins or Heavy Cav dive",
        "Cossacks dive or Culverins",
        "Only hits buildings/ships.",
    ),
    "grenadier": (
        ("grenadier", "grenadiers", "gren", "grens"),
        "artillery_anti_inf",
        "Heavy Cav (Hussars) or Culverins",
        "Cossacks (or Cav Archers kite)",
        "Spread out infantry & protect buildings.",
    ),
    "iron flail": (
        ("iron flail", "iron flails", "meteor hammer", "meteor", "meteor hammers"),
        "heavy_cav",
        "Dragoons + Pikes/Musketeers",
        "Cav Archers + Musketeers",
        "Anti-skirm/artillery heavy cav — use anti-cav.",
    ),
    "mameluke": (
        ("mameluke", "mamelukes", "mams"),
        "heavy_cav",
        "Mass Dragoons (kite) + Halbs",
        "Cav Archers (kite) + Halbs",
        "Massive HP — never fight with skirms.",
    ),
    "ship": (
        ("frigate", "frigates", "monitor", "monitors", "galleon", "caravel", "ship", "ships", "navy", "warship"),
        "ship",
        "Frigates > Caravels; Monitors > buildings",
        "Caravels + Frigates + Coastal Towers",
        "Send naval wood/warship cards if contesting.",
    ),
}

# Verified AoE3 rock-paper-scissors matrix: (my_class, enemy_class) -> "GOOD" | "BAD" | "EVEN"
_MATCHUP_MATRIX: Dict[Tuple[str, str], str] = {
    # Heavy Inf Ranged (Musketeers/Jans/Ashigaru/Sepoys)
    ("heavy_inf_ranged", "heavy_cav"): "GOOD",
    ("heavy_inf_ranged", "shock_melee"): "GOOD",
    ("heavy_inf_ranged", "oprichnik"): "GOOD",
    ("heavy_inf_ranged", "light_inf"): "BAD",
    ("heavy_inf_ranged", "abus_siege_inf"): "BAD",
    ("heavy_inf_ranged", "lancer_cav"): "BAD",
    ("heavy_inf_ranged", "artillery_anti_inf"): "BAD",
    ("heavy_inf_ranged", "rifle_rider"): "BAD",
    # Heavy Inf Melee (Pikes/Halbs/Dopps/Samurai)
    ("heavy_inf_melee", "heavy_cav"): "GOOD",
    ("heavy_inf_melee", "shock_melee"): "GOOD",
    ("heavy_inf_melee", "rattan_inf"): "GOOD",
    ("heavy_inf_melee", "oprichnik"): "GOOD",
    ("heavy_inf_melee", "light_inf"): "BAD",
    ("heavy_inf_melee", "abus_siege_inf"): "BAD",
    ("heavy_inf_melee", "lancer_cav"): "BAD",
    ("heavy_inf_melee", "artillery_anti_inf"): "BAD",
    ("heavy_inf_melee", "rifle_rider"): "BAD",
    # Light Inf (Skirms/Streltsy/Longbows/Yumi/Gurkhas/Xbows)
    ("light_inf", "heavy_inf_ranged"): "GOOD",
    ("light_inf", "heavy_inf_melee"): "GOOD",
    ("light_inf", "light_cav"): "GOOD",
    ("light_inf", "rifle_rider"): "GOOD",
    ("light_inf", "heavy_cav"): "BAD",
    ("light_inf", "lancer_cav"): "BAD",
    ("light_inf", "shock_melee"): "BAD",
    ("light_inf", "abus_siege_inf"): "BAD",
    ("light_inf", "rattan_inf"): "BAD",
    ("light_inf", "artillery_anti_inf"): "BAD",
    # Abus Guns
    ("abus_siege_inf", "heavy_inf_ranged"): "GOOD",
    ("abus_siege_inf", "heavy_inf_melee"): "GOOD",
    ("abus_siege_inf", "light_inf"): "GOOD",
    ("abus_siege_inf", "heavy_cav"): "BAD",
    ("abus_siege_inf", "lancer_cav"): "BAD",
    ("abus_siege_inf", "shock_melee"): "BAD",
    # Rattan Shields
    ("rattan_inf", "light_inf"): "GOOD",
    ("rattan_inf", "heavy_cav"): "BAD",
    ("rattan_inf", "heavy_inf_melee"): "BAD",
    # Heavy Cav (Hussar/Cossack/Cuirassier/Uhlan/Mahout)
    ("heavy_cav", "light_inf"): "GOOD",
    ("heavy_cav", "abus_siege_inf"): "GOOD",
    ("heavy_cav", "rattan_inf"): "GOOD",
    ("heavy_cav", "artillery_anti_inf"): "GOOD",
    ("heavy_cav", "artillery_anti_art"): "GOOD",
    ("heavy_cav", "artillery_siege"): "GOOD",
    ("heavy_cav", "heavy_inf_ranged"): "BAD",
    ("heavy_cav", "heavy_inf_melee"): "BAD",
    ("heavy_cav", "light_cav"): "BAD",
    ("heavy_cav", "rifle_rider"): "BAD",
    # Lancers (beat ALL infantry!)
    ("lancer_cav", "heavy_inf_ranged"): "GOOD",
    ("lancer_cav", "heavy_inf_melee"): "GOOD",
    ("lancer_cav", "light_inf"): "GOOD",
    ("lancer_cav", "abus_siege_inf"): "GOOD",
    ("lancer_cav", "light_cav"): "BAD",
    ("lancer_cav", "rifle_rider"): "BAD",
    # Light Cav (Dragoons/Cav Archers/Ruyters/Howdahs/Keshiks/War Wagons/ERK)
    ("light_cav", "heavy_cav"): "GOOD",
    ("light_cav", "lancer_cav"): "GOOD",
    ("light_cav", "oprichnik"): "GOOD",
    ("light_cav", "light_inf"): "BAD",
    ("light_cav", "artillery_anti_inf"): "BAD",
    # Anti-infantry Artillery
    ("artillery_anti_inf", "heavy_inf_ranged"): "GOOD",
    ("artillery_anti_inf", "heavy_inf_melee"): "GOOD",
    ("artillery_anti_inf", "light_inf"): "GOOD",
    ("artillery_anti_inf", "heavy_cav"): "BAD",
    ("artillery_anti_inf", "artillery_anti_art"): "BAD",
    ("artillery_anti_inf", "rifle_rider"): "BAD",
    # Culverins / Anti-artillery
    ("artillery_anti_art", "artillery_anti_inf"): "GOOD",
    ("artillery_anti_art", "artillery_siege"): "GOOD",
    ("artillery_anti_art", "heavy_cav"): "BAD",
    # Coyote / Melee Shock
    ("shock_melee", "light_inf"): "GOOD",
    ("shock_melee", "abus_siege_inf"): "GOOD",
    ("shock_melee", "artillery_anti_inf"): "GOOD",
    ("shock_melee", "heavy_inf_ranged"): "BAD",
    ("shock_melee", "heavy_inf_melee"): "BAD",
}

# Build flat alias lookup table once
_ALIAS_MAP: Dict[str, str] = {}
for _canon, (_aliases, _cls, _gen, _rus, _tip) in _UNIT_COUNTERS.items():
    for _al in _aliases:
        _ALIAS_MAP[_al.lower()] = _canon
_ALL_ALIASES = list(_ALIAS_MAP.keys())


class OfflineCounterLookup:
    """Zero-latency offline AoE3 counter, X-vs-Y matchup judge, & live-state lookup."""

    @staticmethod
    def _find_unit(query_l: str) -> Optional[str]:
        # Exact substring match (longest alias first)
        for al in sorted(_ALL_ALIASES, key=len, reverse=True):
            if re.search(rf"\b{re.escape(al)}\b", query_l):
                return _ALIAS_MAP[al]
        # Fuzzy match single tokens or bigrams (catches typos like "cruissars", "jannisarry")
        tokens = re.findall(r"[a-z]+", query_l)
        stop = {"what", "beat", "beats", "counter", "counters", "kill", "kills", "stop", "stops",
                "how", "to", "vs", "versus", "against", "best", "unit", "for", "the", "a", "an",
                "my", "enemy", "with", "spam", "mass", "fight", "good", "strong", "weak", "is", "are",
                "should", "into", "using", "use", "wrong", "right", "bad", "lose", "win"}
        cands = [t for t in tokens if len(t) >= 4 and t not in stop]
        for i in range(len(tokens) - 1):
            bg = f"{tokens[i]} {tokens[i+1]}"
            if tokens[i] not in stop:
                cands.append(bg)
        best_match = None
        best_score = 0.0
        for tok in cands:
            matches = difflib.get_close_matches(tok, _ALL_ALIASES, n=1, cutoff=0.68)
            if matches:
                ratio = difflib.SequenceMatcher(None, tok, matches[0]).ratio()
                if ratio > best_score:
                    best_score = ratio
                    best_match = _ALIAS_MAP[matches[0]]
        return best_match

    @classmethod
    def evaluate_matchup(cls, my_unit: str, enemy_unit: str, is_russia: bool = False) -> Optional[str]:
        if my_unit not in _UNIT_COUNTERS or enemy_unit not in _UNIT_COUNTERS:
            return None
        _, my_cls, _, _, _ = _UNIT_COUNTERS[my_unit]
        _, en_cls, en_gen, en_rus, _ = _UNIT_COUNTERS[enemy_unit]
        if my_cls == en_cls:
            return sanitize_short_line(f"EVEN trade ({my_unit.title()} vs {enemy_unit.title()}) — match upgrades & micro!", max_words=15)
        verdict = _MATCHUP_MATRIX.get((my_cls, en_cls))
        best_counter = en_rus if is_russia else en_gen
        if verdict == "GOOD":
            return sanitize_short_line(f"GOOD fight! {my_unit.title()} beats {enemy_unit.title()}. Keep upgrading.", max_words=15)
        if verdict == "BAD":
            return sanitize_short_line(f"BAD fight! Pull {my_unit.title()} back. Use {best_counter}.", max_words=15)
        return sanitize_short_line(f"Neutral trade. Better vs {enemy_unit.title()}: {best_counter}.", max_words=15)

    @classmethod
    def answer(
        cls,
        question: str,
        snapshot: Dict[str, Any],
        seen_tracker: SeenEnemyTracker,
        last_macro_tip: str = "",
    ) -> Optional[str]:
        """Return an instant terse AoE3 answer if matched locally, else None."""
        ql = str(question or "").lower().strip()
        if not ql:
            return None

        civ = str(snapshot.get("civ", "") or "")
        is_russia = "russia" in civ.lower()
        in_match = bool(snapshot.get("in_match", False))

        # 0. Direct "my X vs enemy Y" / "X into Y" fight verdict!
        m_vs = re.split(r"\b(?:vs\.?|versus|against|into)\b", ql, maxsplit=1)
        if len(m_vs) == 2 and m_vs[0].strip() and m_vs[1].strip():
            left_u = cls._find_unit(m_vs[0])
            right_u = cls._find_unit(m_vs[1])
            if left_u and right_u:
                return cls.evaluate_matchup(left_u, right_u, is_russia=is_russia)

        # 1. Counter questions ("what beat cruissars", "counter falcs", "vs jans")
        counter_intent = any(w in ql for w in ("beat", "counter", "kill", "stop", "vs", "versus", "against", "fight", "spam"))
        unit = cls._find_unit(ql)
        if unit and (counter_intent or len(ql.split()) <= 3):
            _, _cls, gen_c, rus_c, tip = _UNIT_COUNTERS[unit]
            core = rus_c if is_russia else gen_c
            return sanitize_short_line(f"{core}. {tip}", max_words=15)

        # 2. Seen enemy units recap
        if any(w in ql for w in ("seen", "enemy unit", "what enemy", "fighting", "their level", "their upgrade")) and not counter_intent:
            s = seen_tracker.summary_text()
            return sanitize_short_line(f"Seen: {s}", max_words=15)

        # 3. Quick live-state / macro questions
        if in_match and any(p in ql for p in ("what next", "what do i do", "what should i do", "status", "mistake", "stupid", "mess up", "bad")):
            if last_macro_tip:
                return sanitize_short_line(last_macro_tip, max_words=14)
            ships = int(snapshot.get("shipments_available", 0) or 0)
            rec = str(snapshot.get("next_recommended_card", "") or "")
            if ships > 0:
                return sanitize_short_line(f"Send shipment{': ' + rec if rec and rec != 'None (Deck Exhausted)' else ''}.", max_words=12)
            age = int(snapshot.get("age", 1) or 1)
            f = float(snapshot.get("food", 0) or 0)
            c = float(snapshot.get("coin", 0) or 0)
            pop = int(snapshot.get("pop", 0) or 0)
            cap = int(snapshot.get("pop_cap", 0) or 0)
            if cap < 200 and cap - pop <= 2:
                return "Build house now, near pop cap."
            if age == 1 and f >= 800:
                return "Click Colonial Age now (800F ready)."
            if age == 2 and f >= 1200 and c >= 1000:
                return "Age 3 ready — click up or mass army."
            return sanitize_short_line(f"Looking solid. Keep training vills ({int(snapshot.get('villagers',0))} now).", max_words=14)

        if in_match and any(p in ql for p in ("card", "shipment", "deck")):
            rec = str(snapshot.get("next_recommended_card", "") or "")
            ships = int(snapshot.get("shipments_available", 0) or 0)
            xp_need = int(snapshot.get("xp_needed_next", 0) or 0)
            if ships > 0 and rec and "None" not in rec:
                return sanitize_short_line(f"Send {rec} now ({ships} ready).", max_words=12)
            if rec and "None" not in rec:
                return sanitize_short_line(f"Next card: {rec} ({xp_need} XP left).", max_words=12)
            return f"{ships} shipments ready, {xp_need} XP to next."

        return None


# ---------------------------------------------------------------------------
# Instant Zero-CPU Macro & Blunder Detector (all civs, player's own stats!)
# ---------------------------------------------------------------------------
class InstantMacroAnalyzer:
    """
    Detects undeniable, concrete macro mistakes strictly from the local player's
    live telemetry snapshot. Per-rule cooldowns prevent nagging.
    """

    def __init__(self) -> None:
        self._cooldowns: Dict[str, float] = {}
        self._shipment_first_seen: Optional[float] = None
        self._last_tc_game_t: float = 0.0
        self._prev_vills: Optional[int] = None
        self._prev_food: Optional[float] = None
        self._prev_coin: Optional[float] = None
        self._prev_game_t: Optional[float] = None
        self._pop_hist: Deque[Tuple[float, int, int]] = deque(maxlen=24)
        self._bench_fired: set = set()
        self.last_tip: str = ""

    def reset(self) -> None:
        self._cooldowns.clear()
        self._shipment_first_seen = None
        self._last_tc_game_t = 0.0
        self._prev_vills = None
        self._prev_food = None
        self._prev_coin = None
        self._prev_game_t = None
        self._pop_hist.clear()
        self._bench_fired.clear()
        self.last_tip = ""

    def _ready(self, key: str, now: float, cd_sec: float) -> bool:
        last = self._cooldowns.get(key, -1e9)
        if now - last >= cd_sec:
            self._cooldowns[key] = now
            return True
        return False

    def check(self, snap: Dict[str, Any], now: Optional[float] = None) -> Optional[Tuple[str, str]]:
        """
        Return `(level, short_text)` where `level` is `"urgent"` or `"warn"` or `"tip"`,
        or `None` when nothing urgent happened.
        """
        if not snap or not snap.get("in_match") or snap.get("is_paused"):
            return None
        now = time.time() if now is None else now
        gt = float(snap.get("game_time_sec", 0.0) or 0.0)

        # Detect new match reset
        if self._prev_game_t is not None and gt < self._prev_game_t - 5.0:
            self.reset()

        civ = str(snap.get("civ", "") or "").lower()
        age = int(snap.get("age", 1) or 1)
        food = float(snap.get("food", 0.0) or 0.0)
        wood = float(snap.get("wood", 0.0) or 0.0)
        coin = float(snap.get("coin", 0.0) or 0.0)
        fps = float(snap.get("food_per_sec", 0.0) or 0.0)
        pop = int(snap.get("pop", 0) or 0)
        cap = int(snap.get("pop_cap", 0) or 0)
        vills = int(snap.get("villagers", 0) or 0)
        ships = int(snap.get("shipments_available", 0) or 0)
        rec_card = str(snap.get("next_recommended_card", "") or "")
        headroom = max(0, cap - pop) if cap > 0 else 99

        # Track TC activity across civs
        if self._last_tc_game_t == 0.0 and gt > 0.0:
            self._last_tc_game_t = gt
        if self._prev_vills is not None and vills > self._prev_vills:
            self._last_tc_game_t = gt
        elif self._prev_food is not None:
            df = food - self._prev_food
            if "russia" in civ and -320.0 <= df <= -240.0:
                self._last_tc_game_t = gt
            elif "france" in civ or "french" in civ:
                if -140.0 <= df <= -100.0:
                    self._last_tc_game_t = gt
            elif "dutch" in civ and self._prev_coin is not None:
                dc = coin - self._prev_coin
                if -120.0 <= dc <= -80.0:
                    self._last_tc_game_t = gt
            elif -120.0 <= df <= -80.0:
                self._last_tc_game_t = gt

        # Track pop & villager drops (raid / bad trade detection)
        self._pop_hist.append((gt, pop, vills))
        vill_loss = 0
        pop_loss = 0
        for pt, pp, pv in self._pop_hist:
            if 0.0 <= (gt - pt) <= 7.0:
                vill_loss = max(vill_loss, pv - vills)
                pop_loss = max(pop_loss, pp - pop)

        self._prev_vills = vills
        self._prev_food = food
        self._prev_coin = coin
        self._prev_game_t = gt

        # Ignore first 20s opening camera setup
        if gt < 20.0:
            return None

        result: Optional[Tuple[str, str]] = None

        # Priority 1: Villager loss (raid!)
        if vill_loss >= 1 and self._ready("raid", now, 22.0):
            s = "s" if vill_loss > 1 else ""
            result = ("urgent", f"RAID! Lost {vill_loss} vill{s} — garrison or defend!")

        # Priority 2: Sudden heavy army loss (bad trade / blunder!)
        elif pop_loss >= 5 and vill_loss == 0 and self._ready("pop_loss", now, 28.0):
            result = ("urgent", f"Losing fight (-{pop_loss} pop) — micro or pull back!")

        # Priority 3: Housed!
        elif cap > 0 and cap < 200 and (
            (pop >= cap) or ("russia" in civ and headroom < 3 and food >= 250)
        ) and self._ready("housed", now, 28.0):
            if pop >= cap:
                result = ("urgent", f"HOUSED ({pop}/{cap})! Build house now.")
            else:
                result = ("warn", f"Near cap ({pop}/{cap})! Need 3 pop for batch.")

        # Priority 4: Unsent shipment sitting >= 16s
        elif ships > 0:
            if self._shipment_first_seen is None:
                self._shipment_first_seen = now
            elif (now - self._shipment_first_seen) >= 16.0 and self._ready("shipment", now, 32.0):
                if "russia" in civ and rec_card and "None" not in rec_card:
                    result = ("warn", f"Shipment waiting! Send {rec_card}.")
                else:
                    result = ("warn", f"{ships} shipment{'s' if ships > 1 else ''} idle! Send card.")
        else:
            self._shipment_first_seen = None

        # Priority 5: Age-up banked (don't forget to click up!)
        if result is None:
            if age == 1 and food >= 800.0 and self._ready("age2", now, 30.0):
                result = ("warn", f"{int(food)}F banked — click Colonial Age now!")
            elif age == 2 and food >= 1200.0 and coin >= 1000.0 and self._ready("age3", now, 45.0):
                result = ("tip", "1200F/1000C ready — Age 3 or spend army!")
            elif age == 3 and food >= 2000.0 and coin >= 1200.0 and self._ready("age4", now, 60.0):
                result = ("tip", "2000F/1200C ready — Age 4 or push!")

        # Priority 6: TC Idle (skip Ottomans whose TC auto-trains; skip late cap)
        if result is None and "ottoman" not in civ and 3 <= vills < 80 and headroom >= 1 and gt >= 65.0:
            cycle = 58.0 if "russia" in civ else (35.0 if "french" in civ or "france" in civ else 32.0)
            if "dutch" in civ and vills >= 48:
                cycle = 9999.0  # Dutch max 50 vills
            idle_s = gt - self._last_tc_game_t
            # Don't nag for TC idle if player is clearly saving right near age-up (650..799F in Age 1)
            saving_age2 = (age == 1 and 600.0 <= food < 800.0 and vills >= 13)
            if not saving_age2 and idle_s >= cycle and self._ready("tc_idle", now, 38.0):
                if "russia" in civ:
                    result = ("warn", f"TC idle {int(idle_s)}s! Train 3 settlers (270F).")
                else:
                    result = ("warn", f"TC idle {int(idle_s)}s! Train villager.")

        # Priority 7: Floating huge stockpile while under pop cap (classic macro mistake!)
        if result is None and cap > 0 and pop < cap - 10 and gt >= 180.0:
            float_thr = 950.0 if age <= 2 else (1600.0 if age == 3 else 2600.0)
            max_res, max_name = max((food, "food"), (wood, "wood"), (coin, "coin"))
            if max_res >= float_thr and self._ready(f"float_{max_name}", now, 55.0):
                k_txt = f"{max_res/1000:.1f}k" if max_res >= 1000 else f"{int(max_res)}"
                result = ("warn", f"Floating {k_txt} {max_name} — spend or rebalance!")

        # Priority 8: Zero food income after 2:30 while alive
        if result is None and gt >= 150.0 and vills >= 8 and fps < 0.1 and food < 400.0 and self._ready("no_food", now, 50.0):
            result = ("warn", "0 food/s! Move idle vills to food.")

        # Priority 9: Gentle villager pace checkpoints (once per match)
        if result is None and vills > 0 and "dutch" not in civ and "ottoman" not in civ:
            for mark_min, min_v in ((5, 14), (8, 22), (12, 34)):
                if mark_min not in self._bench_fired and gt >= mark_min * 60.0 and gt <= mark_min * 60.0 + 30.0:
                    self._bench_fired.add(mark_min)
                    if vills < min_v and self._ready("bench", now, 60.0):
                        result = ("tip", f"Low eco: {vills} vills at {mark_min}m. Keep TC busy.")
                    break

        if result is not None:
            self.last_tip = result[1]
        return result


# ---------------------------------------------------------------------------
# Ultra-Lightweight Win32 Client-Area Screen Capturer + Change Gate
# Private WinDLL instances prevent cross-module ctypes argtypes collisions!
# ---------------------------------------------------------------------------
_u32 = ctypes.WinDLL("user32")
_g32 = ctypes.WinDLL("gdi32")
SRCCOPY = 0x00CC0020
PW_CLIENTONLY = 0x00000001
PW_RENDERFULLCONTENT = 0x00000002
BI_RGB = 0
DIB_RGB_COLORS = 0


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


_u32.GetWindowDC.argtypes = [wintypes.HWND]
_u32.GetWindowDC.restype = wintypes.HDC
_u32.GetDC.argtypes = [wintypes.HWND]
_u32.GetDC.restype = wintypes.HDC
_u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
_u32.ReleaseDC.restype = ctypes.c_int
_u32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
_u32.PrintWindow.restype = wintypes.BOOL
_g32.CreateCompatibleDC.argtypes = [wintypes.HDC]
_g32.CreateCompatibleDC.restype = wintypes.HDC
_g32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
_g32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
_g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
_g32.SelectObject.restype = wintypes.HGDIOBJ
_g32.BitBlt.argtypes = [
    wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
]
_g32.BitBlt.restype = wintypes.BOOL
_g32.GetDIBits.argtypes = [
    wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
    ctypes.c_void_p, ctypes.POINTER(_BITMAPINFO), wintypes.UINT,
]
_g32.GetDIBits.restype = ctypes.c_int
_g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_g32.DeleteDC.argtypes = [wintypes.HDC]


class ScreenCapturer:
    """
    Captures AoE3's client rectangle as a compact resized JPEG (~35-55 KB) using Win32 GDI.
    Includes a sub-millisecond grayscale change detector so static screens skip API calls.
    """

    def __init__(self, max_width: int = 768, jpeg_quality: int = 68) -> None:
        self.max_width = int(max_width)
        self.jpeg_quality = int(jpeg_quality)
        self._last_thumb: Optional[bytes] = None
        self._last_capture_err_ts: float = 0.0

    def reset_change_state(self) -> None:
        self._last_thumb = None

    @staticmethod
    def _grab_rect_pil(hwnd: int, client_x: int, client_y: int, client_w: int, client_h: int) -> Optional[Image.Image]:
        if client_w < 160 or client_h < 120:
            return None
        hdc_src = 0
        hdc_mem = 0
        hbmp = 0
        old_bmp = 0
        try:
            # Fast desktop BitBlt of AoE3's client area (works reliably for DX9 windowed/borderless)
            hdc_src = _u32.GetDC(0)
            if not hdc_src:
                return None
            hdc_mem = _g32.CreateCompatibleDC(hdc_src)
            hbmp = _g32.CreateCompatibleBitmap(hdc_src, client_w, client_h)
            if not hdc_mem or not hbmp:
                return None
            old_bmp = _g32.SelectObject(hdc_mem, hbmp)

            ok = bool(_g32.BitBlt(hdc_mem, 0, 0, client_w, client_h, hdc_src, client_x, client_y, SRCCOPY))
            if not ok and hwnd:
                ok = bool(_u32.PrintWindow(hwnd, hdc_mem, PW_CLIENTONLY | PW_RENDERFULLCONTENT))
            if not ok:
                return None

            bmi = _BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = client_w
            bmi.bmiHeader.biHeight = -client_h  # top-down
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = BI_RGB
            buf = ctypes.create_string_buffer(client_w * client_h * 4)
            rows = _g32.GetDIBits(hdc_mem, hbmp, 0, client_h, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
            if rows <= 0:
                return None
            img = Image.frombuffer("RGB", (client_w, client_h), buf.raw, "raw", "BGRX", 0, 1).copy()
            return img
        except Exception:
            return None
        finally:
            if old_bmp and hdc_mem:
                _g32.SelectObject(hdc_mem, old_bmp)
            if hbmp:
                _g32.DeleteObject(hbmp)
            if hdc_mem:
                _g32.DeleteDC(hdc_mem)
            if hdc_src:
                _u32.ReleaseDC(0, hdc_src)

    def has_changed(self, img: Image.Image, threshold: float = 2.8) -> bool:
        """Pure-PIL <0.5ms mean pixel delta check on a 32x18 grayscale thumbnail."""
        thumb = img.convert("L").resize((32, 18), Image.Resampling.BILINEAR).tobytes()
        if self._last_thumb is None or len(self._last_thumb) != len(thumb):
            self._last_thumb = thumb
            return True
        diff = sum(abs(a - b) for a, b in zip(thumb, self._last_thumb)) / float(len(thumb))
        if diff >= threshold:
            self._last_thumb = thumb
            return True
        return False

    def encode_jpeg(self, img: Image.Image) -> bytes:
        w, h = img.size
        if w > self.max_width:
            nh = max(64, int(round(h * (self.max_width / float(w)))))
            img = img.resize((self.max_width, nh), Image.Resampling.BILINEAR)
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=self.jpeg_quality, optimize=False)
        return out.getvalue()

    def capture_if_changed(
        self,
        win_info: Dict[str, Any],
        force: bool = False,
    ) -> Tuple[Optional[bytes], bool]:
        """
        Return `(jpeg_bytes, was_skipped_static)`.
        If capture fails (e.g. exclusive fullscreen / isolated desktop), returns `(None, False)`.
        """
        img = self._grab_rect_pil(
            int(win_info.get("hwnd", 0) or 0),
            int(win_info.get("client_x", 0) or 0),
            int(win_info.get("client_y", 0) or 0),
            int(win_info.get("client_w", 0) or 0),
            int(win_info.get("client_h", 0) or 0),
        )
        if img is None:
            now = time.time()
            if now - self._last_capture_err_ts >= 30.0:
                self._last_capture_err_ts = now
                diag_logger.record_event("coach", "Screen capture unavailable (check Window Mode in AoE3)", level="WARNING")
            return None, False

        # Reject all-black frames (common when DX9 exclusive fullscreen blocks BitBlt)
        extrema = img.convert("L").getextrema()
        if extrema and extrema[1] <= 4:
            return None, False

        if not force and not self.has_changed(img):
            return None, True
        if force:
            self.has_changed(img, threshold=0.0)
        return self.encode_jpeg(img), False


# ---------------------------------------------------------------------------
# Minimal Stdlib Gemini Interactions API Client (zero extra pip packages!)
# ---------------------------------------------------------------------------
class GeminiAPIError(RuntimeError):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.message = message


def extract_interaction_text(payload: Dict[str, Any]) -> str:
    """Extract final trailing `model_output` text from an Interactions API JSON response."""
    steps = payload.get("steps")
    if not isinstance(steps, list):
        return ""
    trailing: List[str] = []
    for step in reversed(steps):
        if not isinstance(step, dict):
            continue
        if step.get("type") == "model_output":
            parts = step.get("content") or []
            chunk = []
            for p in parts:
                if isinstance(p, dict) and p.get("type") == "text" and p.get("text"):
                    chunk.append(str(p["text"]))
            if chunk:
                trailing.append("".join(chunk))
        elif trailing:
            break
    trailing.reverse()
    return "".join(trailing).strip()


class GeminiInteractionsClient:
    """Thin, thread-safe REST client for Google's Gemini Interactions API (`v1/interactions`)."""

    def __init__(self, api_key_getter: Callable[[], str]) -> None:
        self._get_key = api_key_getter
        self._endpoint = INTERACTIONS_URL_V1

    def create(
        self,
        model: str,
        text_prompt: str,
        system_instruction: str,
        jpeg_bytes: Optional[bytes] = None,
        image_resolution: str = "medium",
        thinking_level: str = "low",
        max_output_tokens: int = 96,
        timeout_sec: float = 14.0,
    ) -> str:
        api_key = (self._get_key() or "").strip()
        if not api_key:
            raise GeminiAPIError(0, "No Gemini API key set")

        if jpeg_bytes:
            inp: Any = [
                {"type": "text", "text": text_prompt},
                {
                    "type": "image",
                    "data": base64.b64encode(jpeg_bytes).decode("ascii"),
                    "mime_type": "image/jpeg",
                    "resolution": image_resolution,
                },
            ]
        else:
            inp = text_prompt

        body = {
            "model": model,
            "system_instruction": system_instruction,
            "input": inp,
            "store": False,
            "generation_config": {
                "thinking_level": thinking_level,
                "max_output_tokens": int(max_output_tokens),
            },
        }
        raw_body = json.dumps(body).encode("utf-8")

        endpoints_to_try = [self._endpoint]
        if self._endpoint == INTERACTIONS_URL_V1:
            endpoints_to_try.append(INTERACTIONS_URL_BETA)

        last_err: Optional[GeminiAPIError] = None
        for url in endpoints_to_try:
            req = urllib.request.Request(
                url,
                data=raw_body,
                method="POST",
                headers={
                    "x-goog-api-key": api_key,
                    "Content-Type": "application/json",
                    "Api-Revision": API_REVISION_HEADER,
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                    resp_data = json.loads(resp.read().decode("utf-8", errors="replace"))
                    self._endpoint = url
                    return extract_interaction_text(resp_data)
            except urllib.error.HTTPError as he:
                err_txt = ""
                try:
                    err_txt = he.read().decode("utf-8", errors="replace")[:300]
                except Exception:
                    pass
                last_err = GeminiAPIError(he.code, f"HTTP {he.code}: {err_txt or he.reason}")
                if he.code == 404 and url == INTERACTIONS_URL_V1:
                    continue
                raise last_err
            except urllib.error.URLError as ue:
                raise GeminiAPIError(-1, f"Network error: {ue.reason}")
            except TimeoutError:
                raise GeminiAPIError(-2, "Request timed out")
            except Exception as exc:
                raise GeminiAPIError(-3, str(exc))

        raise last_err or GeminiAPIError(-3, "Unknown Gemini API error")

    def test_key(self, api_key: str) -> Tuple[bool, str]:
        """Quick 1-call validation for the API key dialog."""
        tmp_client = GeminiInteractionsClient(lambda: api_key)
        try:
            reply = tmp_client.create(
                model=DEFAULT_WATCH_MODEL,
                text_prompt="Reply OK.",
                system_instruction="Reply with the single word OK.",
                thinking_level="minimal",
                max_output_tokens=16,
                timeout_sec=10.0,
            )
            return True, f"Connected ({reply or 'OK'})"
        except GeminiAPIError as ge:
            if ge.status_code in (400, 401, 403):
                return False, f"Invalid key (HTTP {ge.status_code})"
            if ge.status_code == 429:
                return True, "Key valid (rate-limited right now — HTTP 429)"
            return False, ge.message[:120]


# ---------------------------------------------------------------------------
# Compact Snapshot Formatter (fewest input tokens possible!)
# ---------------------------------------------------------------------------
def format_compact_stats(snap: Dict[str, Any], seen_tracker: SeenEnemyTracker) -> str:
    if not snap or not snap.get("in_match"):
        return "State: not in match."
    gt = int(float(snap.get("game_time_sec", 0.0) or 0.0))
    civ = snap.get("civ", "Unknown")
    age = int(snap.get("age", 1) or 1)
    f = int(float(snap.get("food", 0) or 0))
    w = int(float(snap.get("wood", 0) or 0))
    c = int(float(snap.get("coin", 0) or 0))
    fps = float(snap.get("food_per_sec", 0) or 0)
    wps = float(snap.get("wood_per_sec", 0) or 0)
    cps = float(snap.get("coin_per_sec", 0) or 0)
    pop = int(snap.get("pop", 0) or 0)
    cap = int(snap.get("pop_cap", 0) or 0)
    vills = int(snap.get("villagers", 0) or 0)
    ships = int(snap.get("shipments_available", 0) or 0)
    rec = str(snap.get("next_recommended_card", "") or "")
    extra = f" | Export:{int(float(snap.get('export',0) or 0))}" if snap.get("civ_family") == "asi" else ""
    rec_txt = f" | TopCard:{rec}" if rec and "None" not in rec and "russia" in str(civ).lower() else ""
    seen = seen_tracker.summary_text()
    return (
        f"Time {gt//60}:{gt%60:02d} | Civ:{civ} Age:{age} | "
        f"F:{f}(+{fps:.1f}/s) W:{w}(+{wps:.1f}/s) C:{c}(+{cps:.1f}/s){extra} | "
        f"Pop:{pop}/{cap} Vills:{vills} | Ships:{ships}{rec_txt} | SeenEnemy:{seen}"
    )


def parse_watch_response(raw: str) -> Tuple[str, str]:
    """Parse `SEEN: ...` and `TIP: ...` lines from watcher model output."""
    seen_line = ""
    tip_line = ""
    for line in str(raw or "").splitlines():
        ls = line.strip()
        if not ls:
            continue
        if ls.upper().startswith("SEEN:"):
            seen_line = ls[5:].strip()
        elif ls.upper().startswith("TIP:"):
            tip_line = ls[4:].strip()
    if not seen_line and not tip_line and raw:
        tip_line = raw.strip()
    return seen_line, sanitize_short_line(tip_line, max_words=10, max_chars=78)


# ---------------------------------------------------------------------------
# Main Switchable Coach Controller
# ---------------------------------------------------------------------------
class LiveCoachController:
    """
    Coordinates offline macro blunder detection, optional periodic Gemini Vision
    screen watching, visible enemy unit/tier memory, and instant F10 Q&A.

    Emits messages via `on_message(text, kind, ttl_sec)` where `kind` is one of:
    `"tip"` | `"warn"` | `"urgent"` | `"answer"` | `"info"` | `"thinking"`.
    """

    def __init__(
        self,
        on_message: Callable[[str, str, float], None],
        find_window_fn: Optional[Callable[[int], Optional[Dict[str, Any]]]] = None,
    ) -> None:
        self.on_message = on_message
        self._find_window_fn = find_window_fn
        self._lock = threading.Lock()
        self._running = False
        self._thread: Optional[threading.Thread] = None

        self._snapshot: Dict[str, Any] = {}
        self._config: Dict[str, Any] = dict(diag_logger.DEFAULT_CONFIG)
        self._api_key: str = load_api_key()

        self.macro = InstantMacroAnalyzer()
        self.seen = SeenEnemyTracker()
        self.capturer = ScreenCapturer(max_width=768, jpeg_quality=68)
        self.client = GeminiInteractionsClient(self.get_api_key)

        self._recent_tips: Deque[str] = deque(maxlen=6)
        self._last_watch_ts: float = 0.0
        self._backoff_until: float = 0.0
        self._backoff_sec: float = 30.0
        self._bad_key_notified: bool = False
        self._quota_notified: bool = False
        self._prev_in_match: bool = False
        self._prev_game_t: float = 0.0
        self._ask_busy: bool = False

        # Lightweight runtime & photo-sent counters for diagnostics / tray status
        self.calls_watch: int = 0
        self.calls_ask: int = 0
        self.photos_sent_ask: int = 0
        self.photos_failed_capture: int = 0
        self.frames_skipped_static: int = 0
        self.last_photo_ts: float = 0.0
        self.last_photo_kb: float = 0.0
        self.last_photo_status: str = "no API key set" if not self._api_key else "waiting for match"
        self.last_error: str = ""

    def get_api_key(self) -> str:
        with self._lock:
            return self._api_key

    def set_api_key(self, key: str) -> bool:
        cleaned = str(key or "").strip()
        ok = save_api_key(cleaned)
        with self._lock:
            self._api_key = cleaned
            self._bad_key_notified = False
            self._quota_notified = False
            self._backoff_until = 0.0
            self._backoff_sec = 30.0
            self.last_photo_status = "waiting for match" if cleaned else "no API key set"
        return ok

    def has_api_key(self) -> bool:
        return bool(self.get_api_key())

    def update_state(self, snapshot: Dict[str, Any], config: Dict[str, Any]) -> None:
        with self._lock:
            self._snapshot = dict(snapshot) if snapshot else {}
            self._config = dict(config) if config else dict(diag_logger.DEFAULT_CONFIG)

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="AoE3CoachLoop")
        self._thread.start()
        diag_logger.record_event("coach", f"LiveCoachController started (api_key={mask_api_key(self._api_key)})")

    def stop(self) -> None:
        self._running = False

    def _emit(self, text: str, kind: str = "tip", ttl_sec: float = 7.0) -> None:
        clean = sanitize_short_line(text, max_words=16, max_chars=108)
        if not clean:
            return
        try:
            self.on_message(clean, kind, float(ttl_sec))
        except Exception:
            pass

    def _is_duplicate_tip(self, tip: str) -> bool:
        tl = re.sub(r"[^a-z0-9 ]", "", tip.lower()).strip()
        if not tl:
            return True
        for prev in self._recent_tips:
            pl = re.sub(r"[^a-z0-9 ]", "", prev.lower()).strip()
            if tl == pl or difflib.SequenceMatcher(None, tl, pl).ratio() >= 0.76:
                return True
        return False

    def _record_tip(self, tip: str) -> None:
        self._recent_tips.append(tip)

    def _reset_match_memory(self) -> None:
        self.macro.reset()
        self.seen.reset()
        self.capturer.reset_change_state()
        self._recent_tips.clear()
        self._quota_notified = False

    def _loop(self) -> None:
        while self._running:
            with self._lock:
                cfg = dict(self._config)
                snap = dict(self._snapshot)
                api_key = self._api_key

            enabled = bool(cfg.get("coach_enabled", True))
            if not enabled:
                # Zero work when switched off!
                time.sleep(0.5)
                continue

            in_match = bool(snap.get("in_match", False))
            is_paused = bool(snap.get("is_paused", False))
            gt = float(snap.get("game_time_sec", 0.0) or 0.0)

            if in_match and (not self._prev_in_match or gt < self._prev_game_t - 5.0):
                self._reset_match_memory()
                self._last_watch_ts = time.time() - 2.0  # first watch shortly after match opens
            self._prev_in_match = in_match
            self._prev_game_t = gt

            if not in_match or is_paused:
                time.sleep(0.45)
                continue

            now = time.time()

            # Tier 1: Instant zero-CPU offline macro & mistake checks
            if bool(cfg.get("coach_offline_tips", True)):
                hit = self.macro.check(snap, now=now)
                if hit is not None:
                    lvl, msg = hit
                    if not self._is_duplicate_tip(msg):
                        self._record_tip(msg)
                        self._emit(msg, kind=lvl, ttl_sec=7.5 if lvl == "urgent" else 6.5)

            # Tier 3: Periodic Gemini Vision screen watcher (if toggled ON + key set)
            vision_on = bool(cfg.get("coach_vision_enabled", True))
            interval = int(cfg.get("coach_interval_sec", 8) or 8)
            interval = max(5, min(60, interval))
            if (
                vision_on
                and api_key
                and not self._ask_busy
                and now >= self._backoff_until
                and (now - self._last_watch_ts) >= interval
            ):
                self._last_watch_ts = now
                self._run_vision_tick(snap, cfg)

            time.sleep(0.35)

    def _get_active_aoe3_window(self, snap: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not callable(self._find_window_fn):
            return None
        pid = int(snap.get("pid", 0) or 0)
        if not pid:
            return None
        try:
            win = self._find_window_fn(pid)
            if not win or win.get("is_minimized") or not win.get("is_foreground"):
                return None
            if win.get("client_w", 0) < 640 or win.get("client_h", 0) < 480:
                return None
            return win
        except Exception:
            return None

    def _run_vision_tick(self, snap: Dict[str, Any], cfg: Dict[str, Any]) -> None:
        win = self._get_active_aoe3_window(snap)
        if not win:
            return
        jpeg, skipped = self.capturer.capture_if_changed(win, force=False)
        if skipped:
            self.frames_skipped_static += 1
            if self.calls_watch == 0:
                self.last_photo_status = "waiting for screen change"
            return
        if not jpeg:
            self.photos_failed_capture += 1
            self.last_photo_status = "capture failed (check Window Mode)"
            return

        photo_kb = round(len(jpeg) / 1024.0, 1)
        stats_line = format_compact_stats(snap, self.seen)
        recent = "; ".join(list(self._recent_tips)[-3:]) or "none"
        prompt = f"Stats: {stats_line}\nRecent tips (do not repeat): {recent}"
        model = str(cfg.get("coach_model_watch") or DEFAULT_WATCH_MODEL)

        try:
            raw = self.client.create(
                model=model,
                text_prompt=prompt,
                system_instruction=WATCH_SYSTEM_PROMPT,
                jpeg_bytes=jpeg,
                image_resolution="medium",
                thinking_level="minimal",
                max_output_tokens=72,
                timeout_sec=12.0,
            )
            self.calls_watch += 1
            self.last_photo_ts = time.time()
            self.last_photo_kb = photo_kb
            self.last_photo_status = f"sent OK ({photo_kb:.0f} KB)"
            self._backoff_sec = 30.0
            self.last_error = ""
            seen_raw, tip = parse_watch_response(raw)
            diag_logger.record_event(
                "coach",
                f"Vision photo #{self.calls_watch} sent ({photo_kb:.1f} KB, skipped={self.frames_skipped_static}) "
                f"-> SEEN={seen_raw or 'NONE'} | TIP={tip or 'NONE'}",
            )
            gt = float(snap.get("game_time_sec", 0.0) or 0.0)
            new_upgrades = self.seen.record_line(seen_raw, gt)
            if new_upgrades:
                diag_logger.record_event("coach", f"Visible enemy spotted: {', '.join(new_upgrades)}")
            if tip and not self._is_duplicate_tip(tip):
                self._record_tip(tip)
                kind = "urgent" if any(w in tip.lower() for w in ("raid", "attack", "housed", "cannon", "flank", "guard", "imperial", "bad fight", "pull")) else "tip"
                self._emit(tip, kind=kind, ttl_sec=7.5)
            elif new_upgrades:
                # Surface brand-new high-tier upgrade sighting briefly even if model gave TIP: NONE
                up_txt = f"Spotted {new_upgrades[0]} — match upgrade!"
                if not self._is_duplicate_tip(up_txt):
                    self._record_tip(up_txt)
                    self._emit(up_txt, kind="warn", ttl_sec=7.0)
        except GeminiAPIError as ge:
            self.last_error = ge.message[:140]
            self.last_photo_status = f"error (HTTP {ge.status_code})" if ge.status_code > 0 else "network error"
            diag_logger.record_event("coach", f"Vision tick error: {self.last_error}", level="WARNING")
            if ge.status_code in (401, 403):
                self._backoff_until = time.time() + 600.0
                if not self._bad_key_notified:
                    self._bad_key_notified = True
                    self._emit("Bad Gemini API key — update in tray.", kind="warn", ttl_sec=8.0)
            elif ge.status_code == 429:
                self._backoff_until = time.time() + self._backoff_sec
                self._backoff_sec = min(300.0, self._backoff_sec * 1.8)
                if not self._quota_notified:
                    self._quota_notified = True
                    self._emit("Gemini limit hit — pausing screen watch.", kind="info", ttl_sec=6.0)
            else:
                self._backoff_until = time.time() + 20.0

    def ask_async(self, question: str, include_screen: bool = True, pre_captured_jpeg: Optional[bytes] = None) -> None:
        """
        Answer a player's quick question asynchronously without blocking UI or game.
        - Uses `gemini-4-hydrogen` (`thinking_level="low"`) + live stats + optional screen when API key is set.
        - Falls back instantaneously to `OfflineCounterLookup` if no API key or network fails.
        """
        q = str(question or "").strip()
        if not q:
            return
        threading.Thread(
            target=self._ask_worker,
            args=(q, bool(include_screen), pre_captured_jpeg),
            daemon=True,
            name="AoE3CoachAsk",
        ).start()

    def capture_now_for_ask(self) -> Optional[bytes]:
        """Grab AoE3 frame immediately when F10 is pressed (before Ask popup opens over it)."""
        with self._lock:
            snap = dict(self._snapshot)
            cfg = dict(self._config)
        if not bool(cfg.get("coach_enabled", True)):
            return None
        pid = int(snap.get("pid", 0) or 0)
        if not pid or not callable(self._find_window_fn):
            return None
        try:
            win = self._find_window_fn(pid)
            if not win or win.get("is_minimized"):
                return None
            jpeg, _ = self.capturer.capture_if_changed(win, force=True)
            return jpeg
        except Exception:
            return None

    def _ask_worker(self, question: str, include_screen: bool, pre_jpeg: Optional[bytes]) -> None:
        with self._lock:
            snap = dict(self._snapshot)
            cfg = dict(self._config)
            api_key = self._api_key

        # Instant offline answer when no API key is configured
        if not api_key:
            local = OfflineCounterLookup.answer(question, snap, self.seen, self.macro.last_tip)
            if local:
                self._emit(local, kind="answer", ttl_sec=10.0)
            else:
                self._emit("Set free Gemini API key in tray -> AI Coach.", kind="info", ttl_sec=8.0)
            return

        # Fast-path: pure single-unit offline counter prints immediately while or without waiting?
        # If user didn't mention screen/current situation AND has a clear offline hit, show it if AI is offline;
        # otherwise ask gemini-4-hydrogen for full civ + age + screen-aware precision (~1-2s).
        self._emit("…", kind="thinking", ttl_sec=12.0)
        self._ask_busy = True
        try:
            jpeg = pre_jpeg if include_screen else None
            stats_line = format_compact_stats(snap, self.seen)
            prompt = f"Stats: {stats_line}\nQuestion: {question}"
            model = str(cfg.get("coach_model_ask") or DEFAULT_ASK_MODEL)
            reply = self.client.create(
                model=model,
                text_prompt=prompt,
                system_instruction=ASK_SYSTEM_PROMPT,
                jpeg_bytes=jpeg,
                image_resolution="medium",
                thinking_level="low",
                max_output_tokens=80,
                timeout_sec=14.0,
            )
            self.calls_ask += 1
            if jpeg:
                self.photos_sent_ask += 1
                self.last_photo_ts = time.time()
                self.last_photo_kb = round(len(jpeg) / 1024.0, 1)
                self.last_photo_status = f"ask photo OK ({self.last_photo_kb:.0f} KB)"
                diag_logger.record_event("coach", f"Ask photo #{self.photos_sent_ask} sent ({self.last_photo_kb:.1f} KB) Q='{question[:40]}'")
            self.last_error = ""
            ans = sanitize_short_line(reply, max_words=16, max_chars=108)
            if ans:
                self._emit(ans, kind="answer", ttl_sec=11.0)
            else:
                fallback = OfflineCounterLookup.answer(question, snap, self.seen, self.macro.last_tip)
                self._emit(fallback or "No answer — try rephrasing.", kind="answer", ttl_sec=7.0)
        except GeminiAPIError as ge:
            self.last_error = ge.message[:140]
            diag_logger.record_event("coach", f"Ask error: {self.last_error}", level="WARNING")
            fallback = OfflineCounterLookup.answer(question, snap, self.seen, self.macro.last_tip)
            if fallback:
                self._emit(fallback, kind="answer", ttl_sec=10.0)
            elif ge.status_code in (401, 403):
                self._emit("Invalid Gemini API key — update in tray.", kind="warn", ttl_sec=8.0)
            elif ge.status_code == 429:
                self._emit("Rate limit hit — wait a moment.", kind="warn", ttl_sec=6.0)
            else:
                self._emit("Coach offline — check internet.", kind="warn", ttl_sec=6.0)
        finally:
            self._ask_busy = False

    def get_photo_status_line(self) -> str:
        """Compact user-facing proof of whether screenshots are being sent to Gemini."""
        total = self.calls_watch + self.photos_sent_ask
        with self._lock:
            has_key = bool(self._api_key)
            enabled = bool(self._config.get("coach_enabled", True))
            vis_on = bool(self._config.get("coach_vision_enabled", True))
        if not has_key:
            return f"Photos Sent: {total} (no API key set)"
        if not enabled:
            return f"Photos Sent: {total} (coach OFF)"
        if not vis_on:
            return f"Photos Sent: {total} (vision OFF)"
        if self.last_photo_ts > 0:
            ago = max(0, int(time.time() - self.last_photo_ts))
            return f"Photos Sent: {total} ({self.last_photo_kb:.0f}KB, {ago}s ago · {self.frames_skipped_static} skipped)"
        return f"Photos Sent: 0 ({self.last_photo_status})"

    def get_diagnostics(self) -> Dict[str, Any]:
        with self._lock:
            cfg = dict(self._config)
            key_set = bool(self._api_key)
        ago = round(time.time() - self.last_photo_ts, 1) if self.last_photo_ts > 0 else None
        return {
            "coach_enabled": bool(cfg.get("coach_enabled", True)),
            "coach_vision_enabled": bool(cfg.get("coach_vision_enabled", True)),
            "coach_interval_sec": int(cfg.get("coach_interval_sec", 8) or 8),
            "api_key_configured": key_set,
            "photos_sent_total": self.calls_watch + self.photos_sent_ask,
            "photos_sent_watch": self.calls_watch,
            "photos_sent_ask": self.photos_sent_ask,
            "photos_failed_capture": self.photos_failed_capture,
            "frames_skipped_static": self.frames_skipped_static,
            "last_photo_kb": self.last_photo_kb,
            "last_photo_ago_sec": ago,
            "last_photo_status": self.last_photo_status,
            "calls_ask_total": self.calls_ask,
            "seen_enemies": self.seen.summary_text(),
            "last_error": self.last_error,
        }
