"""
Hypothetical shadow actions — simulation only (never executed here).
"""

from __future__ import annotations

from typing import Any

# Hypothetical policy labels (Phase 1–2)
SHADOW_HOLD = "HOLD"
SHADOW_EXIT_NOW = "EXIT_NOW"
SHADOW_EXTEND_TP = "EXTEND_TP"
SHADOW_ACTIVATE_TRAIL = "ACTIVATE_TRAIL"
SHADOW_REDUCE_RISK = "REDUCE_RISK"
SHADOW_SCALE_OUT = "SCALE_OUT"


def _f(x: Any) -> float:
    try:
        return float(x or 0)
    except Exception:
        return 0.0


def suggest_shadow_action(features: dict[str, Any], pos_row: dict[str, Any]) -> str:
    """
    Heuristic shadow decision from features + exit-intel row.

    Conservative: bias toward HOLD unless clear edge / risk.
    """
    life = str(pos_row.get("lifecycle") or "")
    trail = str(features.get("trail_phase") or pos_row.get("trail_phase") or "")
    upnl = _f(features.get("unrealized_pnl_pct"))
    peak = _f(features.get("peak_pnl_pct"))
    dtp = features.get("dist_to_tp_pct")
    heat = str(features.get("heat_zone") or "")
    vol_ex = _f(features.get("volume_expansion"))
    hold = _f(features.get("hold_minutes"))

    if life == "SAFE_MODE":
        return SHADOW_REDUCE_RISK
    if life == "PARTIAL_TP" or str(pos_row.get("exit_plan") or "") == "SCALE_OUT":
        return SHADOW_SCALE_OUT
    if life in ("EXIT_READY", "EXIT_PENDING"):
        return SHADOW_EXIT_NOW
    if life == "EXIT_BLOCKED" and isinstance(dtp, (int, float)) and float(dtp) <= 0.25:
        return SHADOW_EXIT_NOW
    if heat == "red" and upnl > 0 and (peak - upnl) >= 0.8:
        return SHADOW_EXIT_NOW
    if trail == "ARMED" and peak >= 0.012 and upnl > 0.005:
        return SHADOW_ACTIVATE_TRAIL
    if isinstance(dtp, (int, float)) and float(dtp) > 2.5 and vol_ex >= 0.2 and upnl > -0.5:
        return SHADOW_EXTEND_TP
    if hold > 360 and upnl > 0.003 and heat == "yellow":
        return SHADOW_EXIT_NOW
    return SHADOW_HOLD


def live_display_label(pos_row: dict[str, Any]) -> str:
    """Human-readable 'live policy' hint from the same row the operator sees."""
    life = str(pos_row.get("lifecycle") or "")
    if life in ("EXIT_READY", "EXIT_PENDING"):
        return "EXIT_ACTIVE"
    if life == "EXIT_BLOCKED":
        return "EXIT_BLOCKED"
    if life == "SAFE_MODE":
        return "SAFE_MODE"
    if life == "PARTIAL_TP":
        return "PARTIAL_TP"
    return "HOLD"
