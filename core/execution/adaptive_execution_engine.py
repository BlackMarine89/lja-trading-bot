"""
Adaptive probabilistic live execution — replaces binary threshold gating.

Computes execution_confidence ∈ [0,1], tiered sizing (A/B/C/D), and hard safety rejects.
BTC regime suppresses size; it does not globally block entries when adaptive mode is on.
"""

from __future__ import annotations

import logging
import math
from enum import Enum
from typing import Any

import config

log = logging.getLogger(__name__)


class ExecutionTier(str, Enum):
    A = "A"  # high confidence — full size
    B = "B"  # moderate — reduced
    C = "C"  # borderline — micro size
    D = "D"  # unsafe — reject


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _soft_factor(value: float, threshold: float, *, band: float = 0.12) -> float:
    """
    Gradual pass strength around threshold (not binary).

    At threshold+band → 1.0; at threshold-band → 0.0; linear between.
    """
    if band <= 0:
        return 1.0 if value >= threshold else 0.0
    lo = threshold - band
    if value >= threshold + band:
        return 1.0
    if value <= lo:
        return max(0.0, value / lo * 0.35) if lo > 0 else 0.0
    return _clamp((value - lo) / (2 * band))


def btc_size_multiplier(btc_bias: str) -> tuple[float, bool]:
    """
    BTC as sizing suppressor (live). Returns (mult, hard_block).

    hard_block is False when ADAPTIVE_EXECUTION_ENABLED (default).
    """
    bias = str(btc_bias or "neutral").lower()
    if bias == "bullish":
        mult = float(getattr(config, "BTC_SIZE_MULT_BULLISH", 1.0) or 1.0)
    elif bias == "bearish":
        mult = float(getattr(config, "BTC_SIZE_MULT_BEARISH", 0.62) or 0.62)
    else:
        mult = float(getattr(config, "BTC_SIZE_MULT_NEUTRAL", 0.88) or 0.88)
    hard = False
    if not bool(getattr(config, "ADAPTIVE_EXECUTION_ENABLED", True)):
        hard = bool(getattr(config, "BTC_BEARISH_BLOCKS_ENTRIES", False)) and bias == "bearish"
    return mult, hard


def size_mult_from_confidence(confidence: float, tier: ExecutionTier) -> float:
    """Continuous confidence → position size multiplier (tier caps)."""
    c = _clamp(confidence)
    micro = float(getattr(config, "EXEC_SIZE_MICRO", 0.18) or 0.18)
    if c > 0.75:
        base = float(getattr(config, "EXEC_SIZE_TIER_A", 1.0) or 1.0)
    elif c > 0.65:
        base = float(getattr(config, "EXEC_SIZE_TIER_B", 0.70) or 0.70)
    elif c > 0.55:
        base = float(getattr(config, "EXEC_SIZE_TIER_C", 0.40) or 0.40)
    elif c > float(getattr(config, "EXEC_CONF_HARD_REJECT", 0.48) or 0.48):
        base = micro
    else:
        base = 0.0
    if tier == ExecutionTier.D:
        return 0.0
    return base


def tier_from_confidence(confidence: float) -> ExecutionTier:
    a = float(getattr(config, "EXEC_CONF_TIER_A", 0.75) or 0.75)
    b = float(getattr(config, "EXEC_CONF_TIER_B", 0.65) or 0.65)
    c = float(getattr(config, "EXEC_CONF_TIER_C", 0.55) or 0.55)
    d = float(getattr(config, "EXEC_CONF_HARD_REJECT", 0.48) or 0.48)
    if confidence >= a:
        return ExecutionTier.A
    if confidence >= b:
        return ExecutionTier.B
    if confidence >= c:
        return ExecutionTier.C
    if confidence >= d:
        return ExecutionTier.C  # borderline band still tier C
    return ExecutionTier.D


def compute_execution_confidence(
    *,
    trace: dict[str, Any],
    post_pred: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Multi-factor execution confidence with soft penalties.

    Returns dict with execution_confidence, components, penalty breakdown.
    """
    pre = post_pred if isinstance(post_pred, dict) else trace.get("_predictive_pre") or {}
    snap = trace.get("structure_snapshot") if isinstance(trace.get("structure_snapshot"), dict) else {}
    mce = snap.get("mce") if isinstance(snap.get("mce"), dict) else {}
    cex = snap.get("cex") if isinstance(snap.get("cex"), dict) else {}

    cont = _f(mce.get("continuation_score"))
    cont_thr = float(getattr(config, "MCE_MIN_CONTINUATION_SCORE", 0.55) or 0.55)
    cont_soft_band = float(getattr(config, "ADAPTIVE_CONT_SOFT_BAND", 0.12) or 0.12)
    cont_factor = _soft_factor(cont, cont_thr, band=cont_soft_band)

    pred = _f(trace.get("predictive_confidence"), _f(pre.get("predictive_confidence")))
    cal = _f(trace.get("calibrated_confidence"), pred)
    exec_q = _f(trace.get("execution_quality"), _f(pre.get("execution_quality_prediction")))
    liq = _f(pre.get("liquidity_score"), exec_q)
    trap = _f(trace.get("trap_probability"), _f(pre.get("trap_probability")))
    trap_inv = _clamp(1.0 - trap)

    exp_q = _f(mce.get("expansion_quality"))
    pull_q = _f(mce.get("pullback_quality"))
    trend = _f(mce.get("trend_alignment"))
    euph = _f(mce.get("euphoria_risk"))
    state = str(mce.get("momentum_state") or trace.get("structure_state") or "").upper()

    structure = _f(trace.get("structure_score"))
    final_edge = _f(trace.get("final_edge_score"))

    # Weighted blend (Indonesia market — liquidity + continuation noise tolerant)
    raw = (
        0.22 * cont_factor
        + 0.18 * pred
        + 0.14 * cal
        + 0.14 * liq
        + 0.10 * exec_q
        + 0.08 * trap_inv
        + 0.06 * exp_q
        + 0.04 * pull_q
        + 0.04 * trend
    )
    if final_edge > 0:
        raw = 0.72 * raw + 0.28 * _clamp(final_edge)

    # Soft penalties (multiplicative, not instant kill)
    penalty_log: dict[str, float] = {}
    mult = 1.0

    if euph > 0.35:
        pen = min(0.22, (euph - 0.35) * float(getattr(config, "ADAPTIVE_EUPH_PENALTY_SLOPE", 0.35) or 0.35))
        mult *= 1.0 - pen
        penalty_log["euphoria"] = round(pen, 4)

    if state == "EUPHORIC":
        pen = float(getattr(config, "ADAPTIVE_EUPHORIC_STATE_PENALTY", 0.18) or 0.18)
        mult *= 1.0 - pen
        penalty_log["euphoric_state"] = pen
    elif state == "COLLAPSING":
        pen = float(getattr(config, "ADAPTIVE_COLLAPSING_STATE_PENALTY", 0.25) or 0.25)
        mult *= 1.0 - pen
        penalty_log["collapsing_state"] = pen

    exp_pen = abs(_f(mce.get("expansion_penalty")))
    if exp_pen > 0.02:
        pen = min(0.12, exp_pen * 2.0)
        mult *= 1.0 - pen
        penalty_log["expansion"] = round(pen, 4)

    if bool(cex.get("blocked")):
        pen = min(0.15, _f(cex.get("penalty"), 0.08))
        mult *= 1.0 - pen
        penalty_log["continuation_exhaustion"] = round(pen, 4)

    struct_pen = _f(trace.get("structure_penalty"))
    if struct_pen > 0.05:
        pen = min(0.10, struct_pen * 0.4)
        mult *= 1.0 - pen
        penalty_log["structure"] = round(pen, 4)

    btc_bias = str(trace.get("_btc_bias") or "neutral")
    btc_mult, btc_hard = btc_size_multiplier(btc_bias)
    if btc_bias == "bearish":
        sup = 1.0 - btc_mult
        penalty_log["btc_bearish_suppression"] = round(sup, 4)
        log.info(
            "[BTC_SUPPRESSION] pair=%s bias=bearish size_mult=%.2f suppression=%.2f hard_block=%s",
            trace.get("pair"),
            btc_mult,
            sup,
            btc_hard,
        )

    confidence = _clamp(raw * mult)

    # Borderline continuation boost when mode on
    if bool(getattr(config, "BORDERLINE_EXECUTION_MODE", True)):
        if cont_thr - cont_soft_band <= cont < cont_thr and liq >= 0.50 and trap < 0.52:
            boost = float(getattr(config, "BORDERLINE_CONT_BOOST", 0.06) or 0.06)
            confidence = _clamp(confidence + boost)
            penalty_log["borderline_boost"] = boost

    return {
        "execution_confidence": round(confidence, 4),
        "raw_confidence": round(raw, 4),
        "penalty_multiplier": round(mult, 4),
        "penalties": penalty_log,
        "continuation_score": round(cont, 4),
        "continuation_threshold": round(cont_thr, 4),
        "continuation_soft_band": cont_soft_band,
        "continuation_factor": round(cont_factor, 4),
        "continuation_pass_binary": bool(mce.get("continuation_allow")),
        "predictive_confidence": round(pred, 4),
        "liquidity_score": round(liq, 4),
        "trap_probability": round(trap, 4),
        "btc_size_mult": round(btc_mult, 4),
        "btc_hard_block": btc_hard,
        "momentum_state": state,
        "components": {
            "continuation": round(cont_factor, 4),
            "predictive": round(pred, 4),
            "liquidity": round(liq, 4),
            "execution_quality": round(exec_q, 4),
            "trap_inv": round(trap_inv, 4),
        },
    }


def evaluate_hard_safety(
    *,
    trace: dict[str, Any],
    post_pred: dict[str, Any] | None = None,
    engine: Any = None,
) -> tuple[bool, str]:
    """Institutional hard rejects — never softened."""
    pre = post_pred if isinstance(post_pred, dict) else {}
    trap = _f(trace.get("trap_probability"), _f(pre.get("trap_probability")))
    liq = _f(pre.get("liquidity_score"), _f(trace.get("execution_quality")))
    exec_q = _f(trace.get("execution_quality"), _f(pre.get("execution_quality_prediction")))

    if pre.get("hard_veto"):
        return True, str(pre.get("hard_veto_reason") or "HARD_VETO")
    if trap >= float(getattr(config, "ADAPTIVE_TRAP_HARD_REJECT", 0.72) or 0.72):
        return True, "TRAP_CATASTROPHIC"
    if liq < float(getattr(config, "ADAPTIVE_LIQ_HARD_REJECT", 0.22) or 0.22):
        return True, "LIQUIDITY_CATASTROPHIC"
    if exec_q < float(getattr(config, "ADAPTIVE_EXEC_Q_HARD_REJECT", 0.25) or 0.25):
        return True, "EXEC_QUALITY_CATASTROPHIC"
    snap = trace.get("structure_snapshot") or {}
    spen = snap.get("structure_penalties") if isinstance(snap, dict) else {}
    if isinstance(spen, dict) and spen.get("catastrophic_structure"):
        return True, "STRUCTURE_CATASTROPHIC"
    if engine is not None and not bool(getattr(engine, "_exchange_ready", True)):
        if str(getattr(engine, "mode", "")).lower() == "live":
            return True, "EXCHANGE_NOT_READY"
    return False, ""


def evaluate_adaptive_live_execution(
    *,
    trace: dict[str, Any],
    post_pred: dict[str, Any] | None = None,
    risk: Any = None,
    engine: Any = None,
    effective_open: int = 0,
) -> dict[str, Any]:
    """
    Full adaptive execution decision for live entry gate.

    Returns allow, tier, size_mult, execution_confidence, block_reason, diagnostics.
    """
    pair = str(trace.get("pair") or "")
    conf_block = compute_execution_confidence(trace=trace, post_pred=post_pred)
    confidence = _f(conf_block.get("execution_confidence"))
    tier = tier_from_confidence(confidence)

    hard, hard_reason = evaluate_hard_safety(
        trace=trace, post_pred=post_pred, engine=engine
    )
    btc_mult, btc_hard = btc_size_multiplier(str(trace.get("_btc_bias") or "neutral"))

    min_conf = float(getattr(config, "EXEC_CONF_HARD_REJECT", 0.48) or 0.48)
    allow = not hard and not btc_hard and confidence >= min_conf and tier != ExecutionTier.D
    block_reason = ""

    try:
        if bool(getattr(config, "STRESS_CELAH_ENABLED", True)):
            from core.intelligence.opportunity_under_stress import apply_stress_execution_gate

            gate_ok, min_conf_eff, gate_note = apply_stress_execution_gate(
                confidence=confidence,
                tier=tier,
                trace=trace,
                engine=engine,
            )
            if min_conf_eff > min_conf:
                min_conf = min_conf_eff
            if not gate_ok:
                allow = False
                block_reason = gate_note or "STRESS_FEAR_TIER_C"
            elif gate_note:
                trace["stress_execution_note"] = gate_note
    except Exception:
        pass

    base_size = size_mult_from_confidence(confidence, tier if allow else ExecutionTier.D)
    market_mult = _f(trace.get("market_risk_multiplier"), 1.0)
    edge_mult = _f(trace.get("edge_size_multiplier"), 1.0)
    if edge_mult <= 0:
        edge_mult = 1.0

    size_mult = base_size * btc_mult * market_mult
    if tier == ExecutionTier.C:
        size_mult *= float(getattr(config, "BORDERLINE_SIZE_EXTRA_MULT", 0.85) or 0.85)

    size_mult = max(
        float(getattr(config, "EXEC_SIZE_FLOOR", 0.12) or 0.12),
        min(float(getattr(config, "EXEC_SIZE_CAP", 1.55) or 1.55), size_mult * edge_mult),
    )
    stress_gap = _f(trace.get("stress_gap_size_mult"), 0.0)
    if stress_gap > 0 and stress_gap < 1.0:
        size_mult = max(
            float(getattr(config, "EXEC_SIZE_FLOOR", 0.12) or 0.12),
            size_mult * stress_gap,
        )

    try:
        from core.risk.trap_pair_scrutiny import (
            log_trap_pair_live_entry,
            trap_pair_execution_adjustments,
        )

        trap_adj = trap_pair_execution_adjustments(pair)
        trap_sm = _f(trap_adj.get("size_mult"), 1.0)
        if trap_sm > 0 and trap_sm < 1.0:
            size_mult = max(
                float(getattr(config, "EXEC_SIZE_FLOOR", 0.12) or 0.12),
                size_mult * trap_sm,
            )
            trace["trap_pair_scrutiny"] = trap_adj.get("log_note") or ""
        conf_boost = _f(trap_adj.get("min_conf_boost"))
        if conf_boost > 0:
            min_conf = min(0.99, min_conf + conf_boost)
    except Exception:
        log.debug("[TRAP_PAIR_WATCH] adjustment skipped pair=%s", pair, exc_info=True)

    try:
        from core.risk.pair_loss_attention import pair_loss_attention_execution_adjustments

        pa_adj = pair_loss_attention_execution_adjustments(pair)
        pa_sm = _f(pa_adj.get("size_mult"), 1.0)
        if pa_sm > 0 and pa_sm < 1.0:
            size_mult = max(
                float(getattr(config, "EXEC_SIZE_FLOOR", 0.12) or 0.12),
                size_mult * pa_sm,
            )
            trace["pair_loss_attention"] = pa_adj.get("log_note") or ""
    except Exception:
        log.debug("[PAIR_LOSS_ATTENTION] adjustment skipped pair=%s", pair, exc_info=True)

    try:
        from core.intelligence.adaptive_pair_entry_profile import combined_execution_gate_thresholds

        min_conf, _eq_thr, _micro_thr, gate_detail = combined_execution_gate_thresholds(
            pair,
            base_min_conf=min_conf,
            base_min_exec_q=float(getattr(config, "SPECULATIVE_MIN_EXEC_Q", 0.48) or 0.48),
            base_micro_exec=float(
                getattr(config, "MICROSTRUCTURE_MIN_EXEC_QUALITY", 0.35) or 0.35
            ),
        )
        trace["execution_gate_thresholds"] = gate_detail
    except Exception:
        log.debug("[EXEC_GATE] pair/session threshold adjust skipped", exc_info=True)

    if hard:
        block_reason = hard_reason
        tier = ExecutionTier.D
        allow = False
    elif btc_hard:
        block_reason = "BLOCK_BTC_BEARISH"
        allow = False
    elif confidence < min_conf:
        if not block_reason:
            block_reason = "EXEC_CONF_BELOW_MIN"
        allow = False
    elif not block_reason:
        block_reason = "ALLOW"

    borderline = (
        bool(getattr(config, "BORDERLINE_EXECUTION_MODE", True))
        and allow
        and tier == ExecutionTier.C
        and _f(conf_block.get("continuation_score")) < float(
            getattr(config, "MCE_MIN_CONTINUATION_SCORE", 0.55) or 0.55
        )
    )

    # Live exploratory alignment — when adaptive gate already passed and the
    # high-confidence exploratory thresholds are met, surface a reduced-size
    # entry hint. This is informational ONLY — safety gates above still rule.
    live_align = False
    align_size_factor = 1.0
    if (
        bool(getattr(config, "LIVE_EXPLORATORY_ALIGN_ENABLED", True))
        and allow
        and not hard
        and not btc_hard
    ):
        pred_min = float(getattr(config, "LIVE_EXPLORATORY_PRED_CONF_MIN", 0.60) or 0.60)
        cont_min = float(getattr(config, "LIVE_EXPLORATORY_CONT_MIN", 0.58) or 0.58)
        pred_v = _f(conf_block.get("predictive_confidence"))
        cont_v = _f(conf_block.get("continuation_score"))
        if pred_v >= pred_min and cont_v >= cont_min:
            live_align = True
            align_size_factor = float(
                getattr(config, "LIVE_EXPLORATORY_SIZE_FACTOR", 0.30) or 0.30
            )

    try:
        from core.risk.trap_pair_scrutiny import log_trap_pair_live_entry

        if allow:
            log_trap_pair_live_entry(pair, size_mult=size_mult, confidence=confidence)
    except Exception:
        pass

    out = {
        "pair": pair,
        "allow": allow,
        "execution_confidence": confidence,
        "execution_tier": tier.value,
        "size_mult": round(size_mult, 4),
        "base_size_mult": round(base_size, 4),
        "btc_size_mult": round(btc_mult, 4),
        "market_risk_mult": round(market_mult, 4),
        "block_reason": block_reason,
        "hard_reject": hard,
        "borderline_entry": borderline,
        "live_exploratory_align": live_align,
        "live_exploratory_size_factor": round(align_size_factor, 4),
        "confidence_breakdown": conf_block,
        "required_edge_legacy": _f(trace.get("required_edge")),
        "final_edge_legacy": _f(trace.get("final_edge_score")),
    }

    log.info(
        "[EXECUTION_CONFIDENCE] pair=%s conf=%.3f tier=%s cont=%.3f thr=%.3f "
        "cont_factor=%.3f pred=%.3f trap=%.3f allow=%s block=%s",
        pair,
        confidence,
        tier.value,
        _f(conf_block.get("continuation_score")),
        _f(conf_block.get("continuation_threshold")),
        _f(conf_block.get("continuation_factor")),
        _f(conf_block.get("predictive_confidence")),
        _f(conf_block.get("trap_probability")),
        allow,
        block_reason,
    )
    log.info(
        "[POSITION_SIZING] pair=%s tier=%s size_mult=%.3f btc_mult=%.3f market_mult=%.3f",
        pair,
        tier.value,
        size_mult,
        btc_mult,
        market_mult,
    )
    if borderline:
        log.info(
            "[BORDERLINE_ENTRY] pair=%s cont=%.3f conf=%.3f size_mult=%.3f",
            pair,
            _f(conf_block.get("continuation_score")),
            confidence,
            size_mult,
        )
    if live_align:
        log.info(
            "[LIVE_EXPLORATORY_ALIGN] pair=%s pred=%.3f cont=%.3f tier=%s "
            "align_size_factor=%.3f",
            pair,
            _f(conf_block.get("predictive_confidence")),
            _f(conf_block.get("continuation_score")),
            tier.value,
            align_size_factor,
        )

    return out


def fusion_proceed_with_adaptive_floor(
    *,
    final_edge: float,
    trace: dict[str, Any],
    post_pred: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """
    If fusion grade_and_size rejected (WEAK), allow borderline proceed when adaptive conf OK.
    """
    if not bool(getattr(config, "ADAPTIVE_EXECUTION_ENABLED", True)):
        return None
    _ = final_edge
    preview = evaluate_adaptive_live_execution(
        trace=trace, post_pred=post_pred, effective_open=0
    )
    min_conf = float(getattr(config, "EXEC_CONF_HARD_REJECT", 0.48) or 0.48)
    if not preview.get("allow") or preview.get("hard_reject"):
        return None
    conf = _f(preview.get("execution_confidence"))
    if conf + 1e-9 < min_conf:
        return None
    tier = str(preview.get("execution_tier") or "C")
    return {
        "proceed": True,
        "trade_grade": f"BORDERLINE_{tier}",
        "size_mult": preview.get("size_mult"),
        "adaptive_preview": preview,
    }
