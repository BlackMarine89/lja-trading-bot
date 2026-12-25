"""
Overextension refinement — distinguish healthy trend extension from true euphoria.
"""

from __future__ import annotations

from typing import Any

import config


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def refine_momentum_state(
    raw_state: str,
    *,
    continuation_score: float,
    euphoria_risk: float,
    expansion_quality: float,
    trend_score: float,
    rv_score: float,
    liquidity_score: float,
) -> dict[str, Any]:
    """
    Map coarse MCE state into extension subclass + penalty multiplier.

    Only TRUE_EUPHORIC_EXTENSION applies heavy suppression.
    """
    state = str(raw_state or "").upper()
    cont = _f(continuation_score)
    euph = _f(euphoria_risk)
    exp_q = _f(expansion_quality)
    trend = _f(trend_score)
    rv = _f(rv_score)
    liq = _f(liquidity_score)

    extension_class = "NEUTRAL"
    penalty_mult = 1.0
    allow_speculative = True

    if euph >= 0.72 or (state == "EUPHORIC" and euph >= 0.58):
        extension_class = "TRUE_EUPHORIC_EXTENSION"
        penalty_mult = float(getattr(config, "EXTENSION_PENALTY_EUPHORIC", 1.0) or 1.0)
        allow_speculative = False
    elif state == "OVEREXTENDED":
        if trend >= 0.48 and euph < 0.48 and exp_q >= 0.42 and cont >= 0.42:
            extension_class = "HEALTHY_TREND_EXTENSION"
            penalty_mult = float(getattr(config, "EXTENSION_PENALTY_HEALTHY", 0.35) or 0.35)
            state = "HEALTHY_RUNNER"
        elif euph >= 0.52 or exp_q < 0.35:
            extension_class = "EARLY_OVEREXTENSION"
            penalty_mult = float(getattr(config, "EXTENSION_PENALTY_EARLY", 0.65) or 0.65)
        else:
            extension_class = "HEALTHY_TREND_EXTENSION"
            penalty_mult = float(getattr(config, "EXTENSION_PENALTY_HEALTHY", 0.35) or 0.35)
            if cont >= 0.44 and trend >= 0.45:
                state = "EARLY_CONTINUATION"
    elif state in ("HEALTHY_RUNNER", "EARLY_CONTINUATION") and trend >= 0.55:
        extension_class = "HEALTHY_TREND_EXTENSION"
        penalty_mult = float(getattr(config, "EXTENSION_PENALTY_HEALTHY", 0.35) or 0.35)

    if rv < 0.9 and trend < 0.40 and extension_class == "HEALTHY_TREND_EXTENSION":
        penalty_mult = min(1.0, penalty_mult * 1.2)

    return {
        "momentum_state": state,
        "extension_class": extension_class,
        "extension_penalty_mult": round(penalty_mult, 4),
        "allow_speculative_continuation": allow_speculative,
        "trend_score_used": round(trend, 4),
    }
