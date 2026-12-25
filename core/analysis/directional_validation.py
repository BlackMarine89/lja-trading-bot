"""
Directional validation — penalize long entries against bearish trend structure.

Uses RegimeDetail.trend_direction and ADX; does not block recovery paths.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

import config
from core.analysis.regime_detector import RegimeDetail

log = logging.getLogger(__name__)


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, float(x)))


def assess_directional_long_risk(
    rd: Optional[RegimeDetail],
    *,
    btc_bias: str = "neutral",
    direction: str = "long",
) -> dict[str, Any]:
    """
    Returns penalties and flags for long-only bot evaluating a long entry.

    Keys:
      long_confidence_mult: multiply combined confidence (0..1)
      trap_boost: add to trap_probability
      continuation_suppression: subtract from continuation bias
      hard_block_long: bool — rare hard block on strong downtrend + high ADX
      direction_bias: str label for dashboard
      warnings: list[str]
    """
    out: dict[str, Any] = {
        "long_confidence_mult": 1.0,
        "trap_boost": 0.0,
        "continuation_suppression": 0.0,
        "hard_block_long": False,
        "direction_bias": "neutral",
        "warnings": [],
    }
    if (direction or "long").strip().lower() != "long":
        return out

    trend_dir = "flat"
    adx = 0.0
    regime = ""
    if rd is not None:
        trend_dir = str(getattr(rd, "trend_direction", "flat") or "flat").lower()
        adx = float(getattr(rd, "adx", 0) or 0)
        regime = str(getattr(rd, "regime", "") or "")

    if trend_dir == "down":
        out["direction_bias"] = "bearish"
        pen = float(getattr(config, "DIRECTIONAL_BEARISH_LONG_PENALTY", 0.18) or 0.18)
        out["long_confidence_mult"] = _clamp01(1.0 - pen)
        out["trap_boost"] = float(getattr(config, "DIRECTIONAL_BEARISH_TRAP_BOOST", 0.12) or 0.12)
        out["continuation_suppression"] = float(
            getattr(config, "DIRECTIONAL_BEARISH_CONT_SUPPRESS", 0.15) or 0.15
        )
        out["warnings"].append("BEARISH_TREND")

        if adx >= float(getattr(config, "DIRECTIONAL_HARD_BLOCK_ADX", 28) or 28):
            hard_enabled = bool(getattr(config, "DIRECTIONAL_HARD_BLOCK_ENABLED", True))
            if bool(getattr(config, "ADAPTIVE_EXECUTION_ENABLED", True)):
                out["hard_block_long"] = False
                out["long_confidence_mult"] = _clamp01(
                    out["long_confidence_mult"]
                    * (1.0 - float(getattr(config, "ADAPTIVE_BEARISH_LONG_CONF_PENALTY", 0.12) or 0.12))
                )
                out["warnings"].append("STRONG_DOWNTREND_SOFT")
            else:
                out["hard_block_long"] = hard_enabled
                out["warnings"].append("STRONG_DOWNTREND")

    elif trend_dir == "up":
        out["direction_bias"] = "bullish"
        if adx >= 22 and "TREND" in regime.upper():
            boost = float(getattr(config, "DIRECTIONAL_BULLISH_LONG_BOOST", 0.04) or 0.04)
            out["long_confidence_mult"] = _clamp01(1.0 + boost)

    if str(btc_bias or "").lower() == "bearish" and trend_dir != "up":
        out["trap_boost"] += float(
            getattr(config, "DIRECTIONAL_BTC_BEARISH_TRAP_BOOST", 0.08) or 0.08
        )
        out["long_confidence_mult"] *= _clamp01(
            1.0 - float(getattr(config, "DIRECTIONAL_BTC_BEARISH_PENALTY", 0.10) or 0.10)
        )
        out["warnings"].append("BTC_BEARISH")

    # High ADX + bearish direction → suppress continuation chase
    if trend_dir == "down" and adx >= float(getattr(config, "DIRECTIONAL_ADX_CONT_SUPPRESS", 24) or 24):
        out["continuation_suppression"] = max(
            out["continuation_suppression"],
            float(getattr(config, "DIRECTIONAL_HIGH_ADX_CONT_SUPPRESS", 0.22) or 0.22),
        )
        out["warnings"].append("ADX_CONTINUATION_TRAP")

    return out


def apply_directional_to_confidence(combined: float, directional: dict[str, Any]) -> float:
    mult = float(directional.get("long_confidence_mult", 1.0) or 1.0)
    return _clamp01(combined * mult)
