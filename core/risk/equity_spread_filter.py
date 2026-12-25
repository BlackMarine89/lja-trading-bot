"""
Equity-scaled spread limits — tighter filters for smaller accounts, adaptive by personality.
"""

from __future__ import annotations

from typing import Any, Optional

import config
from core.analysis.asset_classifier import (
    ILLIQUID_MICROCAP,
    MAJOR_CRYPTO,
    MEME_COIN,
    TOKENIZED_EQUITY,
    classify_pair,
)
from core.analysis.pair_personality_baselines import personality_spread_multiplier


# Personality max spread (fraction): 0.0045 = 0.45%
_PERSONALITY_SPREAD_FRAC: dict[str, float] = {
    "SAFE_MAJOR": 0.0045,
    "TOKENIZED_EQUITY": 0.0035,
    "ROTATIONAL": 0.0065,
    "THIN_LIQUIDITY": 0.0075,
    "MEME_TRAP": 0.0085,
}

_HARD_SPREAD_FRAC = 0.01  # 1% — block unless exceptional liquidity


def spread_personality_for_pair(pair: str) -> str:
    aci = classify_pair(pair)
    if aci.asset_class == TOKENIZED_EQUITY:
        return "TOKENIZED_EQUITY"
    if aci.asset_class == MAJOR_CRYPTO:
        return "SAFE_MAJOR"
    if aci.asset_class == MEME_COIN:
        return "MEME_TRAP"
    if aci.asset_class == ILLIQUID_MICROCAP:
        return "THIN_LIQUIDITY"
    return "ROTATIONAL"


def _quality_allows_spread_relief(
    predictive_pre: Optional[dict[str, Any]],
    *,
    liquidity_pass: bool = False,
) -> bool:
    pre = predictive_pre if isinstance(predictive_pre, dict) else {}
    trap = float(pre.get("trap_probability", 0.5) or 0.5)
    conf = float(
        pre.get("combined_entry_confidence", pre.get("predictive_confidence", 0)) or 0
    )
    exec_q = float(pre.get("execution_quality_prediction", 0) or 0)
    liq = float(pre.get("liquidity_score", 0) or 0)
    trap_max = float(getattr(config, "SPREAD_RELIEF_TRAP_MAX", 0.48) or 0.48)
    conf_min = float(getattr(config, "SPREAD_RELIEF_CONF_MIN", 0.62) or 0.62)
    exec_min = float(getattr(config, "SPREAD_RELIEF_EXEC_Q_MIN", 0.62) or 0.62)
    liq_ok = liquidity_pass or liq >= 0.55 or exec_q >= exec_min
    return liq_ok and trap < trap_max and conf >= conf_min


def effective_max_spread_frac(
    pair: str,
    *,
    equity_quote: float = 0.0,
    predictive_pre: Optional[dict[str, Any]] = None,
    liquidity_pass: bool = False,
) -> float:
    """
    Max allowed spread as fraction (e.g. 0.0035 = 0.35%).
  Personality caps apply when quality relief conditions pass.
    """
    eq = max(0.0, float(equity_quote or 0))
    if eq <= 0:
        eq = float(getattr(config, "PAPER_STARTING_BALANCE_QUOTE", 10_000_000) or 10_000_000)

    if eq < float(getattr(config, "EQUITY_SPREAD_TIER_SMALL_QUOTE", 5_000_000) or 5_000_000):
        base = float(getattr(config, "EQUITY_SPREAD_MAX_SMALL_ACCOUNT", 0.0035) or 0.0035)
    elif eq < float(getattr(config, "EQUITY_SPREAD_TIER_MID_QUOTE", 15_000_000) or 15_000_000):
        base = float(getattr(config, "EQUITY_SPREAD_MAX_MID_ACCOUNT", 0.0045) or 0.0045)
    else:
        base = float(getattr(config, "MAX_SPREAD_PCT", 0.005) or 0.005)

    personality = spread_personality_for_pair(pair)
    personality_cap = _PERSONALITY_SPREAD_FRAC.get(personality, 0.0065)

    if _quality_allows_spread_relief(predictive_pre, liquidity_pass=liquidity_pass):
        base = max(base, personality_cap)
    else:
        base = min(base, personality_cap * 0.82)

    aci = classify_pair(pair)
    if aci.asset_class == TOKENIZED_EQUITY:
        base = min(
            base,
            float(getattr(config, "TOKENIZED_EQUITY_MAX_SPREAD_FRAC", 0.0035) or 0.0035),
        )
    if aci.asset_class == MEME_COIN:
        base *= float(getattr(config, "MEME_SPREAD_STRICTNESS_MULT", 0.88) or 0.88)

    base *= personality_spread_multiplier(pair)
    floor = float(getattr(config, "EQUITY_SPREAD_MIN_FRAC", 0.0018) or 0.0018)
    return max(floor, base)


def spread_exceeds_limit(
    spread_pct: float,
    pair: str,
    *,
    equity_quote: float = 0.0,
    predictive_pre: Optional[dict[str, Any]] = None,
    liquidity_pass: bool = False,
) -> tuple[bool, float, float]:
    """
    Args:
        spread_pct: percent units (0.35 = 0.35%), matching orderbook metrics.

    Returns:
        (exceeded, limit_frac_as_pct, limit_frac)
    """
    lim_frac = effective_max_spread_frac(
        pair,
        equity_quote=equity_quote,
        predictive_pre=predictive_pre,
        liquidity_pass=liquidity_pass,
    )
    lim_pct = lim_frac * 100.0
    spread_frac = float(spread_pct) / 100.0

    if spread_frac > _HARD_SPREAD_FRAC + 1e-9:
        pre = predictive_pre if isinstance(predictive_pre, dict) else {}
        exec_q = float(pre.get("execution_quality_prediction", 0) or 0)
        liq = float(pre.get("liquidity_score", 0) or 0)
        exceptional = liquidity_pass or (exec_q >= 0.78 and liq >= 0.72)
        if not exceptional:
            return True, lim_pct, lim_frac

    return float(spread_pct) > lim_pct + 1e-9, lim_pct, lim_frac
