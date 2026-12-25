"""
Trend conviction — probabilistic score + size modifiers only.

Indicators must NOT hard-veto. Only catastrophic runtime checks may block.
Final live authority: final_live_score vs threshold (see live_score_gate).
"""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)

_TREND_POLICIES = ("MOMENTUM_HUNTER", "BREAKOUT_HUNTER")
_DISABLED_IN_TREND_MODE = frozenset(
    {"CONSERVATIVE", "BALANCED", "MEAN_REVERSION", "ADAPTIVE_ML"}
)
SIZE_FLOOR = 0.25


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def trend_follower_mode_enabled() -> bool:
    return bool(getattr(config, "STRATEGY_TREND_FOLLOWER_MODE", False))


def active_shadow_policies() -> tuple[str, ...]:
    if not trend_follower_mode_enabled():
        from core.ml.shadow_policy_manager import POLICY_IDS

        return tuple(POLICY_IDS)
    # Staged multi-policy: enable more policies for shadow learning
    if bool(getattr(config, "STRATEGY_STAGED_MULTI_POLICY", False)):
        staged = getattr(config, "STRATEGY_STAGED_SHADOW_POLICIES", None)
        if isinstance(staged, (list, tuple)) and staged:
            return tuple(str(p) for p in staged)
    raw = getattr(config, "STRATEGY_ACTIVE_SHADOW_POLICIES", None)
    if isinstance(raw, (list, tuple)) and raw:
        return tuple(str(p) for p in raw)
    return _TREND_POLICIES


def policy_is_active(policy_id: str) -> bool:
    """Routing only — inactive policies are skipped, not hard-vetoed."""
    pid = str(policy_id or "")
    if not trend_follower_mode_enabled():
        return True
    # Staged multi-policy overrides the disabled set
    if bool(getattr(config, "STRATEGY_STAGED_MULTI_POLICY", False)):
        return pid in active_shadow_policies()
    if pid in _DISABLED_IN_TREND_MODE:
        return False
    return pid in active_shadow_policies()


def micro_entries_disabled() -> bool:
    return trend_follower_mode_enabled() and bool(
        getattr(config, "STRATEGY_DISABLE_MICRO_ENTRIES", True)
    )


def is_catastrophic(
    *,
    trap: float = 0.0,
    spread_pct: float = 0.0,
    liquidity_score: float = 0.5,
    mq_score: float = 0.5,
    hard_veto: bool = False,
) -> tuple[bool, str]:
    """Only true hard blocks allowed for indicators layer."""
    if hard_veto:
        return True, "hard_veto"
    cat_trap = float(getattr(config, "GOVERNANCE_CATASTROPHIC_TRAP", 0.85) or 0.85)
    cat_spread = float(getattr(config, "GOVERNANCE_CATASTROPHIC_SPREAD_PCT", 1.5) or 1.5)
    cat_liq = float(getattr(config, "GOVERNANCE_CATASTROPHIC_LIQ_MIN", 0.12) or 0.12)
    cat_mq = float(getattr(config, "GOVERNANCE_CATASTROPHIC_QUALITY_MIN", 0.18) or 0.18)
    if trap >= cat_trap:
        return True, "catastrophic_trap"
    if spread_pct >= cat_spread:
        return True, "catastrophic_spread"
    if liquidity_score > 0 and liquidity_score < cat_liq:
        return True, "catastrophic_liquidity"
    if mq_score > 0 and mq_score < cat_mq:
        return True, "catastrophic_mq"
    return False, ""


def compute_trend_conviction_score(
    *,
    pair: str = "",
    policy_id: str = "",
    regime: str = "",
    btc_bias: str = "neutral",
    confidence: float = 0.0,
    confidence_tier: str = "",
    mq_score: float = 0.0,
    continuation_score: float = 0.0,
    liquidity_score: float = 0.0,
    spread_pct: float = 0.0,
    trap: float = 0.0,
    micro_entry: bool = False,
    hard_veto: bool = False,
    path: str = "shadow",
) -> dict[str, Any]:
    """
    Probabilistic conviction — score deltas and size_mult only.
    ``pass`` is True unless catastrophic; ``hard_block`` is the only veto flag.
    """
    cont = _f(continuation_score)
    if cont > 1.0:
        cont = min(1.0, cont / 100.0)
    mq = _f(mq_score)
    conf = _f(confidence)
    liq = _f(liquidity_score, 0.5)

    score_delta = 0.0
    size_mult = 1.0
    modifiers: dict[str, float] = {}

    # Base opportunity score (~0–6)
    base = conf * 2.0 + mq * 2.0 + cont * 1.2 + liq * 0.5
    score_delta += base

    # BTC — modifiers only (neutral does NOT veto)
    b = str(btc_bias or "neutral").lower()
    if b in ("bullish", "bull"):
        score_delta += float(getattr(config, "STRATEGY_BTC_BULLISH_SCORE_BONUS", 0.5) or 0.5)
        modifiers["btc"] = 1.0
    elif b in ("bearish", "bear"):
        score_delta += float(getattr(config, "STRATEGY_BTC_BEARISH_SCORE_PENALTY", -1.0) or -1.0)
        size_mult *= float(getattr(config, "STRATEGY_BTC_BEARISH_SIZE_MULT", 0.5) or 0.5)
        modifiers["btc"] = 0.5
    else:
        modifiers["btc"] = 1.0

    # Regime — soft bonus/penalty
    r = str(regime or "").upper()
    if "TREND" in r:
        score_delta += 0.25
        modifiers["regime"] = 1.0
    elif "CHOP" in r or "LOW_PART" in r:
        score_delta -= 0.35
        size_mult *= 0.75
        modifiers["regime"] = 0.75
    else:
        modifiers["regime"] = 0.9

    # MQ — bonus/penalty, not floor veto
    if mq >= 0.72:
        score_delta += 0.35
    elif mq >= 0.55:
        score_delta += 0.05
    elif mq < 0.40:
        score_delta -= 0.45
        size_mult *= 0.80
    else:
        score_delta -= 0.15

    # Continuation — soft
    if cont >= 0.60:
        score_delta += 0.20
    elif cont < 0.40:
        score_delta -= 0.30
        size_mult *= 0.85

    # Confidence tier — size only
    tier = str(confidence_tier or "?").upper()
    if tier in ("A", "HIGH", "STRONG"):
        score_delta += 0.15
    elif tier in ("B", "BORDERLINE_C"):
        size_mult *= 0.88
    elif tier in ("C", "D", "WEAK", "MICRO"):
        size_mult *= 0.72

    if micro_entry and micro_entries_disabled():
        size_mult *= 0.70
        modifiers["micro"] = 0.70

    if trap > 0.55:
        score_delta -= (trap - 0.55) * 1.5
        size_mult *= max(0.5, 1.0 - (trap - 0.55))

    if spread_pct > 0.85:
        size_mult *= 0.85

    cat, cat_reason = is_catastrophic(
        trap=trap,
        spread_pct=spread_pct,
        liquidity_score=liq,
        mq_score=mq,
        hard_veto=hard_veto,
    )

    size_mult = max(SIZE_FLOOR, min(1.0, size_mult))
    final_score = round(max(0.0, score_delta), 4)

    out: dict[str, Any] = {
        "conviction_score": final_score,
        "trend_conviction_score": final_score,
        "score_delta": final_score,
        "size_mult_modifier": round(size_mult, 4),
        "modifiers": modifiers,
        "soft_notes": [],
        "pass": not cat,
        "hard_block": cat,
        "hard_block_reason": cat_reason,
        "catastrophic": cat,
        "trend_follower_mode": trend_follower_mode_enabled(),
        "path": path,
        "policy_active": policy_is_active(policy_id) if policy_id else True,
    }
    if bool(getattr(config, "STRATEGY_CONVICTION_TRACE", True)) and not cat:
        log.debug(
            "[TREND_CONVICTION_SCORE] pair=%s policy=%s score=%.2f size_mult=%.2f "
            "btc=%s regime=%s mq=%.2f conf=%.2f",
            pair or "-",
            policy_id or "-",
            final_score,
            size_mult,
            btc_bias,
            regime,
            mq,
            conf,
        )
    return out


def evaluate_trend_conviction(**kwargs: Any) -> dict[str, Any]:
    """Backward-compatible alias — never fails on btc_not_aligned / mq_below_floor."""
    return compute_trend_conviction_score(**kwargs)


def conviction_from_snap(
    snap: dict[str, Any],
    *,
    policy_id: str = "",
    mq_score: float = 0.0,
    conf_block: dict[str, Any] | None = None,
) -> dict[str, Any]:
    pre = snap.get("predictive_pre") if isinstance(snap.get("predictive_pre"), dict) else {}
    dt = snap.get("decision_trace") if isinstance(snap.get("decision_trace"), dict) else {}
    sm = snap.get("shadow_mce") if isinstance(snap.get("shadow_mce"), dict) else {}
    cb = conf_block if isinstance(conf_block, dict) else {}
    cont = _f(
        sm.get("shadow_continuation_score"),
        _f(sm.get("continuation_score"), _f(snap.get("continuation_score"))),
    )
    return compute_trend_conviction_score(
        pair=str(snap.get("pair") or ""),
        policy_id=policy_id,
        regime=str(snap.get("regime") or dt.get("regime") or ""),
        btc_bias=str(snap.get("btc_bias") or "neutral"),
        confidence=_f(
            cb.get("execution_confidence"),
            _f(snap.get("shadow_execution_confidence"), _f(pre.get("predictive_confidence"))),
        ),
        confidence_tier=str(cb.get("execution_tier") or snap.get("shadow_execution_tier") or ""),
        mq_score=_f(mq_score, _f(dt.get("market_quality_score"))),
        continuation_score=cont,
        liquidity_score=_f(pre.get("liquidity_score"), _f(pre.get("execution_quality_prediction"), 0.5)),
        spread_pct=_f(snap.get("spread_pct")),
        trap=_f(pre.get("trap_probability"), _f(dt.get("trap_probability"))),
        micro_entry=bool(cb.get("micro_entry") or snap.get("shadow_micro_entry")),
        hard_veto=bool(pre.get("hard_veto")),
        path="shadow",
    )


def conviction_from_trace(trace: dict[str, Any]) -> dict[str, Any]:
    return compute_trend_conviction_score(
        pair=str(trace.get("pair") or ""),
        policy_id=str(trace.get("policy_id") or ""),
        regime=str(trace.get("regime") or ""),
        btc_bias=str(trace.get("btc_bias") or "neutral"),
        confidence=_f(trace.get("execution_confidence")),
        confidence_tier=str(trace.get("execution_tier") or ""),
        mq_score=_f(trace.get("market_quality_score")),
        continuation_score=_f(trace.get("continuation_score")),
        liquidity_score=_f(trace.get("liquidity_score"), 0.5),
        spread_pct=_f(trace.get("spread_pct")),
        trap=_f(trace.get("trap_probability")),
        micro_entry=bool(trace.get("shadow_micro_entry")),
        path=str(trace.get("path") or "shadow"),
    )


def apply_conviction_to_size(base_size: float, conviction: dict[str, Any] | None) -> float:
    """Apply modifier with global soft floor."""
    floor = float(getattr(config, "EXECUTION_SOFT_SIZE_FLOOR", 0.25) or 0.25)
    mult = _f((conviction or {}).get("size_mult_modifier"), 1.0)
    if (conviction or {}).get("hard_block"):
        return 0.0
    return max(floor, min(1.0, _f(base_size, 1.0) * mult))
