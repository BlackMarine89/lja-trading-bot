"""
Expansion classifier — HEALTHY_EXPANSION vs EUPHORIC_BLOWOFF vs NEUTRAL.
"""

from __future__ import annotations

import math
from typing import Any, Optional

import pandas as pd

import config


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return d
        return v
    except (TypeError, ValueError):
        return d


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def classify_expansion(
    df_primary: Optional[pd.DataFrame],
    *,
    mce: Optional[dict[str, Any]] = None,
    cex: Optional[dict[str, Any]] = None,
    ob_met: Any = None,
    predictive_pre: Optional[dict[str, Any]] = None,
    spread_frac: float = 0.0,
) -> dict[str, Any]:
    """
    Returns expansion_state, euphoria_score, healthy_expansion_score, structure_penalty_frac.
    """
    mce = mce or {}
    cex = cex or {}
    pre = predictive_pre if isinstance(predictive_pre, dict) else {}

    euph = _f(mce.get("euphoria_risk"))
    exp_q = _f(mce.get("expansion_quality"))
    exp_strength = _f(cex.get("expansion_strength"))
    vertical = bool(cex.get("vertical_candle"))
    trap = _f(pre.get("trap_probability"))
    exec_q = _f(pre.get("execution_quality_prediction"), 0.5)
    spread_risk = _clamp(spread_frac / max(float(getattr(config, "DYNAMIC_MAX_SPREAD_PCT", 0.01) or 0.01), 1e-6))

    upper_wick = 0.0
    close_pos = 0.5
    exp_ratio = _f(cex.get("expansion_ratio"), 1.0)
    if df_primary is not None and len(df_primary) >= 2:
        lo = df_primary.iloc[-1]
        o, h, l, c = _f(lo["open"]), _f(lo["high"]), _f(lo["low"]), _f(lo["close"])
        rng = max(h - l, 1e-12)
        upper_wick = (h - max(o, c)) / rng
        close_pos = (c - l) / rng

    imb = 1.0
    wall = False
    if ob_met is not None:
        try:
            imb = _f(getattr(ob_met, "imbalance_ratio", 1.0), 1.0)
            wall = bool(getattr(ob_met, "sell_wall_present", False))
        except Exception:
            pass

    blowoff_score = 0.0
    blowoff_score += 0.28 * _clamp(upper_wick - 0.2, 0, 0.8)
    blowoff_score += 0.22 * _clamp(exp_ratio - 1.8, 0, 1.2) / 1.2
    blowoff_score += 0.20 * euph
    blowoff_score += 0.15 * spread_risk
    blowoff_score += 0.10 * _clamp(trap - 0.35, 0, 0.5)
    if vertical and upper_wick > 0.35:
        blowoff_score += 0.12
    if wall and imb < 0.95:
        blowoff_score += 0.08

    healthy_score = 0.0
    healthy_score += 0.25 * _clamp(close_pos - 0.5, 0, 0.5) * 2
    healthy_score += 0.22 * exp_q
    healthy_score += 0.18 * (1.0 - upper_wick)
    healthy_score += 0.15 * exec_q
    healthy_score += 0.12 * _clamp(imb - 1.0, 0, 0.3)
    if exp_ratio >= 1.15 and exp_ratio <= 2.4:
        healthy_score += 0.08

    state = "NEUTRAL"
    penalty_frac = 0.0

    if blowoff_score >= 0.62 and blowoff_score > healthy_score + 0.12:
        state = "EUPHORIC_BLOWOFF"
        penalty_frac = min(
            0.22,
            0.10 + blowoff_score * float(getattr(config, "EXPANSION_BLOWOFF_PENALTY_MULT", 0.18) or 0.18),
        )
    elif healthy_score >= 0.52 and exec_q >= 0.55 and trap < 0.55:
        state = "HEALTHY_EXPANSION"
        penalty_frac = min(0.08, exp_strength * 0.06)
    elif str(mce.get("momentum_state", "")).upper() == "OVEREXTENDED":
        state = "OVEREXTENDED"
        penalty_frac = float(getattr(config, "STRUCTURE_PENALTY_OVEREXTENDED", 0.15) or 0.15)
    elif vertical:
        penalty_frac = float(getattr(config, "STRUCTURE_PENALTY_VERTICAL", 0.12) or 0.12)

    return {
        "expansion_state": state,
        "euphoria_score": round(blowoff_score, 4),
        "healthy_expansion_score": round(healthy_score, 4),
        "structure_penalty_frac": round(penalty_frac, 4),
        "expansion_ratio": round(exp_ratio, 4),
    }
