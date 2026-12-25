"""
Regime-aware CONSENSUS policy.

When SKIP_TREND blocks _strategy_trend in TRENDING, consensus fallback must not
flood the TRENDING path — prefer the volatile-regime profile instead.
"""

from __future__ import annotations

import logging

import config

log = logging.getLogger(__name__)

_DEFAULT_PREFERRED = frozenset({"TRENDING_VOLATILE"})
_DEFAULT_RESTRICT_FALLBACK = frozenset({"TRENDING", "SIDEWAYS"})


def _parse_regime_set(raw: str, default: frozenset[str]) -> frozenset[str]:
    text = str(raw or "").strip().upper()
    if not text:
        return default
    return frozenset(x.strip() for x in text.split(",") if x.strip())


def consensus_regime_gate_enabled() -> bool:
    return bool(getattr(config, "CONSENSUS_REGIME_GATE_ENABLED", True))


def preferred_regimes() -> frozenset[str]:
    return _parse_regime_set(
        str(getattr(config, "CONSENSUS_PREFERRED_REGIMES", "TRENDING_VOLATILE") or ""),
        _DEFAULT_PREFERRED,
    )


def restrict_fallback_regimes() -> frozenset[str]:
    return _parse_regime_set(
        str(
            getattr(config, "CONSENSUS_RESTRICT_FALLBACK_REGIMES", "TRENDING,SIDEWAYS")
            or ""
        ),
        _DEFAULT_RESTRICT_FALLBACK,
    )


def is_consensus_preferred_regime(regime: str) -> bool:
    if not consensus_regime_gate_enabled():
        return False
    return str(regime or "").upper() in preferred_regimes()


def is_consensus_fallback_blocked(regime: str) -> bool:
    if not consensus_regime_gate_enabled():
        return False
    return str(regime or "").upper() in restrict_fallback_regimes()


def _base_min_score() -> float:
    return float(getattr(config, "CONSENSUS_MIN_SCORE", 55.0) or 55.0)


def _preferred_min_score() -> float:
    return float(getattr(config, "CONSENSUS_PREFERRED_MIN_SCORE", 55.0) or 55.0)


def _restricted_boost() -> float:
    return float(getattr(config, "CONSENSUS_RESTRICTED_MIN_SCORE_BOOST", 8.0) or 8.0)


def effective_consensus_min_score_for_regime(regime: str) -> float:
    """
    Min consensus score for ranking / selection.

    TRENDING_VOLATILE → win-profile floor (55 default).
    TRENDING / SIDEWAYS → raised floor (discourage bad combo).
    Other → global adaptive/stress min if available.
    """
    r = str(regime or "UNKNOWN").upper()
    if not consensus_regime_gate_enabled():
        try:
            from core.intelligence.consensus_adaptive_gate import effective_consensus_min_score

            return effective_consensus_min_score()
        except Exception:
            return _base_min_score()

    if is_consensus_preferred_regime(r):
        floor = _preferred_min_score()
    elif r in restrict_fallback_regimes():
        floor = _base_min_score() + _restricted_boost()
    else:
        floor = _base_min_score()

    try:
        from core.intelligence.consensus_adaptive_gate import effective_consensus_min_score

        return max(floor, effective_consensus_min_score())
    except Exception:
        return floor


def effective_consensus_fallback_min_score_for_regime(regime: str) -> float:
    if is_consensus_fallback_blocked(regime):
        return 999.0
    if is_consensus_preferred_regime(regime):
        return float(getattr(config, "CONSENSUS_FALLBACK_MIN_SCORE", 55.0) or 55.0)
    return effective_consensus_min_score_for_regime(regime)


def preferred_top_n_bonus() -> int:
    if not consensus_regime_gate_enabled():
        return 0
    return max(0, int(getattr(config, "CONSENSUS_PREFERRED_TOP_N_BONUS", 1) or 0))


def log_consensus_regime_skip(pair: str, regime: str, *, route: str) -> None:
    log.info(
        "[%s] SKIP CONSENSUS fallback | regime=%s route=%s (CONSENSUS_REGIME_GATE)",
        pair,
        regime,
        route,
    )
