"""
Lightweight regime labels for shadow ML (interpretable, no ML libs).
"""

from __future__ import annotations

from typing import Any


def classify_regime(
    *,
    position_regime: str,
    btc_bias: str,
    heat_zone: str,
    vol_ratio: float,
    unreal_pct: float,
    dist_to_tp_pct: float | None,
    trail_phase: str,
) -> str:
    """
    Return a coarse regime bucket (string) for statistics only.

    Not a forecast — deterministic rules for learning buckets.
    """
    pr = (position_regime or "").strip().upper()
    bb = (btc_bias or "neutral").strip().lower()
    hz = (heat_zone or "yellow").strip().lower()
    vr = float(vol_ratio or 1.0)

    if vr >= 1.35 or hz == "red":
        return "HIGH_VOLATILITY"
    if vr <= 0.75:
        return "LOW_LIQUIDITY"
    if pr in ("BREAKOUT", "HIGH_VOLATILITY") or trail_phase in ("ACTIVE", "LOCKED"):
        return "BREAKOUT_ENVIRONMENT"
    if pr in ("SIDEWAYS",) and hz == "yellow" and (dist_to_tp_pct is not None and dist_to_tp_pct < 0.15):
        return "REVERSAL_ENVIRONMENT"
    if bb == "bullish" and pr in ("TRENDING", "TRENDING_VOLATILE"):
        return "TREND_BULL"
    if bb == "bearish" and pr in ("TRENDING", "TRENDING_VOLATILE"):
        return "TREND_BEAR"
    if pr in ("TRENDING", "TRENDING_VOLATILE"):
        return "TREND_BULL" if bb != "bearish" else "TREND_BEAR"
    return "SIDEWAYS"


def regime_confidence(regime: str, vol_ratio: float, exit_confidence: float) -> float:
    """Simple 0–1 scalar for dashboard (heuristic)."""
    base = 0.45
    if regime.startswith("TREND"):
        base += 0.12
    if regime == "HIGH_VOLATILITY":
        base += 0.05
    if vol_ratio >= 1.2:
        base += 0.06
    base += max(0.0, min(0.25, float(exit_confidence or 0) * 0.2))
    return max(0.0, min(1.0, round(base, 2)))
