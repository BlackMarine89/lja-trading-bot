"""
Live entry score gate — production capital protection only.

Shadow exploration is never blocked by this module.
Live positions require final_live_score strictly above threshold (default 4.00).
"""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def live_score_gate_enabled() -> bool:
    return bool(getattr(config, "LIVE_SCORE_GATE_ENABLED", True))


def _regime_threshold(regime: str) -> float:
    base = float(getattr(config, "LIVE_MIN_ENTRY_SCORE", 4.00) or 4.00)
    if not bool(getattr(config, "LIVE_SCORE_ADAPTIVE_THRESHOLDS", True)):
        return base
    r = str(regime or "").upper()
    if "CHAOT" in r or ("CHOP" in r and "TREND" not in r):
        return float(getattr(config, "LIVE_SCORE_THRESHOLD_CHAOTIC", 4.50) or 4.50)
    if "VOLAT" in r or "TRENDING_VOL" in r:
        return float(getattr(config, "LIVE_SCORE_THRESHOLD_TRENDING_VOLATILE", 4.20) or 4.20)
    if "TREND" in r and "VOL" not in r:
        return float(getattr(config, "LIVE_SCORE_THRESHOLD_TRENDING", 3.80) or 3.80)
    return base


_BULLISH_CHOPPY_REGIMES = frozenset({"SIDEWAYS", "TRENDING_VOLATILE"})


def _bullish_choppy_threshold_delta(btc_bias: str, regime: str) -> tuple[float, str]:
    """Raise live score threshold when btc_bias is bullish in weak choppy regimes.

    Bearish path is unchanged (positive edge in audit). Threshold penalty only.
    """
    if not bool(getattr(config, "BULLISH_CHOPPY_REGIME_GUARD_ENABLED", True)):
        return 0.0, ""
    b = str(btc_bias or "neutral").lower()
    if b not in ("bullish", "bull"):
        return 0.0, ""
    r = str(regime or "").upper().strip()
    if r not in _BULLISH_CHOPPY_REGIMES:
        return 0.0, ""
    penalty = float(getattr(config, "BULLISH_CHOPPY_SCORE_PENALTY", 1.5) or 1.5)
    if penalty <= 0:
        return 0.0, ""
    return penalty, r.lower()


def _apply_threshold_escalation(
    result: dict[str, Any],
    *,
    pair: str,
    extra_delta: float,
    reason_tag: str,
    detail: str = "",
) -> None:
    if extra_delta <= 0:
        return
    _apply_threshold_adjust(
        result,
        pair=pair,
        delta=extra_delta,
        reason_tag=reason_tag,
        detail=detail,
    )


def _apply_threshold_adjust(
    result: dict[str, Any],
    *,
    pair: str,
    delta: float,
    reason_tag: str,
    detail: str = "",
) -> None:
    """Raise or lower live score threshold (delta may be negative in aggressive sessions)."""
    if abs(delta) < 1e-9:
        return
    base_thresh = _f(result.get("live_score_threshold"))
    max_thresh = float(getattr(config, "LIVE_SCORE_STREAK_THRESHOLD_MAX", 5.50) or 5.50)
    floor = float(getattr(config, "WIB_SESSION_SCORE_THRESHOLD_FLOOR", 3.20) or 3.20)
    adjusted = round(max(floor, min(max_thresh, base_thresh + delta)), 2)
    if adjusted == base_thresh:
        return
    result["live_score_threshold"] = adjusted
    result[f"live_score_{reason_tag}_delta"] = round(delta, 2)
    result["live_score_pass"] = result["final_live_score"] + 1e-6 >= adjusted
    log.info(
        "[REGIME_GUARD] pair=%s reason=%s threshold_base=%.2f delta=%+.2f "
        "threshold_adjusted=%.2f score=%.2f pass=%s %s",
        pair,
        reason_tag,
        base_thresh,
        delta,
        adjusted,
        result["final_live_score"],
        result["live_score_pass"],
        detail,
    )


def _streak_threshold_delta(consecutive_losses: float) -> float:
    """
    Graduated threshold escalation for live entry based on loss streak.

    This is a REGULATOR, not a kill switch:
    - streak < MAX_CONSECUTIVE_LOSSES  : no delta (normal threshold)
    - streak >= MAX_CONSECUTIVE_LOSSES : +0.30 (need a stronger setup)
    - streak >= MAX_CONSECUTIVE_LOSSES*2: +0.55 (similar to CHAOTIC regime)
    - streak >= MAX_CONSECUTIVE_LOSSES*3: +0.80 (high conviction only)

    Total threshold is capped at LIVE_SCORE_STREAK_THRESHOLD_MAX (default 5.50).
    This compresses entries without creating a hard freeze.
    """
    if not bool(getattr(config, "LIVE_SCORE_STREAK_GATE_ENABLED", True)):
        return 0.0
    streak = float(consecutive_losses or 0)
    max_cl = float(getattr(config, "MAX_CONSECUTIVE_LOSSES", 4) or 4)
    if streak < max_cl:
        return 0.0
    if streak >= max_cl * 3:
        return float(getattr(config, "LIVE_SCORE_STREAK_DELTA_SEVERE", 0.80) or 0.80)
    if streak >= max_cl * 2:
        return float(getattr(config, "LIVE_SCORE_STREAK_DELTA_HIGH", 0.55) or 0.55)
    return float(getattr(config, "LIVE_SCORE_STREAK_DELTA_MODERATE", 0.30) or 0.30)


def _btc_alignment(btc_bias: str) -> float:
    """Scoring input only — neutral does not veto (no hard block)."""
    b = str(btc_bias or "neutral").lower()
    if b in ("bullish", "bull"):
        return 1.0
    if b in ("strong_neutral", "neutral"):
        return 0.85
    return 0.40


def _regime_alignment(regime: str) -> float:
    r = str(regime or "").upper()
    if "TREND" in r and "VOL" not in r:
        return 0.90
    if "BREAKOUT" in r or "BULL" in r:
        return 0.85
    if "VOLAT" in r or "CHOP" in r:
        return 0.40
    if "LOW_PART" in r or "COLLAPS" in r:
        return 0.15
    return 0.55


def _volatility_quality(trace: dict[str, Any], post_pred: dict[str, Any]) -> float:
    spread_raw = _f(trace.get("spread_at_entry") or post_pred.get("spread_pct"), 0.0)
    spread = spread_raw / 100.0 if spread_raw > 0.05 else spread_raw
    if spread <= 0:
        comps = trace.get("components") or {}
        spread = _f(comps.get("spread_risk"), 0.0)
        if spread > 0.05:
            spread /= 100.0
    atr_pct = _f(trace.get("atr_pct") or post_pred.get("atr_pct"), 0.0)
    if atr_pct > 1.0:
        atr_pct /= 100.0
    regime = str(trace.get("regime") or post_pred.get("regime") or "").upper()

    if spread > 0:
        q = 1.0 - _clamp(spread / 0.008, 0.0, 1.0)
    elif atr_pct > 0:
        # Use ATR when spread missing — moderate vol scores higher than blowoff.
        q = 1.0 - _clamp((atr_pct - 0.006) / 0.040, 0.0, 1.0)
        q = max(0.35, q)
    else:
        liq = _f(post_pred.get("liquidity_score"), _f(trace.get("execution_quality"), 0.5))
        q = _clamp(0.45 + liq * 0.35)

    if "VOLAT" in regime or "HIGH_VOL" in regime:
        q *= 0.75
    return _clamp(q)


def _continuation_component(trace: dict[str, Any]) -> float:
    snap = trace.get("structure_snapshot") or {}
    mce = snap.get("mce") if isinstance(snap.get("mce"), dict) else {}
    cex = snap.get("cex") if isinstance(snap.get("cex"), dict) else {}
    raw = _f(
        mce.get("continuation_score"),
        _f(mce.get("trend_alignment"), _f(cex.get("continuation_score"), 0.5)),
    )
    if raw > 1.0:
        raw = _clamp(raw / 100.0) if raw <= 100 else _clamp(raw)
    if mce.get("continuation_allow") or mce.get("momentum_state") in (
        "HEALTHY_RUNNER",
        "EARLY_CONTINUATION",
    ):
        raw = max(raw, 0.55)
    return _clamp(raw)


def _policy_score(trace: dict[str, Any], engine: Any | None) -> tuple[float, str]:
    """Policy ranking confidence + trade grade; returns (score, label)."""
    label = str(trace.get("trade_grade") or "UNKNOWN")
    score = 0.45
    grade = label.upper()
    if grade in ("STRONG", "A", "HIGH"):
        score = 0.88
    elif grade in ("MEDIUM", "B", "BORDERLINE_C"):
        score = 0.68
    elif grade in ("SPECULATIVE", "C"):
        score = 0.52
    elif grade in ("WEAK", "D", "REJECT"):
        score = 0.28

    policy_label = label
    if engine is not None:
        try:
            from core.ml.shadow_lab import get_last_shadow_lab_payload

            rankings = list(get_last_shadow_lab_payload().get("policy_rankings") or [])
            if rankings:
                top = rankings[0]
                policy_label = str(top.get("policy_id") or label)
                rank_conf = _f(top.get("ranking_confidence"), 0.25)
                exp = _f(top.get("expectancy"))
                rank_score = _clamp(_f(top.get("rank_score")) / 2.0)
                score = max(score, min(1.0, 0.5 * rank_conf + 0.3 * rank_score + max(0.0, exp * 3)))
        except Exception:
            pass

    edge = _f(trace.get("final_edge_score"))
    if edge > 0:
        score = max(score, _clamp(edge))
    return _clamp(score), policy_label


def _score_weights() -> dict[str, float]:
    return {
        "mq_score": float(getattr(config, "LIVE_SCORE_W_MQ", 2.0) or 2.0),
        "confidence": float(getattr(config, "LIVE_SCORE_W_CONF", 2.0) or 2.0),
        "continuation": float(getattr(config, "LIVE_SCORE_W_CONT", 1.0) or 1.0),
        "policy": float(getattr(config, "LIVE_SCORE_W_POLICY", 1.0) or 1.0),
        "btc": float(getattr(config, "LIVE_SCORE_W_BTC", 0.5) or 0.5),
        "liquidity": float(getattr(config, "LIVE_SCORE_W_LIQ", 0.5) or 0.5),
        "regime_align": float(getattr(config, "LIVE_SCORE_W_REGIME", 0.5) or 0.5),
        "volatility": float(getattr(config, "LIVE_SCORE_W_VOL", 0.5) or 0.5),
    }


def compute_live_entry_score(
    trace: dict[str, Any],
    *,
    post_pred: dict[str, Any] | None = None,
    regime: str = "",
    btc_bias: str = "neutral",
    engine: Any | None = None,
) -> dict[str, Any]:
    """
    Unified live conviction score on ~0–7 scale (typical strong setup ≈ 4.2–5.5).
    """
    pre = post_pred if isinstance(post_pred, dict) else {}
    rg = str(regime or trace.get("regime") or pre.get("regime") or "UNKNOWN")
    btc = str(btc_bias or trace.get("_btc_bias") or "neutral")

    from core.ml.governance_engine import compute_market_quality_score

    cont_pass = _continuation_component(trace) >= 0.50
    mq = compute_market_quality_score(
        predictive_allow=bool(pre.get("allow_entry", True)),
        predictive_conf=_f(trace.get("predictive_confidence"), _f(pre.get("predictive_confidence"))),
        policy_pass=_f(trace.get("final_edge_score")) >= _f(trace.get("required_edge"), 0.45),
        continuation_pass=cont_pass,
        continuation_score=_continuation_component(trace),
        regime=rg,
        btc_bias=btc,
        trap=_f(trace.get("trap_probability"), _f(pre.get("trap_probability"))),
        exec_q=_f(trace.get("execution_quality"), _f(pre.get("execution_quality_prediction"))),
        liquidity_score=_f(pre.get("liquidity_score"), _f(trace.get("execution_quality"))),
        confidence=_f(trace.get("execution_confidence"), _f(trace.get("calibrated_confidence"))),
        confidence_tier=str(trace.get("execution_tier") or ""),
    )
    mq_score = _f(mq.get("market_quality_score"))

    confidence = _f(
        trace.get("execution_confidence"),
        _f(trace.get("calibrated_confidence"), _f(trace.get("predictive_confidence"))),
    )
    continuation = _continuation_component(trace)
    policy_score, policy_label = _policy_score(trace, engine)
    btc_align = _btc_alignment(btc)
    liq = _f(pre.get("liquidity_score"), _f(trace.get("execution_quality"), 0.5))
    regime_align = _regime_alignment(rg)
    vol_q = _volatility_quality(trace, pre)

    trend_bonus = 0.0
    try:
        from core.ml.trend_conviction_filter import compute_trend_conviction_score

        conv = compute_trend_conviction_score(
            pair=str(trace.get("pair") or ""),
            policy_id=str(trace.get("trade_grade") or "LIVE"),
            regime=rg,
            btc_bias=btc,
            confidence=confidence,
            confidence_tier=str(trace.get("execution_tier") or ""),
            mq_score=mq_score,
            continuation_score=continuation,
            liquidity_score=liq,
            spread_pct=_f(trace.get("spread_at_entry") or pre.get("spread_pct")),
            trap=_f(trace.get("trap_probability"), _f(pre.get("trap_probability"))),
            path="live",
        )
        trend_bonus = _f(conv.get("score_delta")) * 0.15
        b = str(btc or "neutral").lower()
        if b in ("bullish", "bull"):
            trend_bonus += float(getattr(config, "STRATEGY_BTC_BULLISH_SCORE_BONUS", 0.5) or 0.5)
        elif b in ("bearish", "bear"):
            trend_bonus += float(getattr(config, "STRATEGY_BTC_BEARISH_SCORE_PENALTY", -1.0) or -1.0)
    except Exception:
        pass

    shadow_bonus = 0.0
    shadow_meta: dict[str, Any] = {}
    pair_key = str(trace.get("pair") or "")
    try:
        from core.ops.phase1_validation import shadow_influences_live

        _shadow_ok = shadow_influences_live()
    except Exception:
        _shadow_ok = float(getattr(config, "SHADOW_LIVE_INFLUENCE_MULT", 0) or 0) > 0
    if pair_key and _shadow_ok and bool(getattr(config, "SHADOW_LIVE_REC_ENABLED", True)):
        try:
            from core.ml.shadow_live_recommendations import compute_shadow_live_score_bonus

            shadow_bonus, shadow_meta = compute_shadow_live_score_bonus(pair_key)
        except Exception:
            pass

    w = _score_weights()
    breakdown = {
        "mq_score": round(mq_score * w["mq_score"], 4),
        "confidence": round(confidence * w["confidence"], 4),
        "continuation": round(continuation * w["continuation"], 4),
        "policy": round(policy_score * w["policy"], 4),
        "btc_alignment": round(btc_align * w["btc"], 4),
        "liquidity": round(liq * w["liquidity"], 4),
        "regime_alignment": round(regime_align * w["regime_align"], 4),
        "volatility_quality": round(vol_q * w["volatility"], 4),
        "trend_conviction": round(trend_bonus, 4),
        "shadow_experience": round(shadow_bonus, 4),
    }
    final = round(sum(breakdown.values()), 4)
    if shadow_bonus > 0:
        trace["shadow_live_score_bonus"] = shadow_bonus
        trace["shadow_live_score_meta"] = shadow_meta
    threshold = _regime_threshold(rg)
    passed = final + 1e-6 >= threshold

    soft_hints: list[str] = []
    if mq_score < 0.55:
        soft_hints.append("mq_soft")
    if confidence < 0.55:
        soft_hints.append("conf_soft")
    if continuation < 0.45:
        soft_hints.append("cont_soft")

    return {
        "final_live_score": final,
        "live_score_threshold": threshold,
        "live_score_pass": passed,
        "live_score_breakdown": breakdown,
        "live_score_weights": w,
        "live_score_components": {
            "mq_score": round(mq_score, 4),
            "confidence": round(confidence, 4),
            "continuation_score": round(continuation, 4),
            "policy_score": round(policy_score, 4),
            "btc_alignment": round(btc_align, 4),
            "liquidity_score": round(liq, 4),
            "regime_alignment": round(regime_align, 4),
            "volatility_quality": round(vol_q, 4),
        },
        "live_score_policy": policy_label,
        "live_score_soft_hints": soft_hints,
        "live_score_fail_reasons": soft_hints,
        "market_quality_band": mq.get("market_quality_band"),
    }


def log_live_score_gate(
    *,
    pair: str,
    policy: str,
    final_live_score: float,
    threshold: float,
    passed: bool,
    breakdown: dict[str, float] | None = None,
    fail_reasons: list[str] | None = None,
) -> None:
    decision = "ALLOW" if passed else "BLOCK"
    log.info(
        "[LIVE_SCORE_GATE] pair=%s policy=%s final_live_score=%.2f threshold=%.2f decision=%s "
        "fail_reasons=%s breakdown=%s",
        pair,
        policy or "-",
        final_live_score,
        threshold,
        decision,
        ",".join(fail_reasons or []) or "-",
        breakdown or {},
    )


def apply_live_entry_score_gate(
    trace: dict[str, Any],
    *,
    engine: Any,
    post_pred: dict[str, Any] | None = None,
    regime: str = "",
    btc_bias: str = "neutral",
    consecutive_losses: float = 0.0,
) -> dict[str, Any]:
    """
    Apply live-only score gate to decision trace. No-op for paper/shadow paths.

    consecutive_losses: current loss streak from risk.state — used to escalate
    the threshold gradually (REGULATOR, not kill switch).
    """
    if str(getattr(engine, "mode", "") or "").lower() != "live":
        trace["live_score_gate"] = {"skipped": True, "reason": "not_live_mode"}
        return trace
    if not live_score_gate_enabled():
        trace["live_score_gate"] = {"skipped": True, "reason": "gate_disabled"}
        return trace

    if _f(trace.get("final_mq_score")) <= 0:
        try:
            from core.ml.pipeline_context import enrich_decision_trace_for_live

            trace = enrich_decision_trace_for_live(
                trace, post_pred=post_pred, btc_bias=btc_bias
            )
        except Exception:
            pass

    result = compute_live_entry_score(
        trace,
        post_pred=post_pred,
        regime=regime,
        btc_bias=btc_bias,
        engine=engine,
    )
    if _f(trace.get("final_mq_score")) > 0:
        mq_direct = _f(trace["final_mq_score"])
        result["live_score_components"] = dict(result.get("live_score_components") or {})
        result["live_score_components"]["mq_score"] = mq_direct
        w_mq = _score_weights()["mq_score"]
        breakdown = dict(result.get("live_score_breakdown") or {})
        breakdown["mq_score"] = round(mq_direct * w_mq, 4)
        result["live_score_breakdown"] = breakdown
        result["final_live_score"] = round(sum(breakdown.values()), 4)
        result["live_score_pass"] = (
            result["final_live_score"] + 1e-6 >= result["live_score_threshold"]
        )

    pair_key = str(trace.get("pair") or "")

    # Bullish + choppy/volatile regimes: historically weak WR — raise threshold.
    regime_for_guard = str(regime or trace.get("regime") or "")
    chop_delta, chop_tag = _bullish_choppy_threshold_delta(btc_bias, regime_for_guard)
    if chop_delta > 0:
        _apply_threshold_escalation(
            result,
            pair=pair_key,
            extra_delta=chop_delta,
            reason_tag="bullish_choppy",
            detail=f"btc_bias={btc_bias} regime={regime_for_guard}",
        )

    # Apply streak-aware threshold escalation (graduated regulator, not a kill switch).
    streak_delta = _streak_threshold_delta(consecutive_losses)
    if streak_delta > 0.0:
        base_thresh = _f(result.get("live_score_threshold"))
        _apply_threshold_escalation(
            result,
            pair=pair_key,
            extra_delta=streak_delta,
            reason_tag="streak",
            detail=f"streak={int(consecutive_losses)}",
        )
        result["live_score_consecutive_losses"] = int(consecutive_losses)

    try:
        from core.ops.wib_trading_session import entry_score_threshold_delta

        sess_delta, sess_detail = entry_score_threshold_delta()
        if abs(sess_delta) > 1e-9:
            _apply_threshold_adjust(
                result,
                pair=pair_key,
                delta=sess_delta,
                reason_tag="wib_session",
                detail=str(sess_detail.get("mode", "")),
            )
            result["live_score_session"] = sess_detail
    except Exception:
        log.debug("[LIVE_SCORE_GATE] wib session adjust skipped", exc_info=True)

    try:
        from core.intelligence.adaptive_pair_entry_profile import get_pair_entry_profile

        prof = get_pair_entry_profile(pair_key)
        pair_delta = _f(prof.get("live_score_threshold_delta"))
        if abs(pair_delta) > 1e-9:
            _apply_threshold_adjust(
                result,
                pair=pair_key,
                delta=pair_delta,
                reason_tag="pair_profile",
                detail=f"tier={prof.get('tier')} wr={prof.get('wr')}",
            )
            result["adaptive_pair_entry_profile"] = prof
    except Exception:
        log.debug("[LIVE_SCORE_GATE] pair profile adjust skipped", exc_info=True)

    trace["live_score_gate"] = result
    trace["final_live_score"] = result["final_live_score"]
    trace["live_score_threshold"] = result["live_score_threshold"]
    trace["final_live_score_threshold"] = result["live_score_threshold"]
    trace["market_quality_score"] = _f(
        trace.get("final_mq_score"),
        _f(result.get("live_score_components", {}).get("mq_score")),
    )
    trace["market_quality_band"] = trace.get("final_mq_band") or result.get("market_quality_band")

    log_live_score_gate(
        pair=str(trace.get("pair") or ""),
        policy=str(result.get("live_score_policy") or trace.get("trade_grade") or ""),
        final_live_score=result["final_live_score"],
        threshold=result["live_score_threshold"],
        passed=result["live_score_pass"],
        breakdown=result.get("live_score_breakdown"),
        fail_reasons=result.get("live_score_fail_reasons"),
    )

    tier = str(trace.get("execution_tier") or "").upper()
    try:
        from core.ml.live_bridge import _allowed_live_tiers

        allowed = _allowed_live_tiers()
    except Exception:
        allowed = frozenset({"A", "B", "C"})
    tier_ok = tier in allowed or (
        not tier and result["live_score_pass"]
    )

    if result["live_score_pass"] and tier_ok:
        trace["live_allow"] = True
        trace["execution_allowed"] = True
        trace["reject_reason"] = ""
        trace["reject_layer"] = ""
        try:
            from core.ml.live_bridge import log_live_bridge

            log_live_bridge(
                pair=str(trace.get("pair") or ""),
                shadow_candidate=True,
                live_conversion=True,
                score=result["final_live_score"],
                threshold=result["live_score_threshold"],
                tier=tier,
                reason="live_score_gate_pass",
            )
        except Exception:
            pass
    elif not result["live_score_pass"]:
        try:
            from core.intelligence.consensus_engine import consensus_mode_enabled

            cs = _f(trace.get("consensus_score"))
            override_min = float(
                getattr(config, "CONSENSUS_LIVE_SCORE_OVERRIDE", 68.0) or 68.0
            )
            if consensus_mode_enabled() and cs >= override_min:
                result["live_score_pass"] = True
                trace["live_score_consensus_override"] = True
                trace["execution_allowed"] = True
                trace["live_allow"] = True
                trace["reject_reason"] = ""
                trace["reject_layer"] = ""
                log.info(
                    "[LIVE_SCORE_CONSENSUS] pair=%s consensus=%.1f overrides live_score=%.2f",
                    trace.get("pair"),
                    cs,
                    result["final_live_score"],
                )
                return trace
        except Exception:
            pass
        trace["execution_allowed"] = False
        trace["live_allow"] = False
        trace["reject_reason"] = "LIVE_SCORE_BELOW_THRESHOLD"
        trace["reject_layer"] = "live_score_gate"
        trace["dominant_reject"] = "live_score_gate"
        trace["live_score_block_detail"] = (
            f"score={result['final_live_score']:.2f} need>{result['live_score_threshold']:.2f} "
            f"reasons={','.join(result.get('live_score_fail_reasons') or []) or 'composite_low'}"
        )
    elif not tier_ok:
        trace["live_allow"] = False
        trace["execution_allowed"] = False
        trace["reject_reason"] = f"LIVE_TIER_{tier or 'missing'}"
        trace["reject_layer"] = "live_score_gate"
    return trace


def audit_live_entry_score(
    trace: dict[str, Any],
    *,
    engine: Any,
    post_pred: dict[str, Any] | None = None,
    regime: str = "",
    btc_bias: str = "neutral",
    consecutive_losses: float = 0.0,
) -> dict[str, Any]:
    """
    Compute + log live score for every screened pair (audit trail).

    Does not mutate execution_allowed — use apply_live_entry_score_gate for gating.
    """
    if str(getattr(engine, "mode", "") or "").lower() != "live":
        return {}
    if not bool(getattr(config, "LIVE_SCORE_AUDIT_ALL_PAIRS", True)):
        return {}
    if not live_score_gate_enabled():
        return {}

    pair_key = str(trace.get("pair") or "")
    if _f(trace.get("final_mq_score")) <= 0:
        try:
            from core.ml.pipeline_context import enrich_decision_trace_for_live

            trace = enrich_decision_trace_for_live(
                trace, post_pred=post_pred, btc_bias=btc_bias
            )
        except Exception:
            pass

    result = compute_live_entry_score(
        trace,
        post_pred=post_pred,
        regime=regime or str(trace.get("regime") or ""),
        btc_bias=btc_bias,
        engine=engine,
    )
    if _f(trace.get("final_mq_score")) > 0:
        mq_direct = _f(trace["final_mq_score"])
        result["live_score_components"] = dict(result.get("live_score_components") or {})
        result["live_score_components"]["mq_score"] = mq_direct
        w_mq = _score_weights()["mq_score"]
        breakdown = dict(result.get("live_score_breakdown") or {})
        breakdown["mq_score"] = round(mq_direct * w_mq, 4)
        result["live_score_breakdown"] = breakdown
        result["final_live_score"] = round(sum(breakdown.values()), 4)
        result["live_score_pass"] = (
            result["final_live_score"] + 1e-6 >= result["live_score_threshold"]
        )

    regime_for_guard = str(regime or trace.get("regime") or "")
    chop_delta, _ = _bullish_choppy_threshold_delta(btc_bias, regime_for_guard)
    if chop_delta > 0:
        _apply_threshold_escalation(
            result,
            pair=pair_key,
            extra_delta=chop_delta,
            reason_tag="bullish_choppy",
            detail=f"btc_bias={btc_bias} regime={regime_for_guard}",
        )
    streak_delta = _streak_threshold_delta(consecutive_losses)
    if streak_delta > 0.0:
        _apply_threshold_escalation(
            result,
            pair=pair_key,
            extra_delta=streak_delta,
            reason_tag="streak",
            detail=f"streak={int(consecutive_losses)}",
        )

    trace["live_score_audit"] = result
    trace["final_live_score"] = result["final_live_score"]
    trace["live_score_threshold"] = result["live_score_threshold"]
    trace["final_live_score_threshold"] = result["live_score_threshold"]

    log_live_score_gate(
        pair=pair_key,
        policy=str(result.get("live_score_policy") or trace.get("trade_grade") or ""),
        final_live_score=result["final_live_score"],
        threshold=result["live_score_threshold"],
        passed=bool(result["live_score_pass"]),
        breakdown=result.get("live_score_breakdown"),
        fail_reasons=result.get("live_score_fail_reasons"),
    )
    return result
