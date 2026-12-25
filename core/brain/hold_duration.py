"""
Hold Duration Manager — style-aware, LLM-adjustable hold system.

Bukan angka fix, tapi dinamis berdasarkan:
1. Trading style (scalp/day/swing/position)
2. Kondisi posisi (profit/loss/retrace)
3. Rekomendasi LLM per posisi
4. Market regime
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Optional

log = logging.getLogger(__name__)

_REPO = Path(os.getcwd())

# ═══════════════════════════════════════════
# STYLE-BASED HOLD PROFILES
# ═══════════════════════════════════════════
HOLD_PROFILES = {
    "SCALP": {
        "min_hold_min": 5,
        "max_hold_min": 30,
        "exit_review_after_min": 15,
        "desc": "Scalp — cepat masuk keluar, target kecil",
    },
    "DAY_TRADE": {
        "min_hold_min": 30,
        "max_hold_min": 480,  # 8 jam
        "exit_review_after_min": 120,
        "desc": "Day trade — intraday, hold beberapa jam",
    },
    "SWING": {
        "min_hold_min": 120,  # 2 jam
        "max_hold_min": 4320,  # 3 hari
        "exit_review_after_min": 480,  # 8 jam
        "desc": "Swing — hold beberapa hari, ikut tren",
    },
    # gaya adaptif (core/brain/gaya_adaptif.py): dipilih per pair dari kondisi pasar
    "INTRADAY": {"min_hold_min": 30, "max_hold_min": 480, "exit_review_after_min": 120, "desc": "Intraday — hold jam"},
    "SWING_PENDEK": {"min_hold_min": 120, "max_hold_min": 4320, "exit_review_after_min": 480, "desc": "Swing pendek — hold 2 jam-3 hari"},
    "SWING_PANJANG": {"min_hold_min": 240, "max_hold_min": 10080, "exit_review_after_min": 720, "desc": "Swing panjang — hold 4 jam-7 hari, beri ruang tren"},
    "POSITION": {
        "min_hold_min": 480,  # 8 jam
        "max_hold_min": 43200,  # 30 hari
        "exit_review_after_min": 1440,  # 24 jam
        "desc": "Position — hold lama, tren besar",
    },
}

# Default kalau style tidak dikenali
DEFAULT_PROFILE = "DAY_TRADE"


# ═══════════════════════════════════════════
# CORE FUNCTIONS
# ═══════════════════════════════════════════

def get_style_for_pair(pair: str) -> str:
    """Get trading style for pair. Returns INTRADAY/SWING_PENDEK/SWING_PANJANG (adaptif) atau gaya tabel lama."""
    try:
        from core.brain import gaya_adaptif as _ga
        g = _ga.gaya_pair(pair)
        if g:
            return g
    except Exception:
        pass
    try:
        from core.brain.trading_style import PAIR_STYLE_DEFAULTS
        style = PAIR_STYLE_DEFAULTS.get(pair, DEFAULT_PROFILE)
        return style.upper().replace(" ", "_")
    except Exception:
        return DEFAULT_PROFILE


def get_hold_profile(style: str = "") -> dict:
    """Get hold profile for a trading style."""
    style = style.upper().replace(" ", "_")
    return HOLD_PROFILES.get(style, HOLD_PROFILES[DEFAULT_PROFILE])


def get_hold_limits(pair: str = "", style: str = "") -> dict:
    """
    Get effective hold limits for a pair.
    Returns: {min_hold_min, max_hold_min, exit_review_after_min, style, desc}
    """
    if not style:
        style = get_style_for_pair(pair)

    profile = get_hold_profile(style)

    # Check adaptive config override
    try:
        from core.brain.adaptive_config import get_param

        # LLM bisa override min_hold per pair
        adaptive_min = get_param("hold_duration_min", pair=pair,
                                  fallback=profile["min_hold_min"])
        # Clamp ke profile range
        adaptive_min = max(profile["min_hold_min"],
                           min(profile["max_hold_min"], adaptive_min))
    except Exception:
        adaptive_min = profile["min_hold_min"]

    return {
        "style": style,
        "min_hold_min": adaptive_min,
        "max_hold_min": profile["max_hold_min"],
        "exit_review_after_min": profile["exit_review_after_min"],
        "desc": profile["desc"],
    }


def should_allow_exit(pair: str, hold_minutes: float, pnl_pct: float,
                       peak_pnl_pct: float = 0.0,
                       exit_reason: str = "") -> dict:
    """
    Determine if exit should be allowed based on hold duration and style.

    Returns:
        {
            "allow_exit": bool,
            "reason": str,
            "style": str,
            "hold_status": "too_early" | "ok" | "review_needed" | "overdue",
        }
    """
    limits = get_hold_limits(pair)
    style = limits["style"]
    min_hold = limits["min_hold_min"]
    max_hold = limits["max_hold_min"]
    review_after = limits["exit_review_after_min"]

    # 1. HARD STOP — selalu boleh exit (safety)
    if exit_reason and ("HARD STOP" in exit_reason.upper() or
                        "CATASTROPHE" in exit_reason.upper() or
                        "STOP LOSS" in exit_reason.upper()):
        return {"allow_exit": True, "reason": "hard stop — safety override",
                "style": style, "hold_status": "ok"}

    # 2. MIN HOLD — belum waktunya exit
    if hold_minutes < min_hold:
        # Kecuali kalau posisi sudah RUGI melewati derau (14 Okt 2026): hold minimum dibuat untuk mencegah exit dini di derau/untung tipis,
        # BUKAN untuk menahan posisi yang tesisnya batal. Dulu ambangnya -5% sehingga exit yang sudah diputuskan ikut tertahan.
        # Ambang: HOLD_MIN_RUGI_EXIT_PCT (bawaan 1,0%).
        try:
            import os as _os
            _ambang = float(_os.environ.get("HOLD_MIN_RUGI_EXIT_PCT", "1.0") or 1.0)
        except ValueError:
            _ambang = 1.0
        if pnl_pct <= -abs(_ambang):
            return {"allow_exit": True,
                    "reason": f"loss {pnl_pct:.1f}% > threshold, allow early exit",
                    "style": style, "hold_status": "ok"}
        return {"allow_exit": False,
                "reason": f"hold {hold_minutes:.0f}m < min {min_hold:.0f}m ({style})",
                "style": style, "hold_status": "too_early"}

    # 3. REVIEW NEEDED — sudah waktunya review
    if hold_minutes >= review_after and hold_minutes < max_hold:
        # Boleh exit tapi LLM seharusnya sudah review
        return {"allow_exit": True,
                "reason": f"hold {hold_minutes:.0f}m, review threshold {review_after:.0f}m",
                "style": style, "hold_status": "review_needed"}

    # 4. OVERDUE — sudah terlalu lama
    if hold_minutes >= max_hold:
        return {"allow_exit": True,
                "reason": f"hold {hold_minutes:.0f}m > max {max_hold:.0f}m ({style})",
                "style": style, "hold_status": "overdue"}

    # 5. NORMAL — dalam range, boleh exit
    return {"allow_exit": True, "reason": "within hold range",
            "style": style, "hold_status": "ok"}


def get_hold_context_for_llm(pair: str, hold_minutes: float,
                              pnl_pct: float) -> str:
    """Get hold context string for LLM prompt."""
    limits = get_hold_limits(pair)
    style = limits["style"]
    min_hold = limits["min_hold_min"]
    max_hold = limits["max_hold_min"]
    review_after = limits["exit_review_after_min"]

    status = "ok"
    if hold_minutes < min_hold:
        status = "too_early"
    elif hold_minutes >= review_after:
        status = "review_needed"
    elif hold_minutes >= max_hold:
        status = "overdue"

    lines = [
        f"HOLD: style={style}, hold={hold_minutes:.0f}m, "
        f"min={min_hold:.0f}m, max={max_hold:.0f}m, "
        f"review_at={review_after:.0f}m, status={status}",
    ]

    if status == "too_early":
        lines.append(f"  ⚠️ Belum waktunya exit — tunggu {min_hold - hold_minutes:.0f}m lagi")
    elif status == "review_needed":
        lines.append(f"  📋 Sudah {hold_minutes:.0f}m — review apakah masih valid")
    elif status == "overdue":
        lines.append(f"  ⏰ Sudah {hold_minutes:.0f}m — pertimbangkan exit")

    return "\n".join(lines)


def get_all_profiles_summary() -> str:
    """Get summary of all hold profiles for dashboard/display."""
    lines = ["=== Hold Profiles ==="]
    for style, profile in HOLD_PROFILES.items():
        lines.append(f"{style}: min={profile['min_hold_min']}m, "
                    f"max={profile['max_hold_min']}m, "
                    f"review_at={profile['exit_review_after_min']}m — "
                    f"{profile['desc']}")
    return "\n".join(lines)