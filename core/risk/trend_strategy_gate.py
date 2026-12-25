"""
Block TREND strategy in regimes where it performs poorly.

Applies to TRENDING / TRENDING_VOLATILE. CONSENSUS continuation
fallback and EARLY_MOMENTUM paths are unaffected.
"""

from __future__ import annotations

import logging

import config

log = logging.getLogger(__name__)

_DEFAULT_BLOCKED = frozenset({"TRENDING", "TRENDING_VOLATILE"})


def _blocked_regimes() -> frozenset[str]:
    raw = str(
        getattr(config, "SKIP_TREND_STRATEGY_REGIMES", "TRENDING,TRENDING_VOLATILE") or ""
    ).upper()
    if not raw.strip():
        return _DEFAULT_BLOCKED
    return frozenset(r.strip() for r in raw.split(",") if r.strip())


def trend_strategy_gate_enabled() -> bool:
    return bool(getattr(config, "SKIP_TREND_STRATEGY_ENABLED", True))


def is_trend_strategy_blocked(regime: str) -> bool:
    """True when TREND strategy must not be routed for this market regime."""
    if not trend_strategy_gate_enabled():
        return False
    r = str(regime or "UNKNOWN").upper()
    return r in _blocked_regimes()


def filter_trend_strategy_candidates(strategies: list[str], regime: str) -> list[str]:
    """Drop TREND from affinity candidates when the regime gate is active."""
    if not is_trend_strategy_blocked(regime):
        return list(strategies)
    return [s for s in strategies if str(s or "").upper() != "TREND"]


def log_trend_strategy_skip(pair: str, regime: str, *, route: str) -> None:
    log.info(
        "[%s] SKIP TREND strategy | regime=%s route=%s (SKIP_TREND_STRATEGY_ENABLED)",
        pair,
        regime,
        route,
    )
