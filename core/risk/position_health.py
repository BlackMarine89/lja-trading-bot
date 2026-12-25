"""
Live position health scoring (monitoring + exit sensitivity hints).
"""

from __future__ import annotations

from typing import Any

import pandas as pd

import config
from core.prediction.continuation_exhaustion import assess_continuation_exhaustion
from core.prediction.predictive_market_behavior import assess_predictive_market_behavior


def _f(x: Any, default: float = 0.0) -> float:
    try:
        return float(x or default)
    except (TypeError, ValueError):
        return default


def score_position_health(
    *,
    pair: str,
    row: dict[str, Any],
    df_primary: pd.DataFrame | None = None,
    df_trend: pd.DataFrame | None = None,
    btc_bias: str = "neutral",
) -> dict[str, Any]:
    """
    Returns health score 0..1 (higher = healthier) and deterioration flags.
    """
    trap = _f(row.get("trap_at_entry", row.get("trap_probability", 0)))
    exec_q = _f(row.get("exec_quality_at_entry", row.get("execution_quality", 0.5)), 0.5)
    spread = _f(row.get("spread_at_entry", 0))
    u_pct = _f(row.get("unrealized_pnl_pct"))

    health = 0.72
    health += min(0.12, exec_q * 0.15)
    health -= trap * 0.35
    health -= min(0.15, spread * 8.0)
    if u_pct < -1.5:
        health -= 0.08

    continuation_risk = 0.0
    exhaustion = False
    trend_health = 0.5

    if df_primary is not None and not df_primary.empty:
        ce = assess_continuation_exhaustion(df_primary)
        exhaustion = bool(ce.get("blocked") or ce.get("overextended"))
        continuation_risk = 0.65 if ce.get("blocked") else (0.35 if ce.get("penalty") else 0.1)
        health -= float(ce.get("penalty", 0) or 0)
        if exhaustion:
            health -= 0.15

    if df_trend is not None and not df_trend.empty and df_primary is not None:
        try:
            from core.analysis.regime_detector import detect_regime_detail

            rd = detect_regime_detail(df_trend)
            pre = assess_predictive_market_behavior(
                pair,
                df_primary,
                df_trend,
                rd,
                None,
                {},
                btc_bias,
                signal=None,
                phase="pre_signal",
            )
            trap = max(trap, _f(pre.get("trap_probability")))
            continuation_risk = max(continuation_risk, _f(pre.get("reversal_probability")))
            td = str(pre.get("trend_direction", getattr(rd, "trend_direction", ""))).lower()
            if td in ("up", "bullish"):
                trend_health = 0.75
            elif td in ("down", "bearish"):
                trend_health = 0.25
                health -= 0.10
        except Exception:
            pass

    health = max(0.0, min(1.0, health))
    deteriorating = health < float(getattr(config, "POSITION_HEALTH_ALERT_BELOW", 0.42) or 0.42)
    tighten_trail = deteriorating or exhaustion or trap >= 0.50

    return {
        "health_score": round(health, 3),
        "trend_health": round(trend_health, 3),
        "continuation_risk": round(continuation_risk, 3),
        "trap_probability": round(trap, 3),
        "exhaustion_state": exhaustion,
        "execution_quality": round(exec_q, 3),
        "spread_deterioration": spread > float(
            getattr(config, "POSITION_HEALTH_SPREAD_WARN", 0.015) or 0.015
        ),
        "health_deteriorating": deteriorating,
        "tighten_trail_recommended": tighten_trail,
        "raise_exit_sensitivity": deteriorating,
    }
