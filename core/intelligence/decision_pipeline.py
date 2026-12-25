"""
Hierarchical decision pipeline — single coherent trade evaluation path.

Layers (each answers ONE question):
  1. Market filter
  2. Structure validation (MCE+CE once)
  3. Predictive probabilities (no trade approval)
  4. Memory + adaptation
  5. Intelligence fusion → final_edge_score
  6. Execution gate (only layer that qualifies execution)
"""

from __future__ import annotations

import logging
from typing import Any, Optional

import pandas as pd

import config
from core.intelligence.decision_trace import (
    log_decision_trace,
    new_trace,
    persist_trace,
)

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _deploy_liquidity_preflight(trace: dict[str, Any], engine: Any) -> tuple[bool, str]:
    """
    Reject execution before signal construction when deploy liquidity is insufficient.
    Mirrors live ``check_liquidity_filter`` in execution.open_position.
    """
    if str(getattr(engine, "mode", "") or "").lower() != "live":
        return True, ""
    ex = getattr(engine, "_exchange", None)
    if ex is None:
        return True, ""
    pair = str(trace.get("pair") or "")
    if not pair:
        return True, ""
    try:
        _is_bybit = True
        min_bid = float(getattr(config, "MIN_ORDERBOOK_BID_VOL_QUOTE", 200_000) or 200_000)
        min_vol = float(getattr(config, "MIN_VOLUME_QUOTE", 500_000_000) or 500_000_000)
        from core.analysis.orderbook_analyzer import check_entry_conditions

        ok, reason = check_entry_conditions(pair)
        return ok, reason
    except Exception as exc:
        log.debug("[EXECUTION_GATE] liquidity preflight bypass pair=%s err=%s", pair, exc)
        return True, ""


def _finalize_exec_gate_trace(trace: dict[str, Any]) -> dict[str, Any]:
    if not trace.get("execution_allowed") and not trace.get("live_allow"):
        try:
            from core.intelligence.execution_gate_forensic import attach_execution_gate_forensic

            attach_execution_gate_forensic(trace)
        except Exception:
            pass
    return trace


def _reject(trace: dict[str, Any], layer: str, reason: str) -> dict[str, Any]:
    trace["proceed_to_signal"] = False
    trace["execution_allowed"] = False
    trace["reject_layer"] = layer
    trace["reject_reason"] = reason
    trace["trade_grade"] = "REJECT"
    log_decision_trace(trace)
    persist_trace(trace)
    try:
        from core.ops.entry_veto_tracker import record_veto

        record_veto(
            pair=str(trace.get("pair") or ""),
            strategy=str(trace.get("strategy_name") or ""),
            reason=reason,
            stage=f"decision_pipeline:{layer}",
            score=_f(trace.get("final_edge_score")),
            threshold=_f(trace.get("required_edge")),
            regime=str(trace.get("regime") or ""),
            btc_bias=str(trace.get("_btc_bias") or ""),
            confidence=_f(trace.get("execution_confidence")),
            mode="live",
        )
    except Exception:
        pass
    return trace


def _layer1_market_filter(
    trace: dict[str, Any],
    *,
    btc_bias: str,
    regime: str,
    risk: Any,
    engine: Any,
) -> dict[str, Any]:
    mult = 1.0
    permission = True
    if str(btc_bias).lower() == "bearish":
        mult *= float(getattr(config, "MARKET_BEARISH_RISK_MULT", 0.92) or 0.92)
    if str(regime).upper() in ("HIGH_VOLATILITY", "LOW_PARTICIPATION"):
        mult *= 0.88
        if str(regime).upper() == "LOW_PARTICIPATION":
            permission = False
    try:
        from core.portfolio.portfolio_intelligence import analyze_portfolio

        port = analyze_portfolio(
            list(getattr(engine, "open_positions", []) or []),
            btc_bias=btc_bias,
        )
        trace["portfolio_risk"] = port
        stress = _f(port.get("correlation_stress")) + _f(port.get("concentration_risk"))
        if stress >= 0.75:
            mult *= float(getattr(config, "PORTFOLIO_STRESS_SIZE_MULT", 0.75) or 0.75)
        if str(port.get("systemic_vol_mode", "")).upper() == "STRESSED":
            mult *= 0.9
    except Exception:
        trace["portfolio_risk"] = {}

    if risk is not None:
        streak = _f(getattr(getattr(risk, "state", None), "consecutive_losses", 0))
        if streak >= 3:
            mult *= 0.85

    trace["market_ok"] = permission
    trace["market_permission"] = permission
    trace["market_risk_multiplier"] = round(mult, 4)
    if not permission:
        return _reject(trace, "market", "MARKET_REGIME_BLOCKED")
    return trace


def _layer2_structure(
    trace: dict[str, Any],
    *,
    pair: str,
    df_primary: pd.DataFrame,
    df_trend: pd.DataFrame,
    ob_met: Any,
    predictive_pre: dict[str, Any],
    engine: Any,
    regime: str = "",
) -> dict[str, Any]:
    from core.analysis.entry_conviction import build_exhaustion_adaptive_context
    from core.intelligence.structure_penalty_engine import compute_structure_penalties
    from core.momentum import apply_mce_exhaustion_governance, evaluate_momentum_continuation
    from core.momentum.expansion_classifier import classify_expansion
    from core.prediction.continuation_exhaustion import assess_continuation_exhaustion

    spread_frac = (
        float(getattr(ob_met, "spread_pct", 0) or 0) / 100.0
        if getattr(ob_met, "valid", False)
        else 0.0
    )
    exh_ctx = build_exhaustion_adaptive_context(
        predictive_pre=predictive_pre,
        ob_met=ob_met,
        rd=trace.get("_rd_detail"),
        spread_pct=spread_frac * 100.0,
    )
    cex = assess_continuation_exhaustion(df_primary, adaptive_context=exh_ctx)
    mce = evaluate_momentum_continuation(
        df_primary,
        df_1h=df_primary,
        df_4h=df_trend,
        ob_met=ob_met,
        predictive_pre=predictive_pre,
        spread_frac=spread_frac,
        pair=pair,
        timeframe=str(getattr(config, "TIMEFRAME_PRIMARY", "1h") or "1h"),
    )
    cex = apply_mce_exhaustion_governance(
        cex, mce, spread_frac=spread_frac, predictive_pre=predictive_pre
    )

    expansion = classify_expansion(
        df_primary,
        mce=mce,
        cex=cex,
        ob_met=ob_met,
        predictive_pre=predictive_pre,
        spread_frac=spread_frac,
    )
    spen = compute_structure_penalties(
        pair=pair,
        mce=mce,
        cex=cex,
        predictive_pre=predictive_pre,
        expansion=expansion,
        regime=regime,
        ob_met=ob_met,
    )

    cache = getattr(engine, "_structure_by_pair", None)
    if not isinstance(cache, dict):
        cache = {}
        setattr(engine, "_structure_by_pair", cache)
    snap = {
        "cex": cex,
        "mce": mce,
        "spread_frac": spread_frac,
        "expansion": expansion,
        "structure_penalties": spen,
    }
    cache[pair] = snap
    mce_cache = getattr(engine, "_mce_by_pair", None)
    if not isinstance(mce_cache, dict):
        mce_cache = {}
        setattr(engine, "_mce_by_pair", mce_cache)
    mce_cache[pair] = mce

    trace["structure_score"] = round(_f(spen.get("structure_score")), 4)
    trace["structure_penalty"] = round(_f(spen.get("structure_penalty_total")), 4)
    trace["structure_penalties"] = spen.get("structure_penalties") or {}
    trace["expansion_state"] = str(expansion.get("expansion_state") or "")
    trace["structure_state"] = str(mce.get("momentum_state") or "")
    trace["structure_snapshot"] = snap

    if spen.get("catastrophic_structure"):
        return _reject(trace, "structure", "STRUCTURE_CATASTROPHIC")
    return trace


def _layer3_predictive(trace: dict[str, Any], *, predictive_pre: dict[str, Any]) -> dict[str, Any]:
    pre = predictive_pre or {}
    if pre.get("hard_veto"):
        reason = str(pre.get("hard_veto_reason") or "HARD_VETO")
        trace["predictive_confidence"] = _f(pre.get("predictive_confidence"))
        trace["trap_probability"] = _f(pre.get("trap_probability"))
        if (
            reason == "bearish_trend_long_block"
            and bool(getattr(config, "ADAPTIVE_EXECUTION_ENABLED", True))
        ):
            trace["bearish_long_suppressed"] = True
            trace["execution_quality"] = round(_f(pre.get("execution_quality_prediction")), 4)
            return trace
        try:
            from core.intelligence.consensus_engine import (
                consensus_mode_enabled,
                is_absolute_predictive_veto,
            )

            if consensus_mode_enabled() and not is_absolute_predictive_veto(reason):
                pen = _f(pre.get("consensus_veto_penalty"), 0.10)
                trace["predictive_soft_veto"] = reason
                trace["predictive_veto_penalty"] = round(pen, 4)
                trace["execution_quality"] = round(_f(pre.get("execution_quality_prediction")), 4)
                return trace
        except Exception:
            pass
        return _reject(trace, "predictive_safety", reason)

    trace["predictive_confidence"] = round(_f(pre.get("predictive_confidence")), 4)
    trace["trap_probability"] = round(_f(pre.get("trap_probability")), 4)
    trace["execution_quality"] = round(_f(pre.get("execution_quality_prediction")), 4)
    return trace


def _layer4_memory(
    trace: dict[str, Any],
    *,
    pair: str,
    regime: str,
    btc_bias: str,
) -> dict[str, Any]:
    from core.behavior.memory_bias_refinement import evaluate_refined_memory

    setup = "continuation"
    st = str(trace.get("structure_state") or "").upper()
    if st == "OVEREXTENDED":
        setup = "volatility_expansion"
    elif "EARLY" in st or "HEALTHY" in st:
        setup = "continuation"
    elif "PULLBACK" in st:
        setup = "pullback"

    mem = evaluate_refined_memory(pair, regime=regime, setup_type=setup, btc_bias=btc_bias)
    trace["memory"] = mem
    trace["memory_adjustment"] = round(_f(mem.get("final_memory_adjustment")), 4)
    trace["historical_confidence"] = round(_f(mem.get("memory_confidence"), 0.5), 4)
    return trace


def _adaptive_required_edge(
    *,
    btc_bias: str,
    regime: str,
    portfolio: dict[str, Any],
    risk: Any,
    effective_open: int,
    predictive_confidence: float = 0.0,
    trade_grade: str = "",
) -> float:
    base = float(getattr(config, "EDGE_REQUIRED_BASE", 0.45) or 0.45)
    if str(btc_bias).lower() == "bearish":
        if bool(getattr(config, "ADAPTIVE_EXECUTION_ENABLED", True)):
            base += float(getattr(config, "ADAPTIVE_BEARISH_EDGE_DELTA", 0.02) or 0.02)
        else:
            base += float(getattr(config, "EDGE_REQUIRED_BEARISH_DELTA", 0.06) or 0.06)
    ru = str(regime or "").upper()
    if "TREND" in ru and "VOL" not in ru:
        base += float(getattr(config, "EDGE_REQUIRED_TREND_DELTA", -0.04) or -0.04)
    if predictive_confidence >= 0.68 and "TREND" in ru:
        base += float(getattr(config, "EDGE_REQUIRED_STRONG_PRED_DELTA", -0.03) or -0.03)
    if trade_grade == "SPECULATIVE":
        base = min(
            base,
            float(getattr(config, "SPECULATIVE_EXECUTION_MIN_EDGE", 0.39) or 0.39)
            + float(getattr(config, "SPECULATIVE_REQUIRED_EDGE_BUFFER", 0.02) or 0.02),
        )
    if "VOLAT" in ru or "CHOP" in ru:
        base += float(getattr(config, "EDGE_REQUIRED_VOLATILE_DELTA", 0.06) or 0.06)
    if _f(portfolio.get("correlation_stress")) >= 0.55:
        base += 0.04
    if risk is not None and _f(getattr(getattr(risk, "state", None), "consecutive_losses", 0)) >= 2:
        base += 0.03
    if effective_open > int(getattr(config, "TRADE_QUALITY_CROWDED_POSITIONS_GT", 3) or 3):
        base += 0.05
    try:
        from core.ops.phase1_validation import shadow_influences_live

        if shadow_influences_live() and bool(getattr(config, "SHADOW_LIVE_HINTS_ENABLED", True)):
            from core.ml.shadow_live_recommendations import get_shadow_live_adjustments

            sh_adj = get_shadow_live_adjustments()
            base += _f(sh_adj.get("required_edge_delta"))
    except Exception:
        pass
    lo = float(getattr(config, "EDGE_REQUIRED_MIN", 0.42) or 0.42)
    hi = float(getattr(config, "EDGE_REQUIRED_MAX", 0.78) or 0.78)
    return max(lo, min(hi, base))


def _layer5_fusion(
    trace: dict[str, Any],
    *,
    pair: str,
    regime: str,
    risk: Any,
    engine: Any,
    effective_open: int,
) -> dict[str, Any]:
    from core.ml.confidence_calibrator import calibrate_confidence
    from core.ml.confidence_floor import apply_confidence_floor
    from core.protection.adaptive_veto_engine import evaluate_adaptive_veto
    from core.risk.conviction_sizing import grade_and_size

    pre = trace.get("_predictive_pre") or {}
    snap = trace.get("structure_snapshot") or {}
    cex = snap.get("cex") or {}
    mce = snap.get("mce") or {}
    port = trace.get("portfolio_risk") or {}
    ob_met = trace.get("_ob_met")

    structure = _f(trace.get("structure_score"))
    struct_pen = _f(trace.get("structure_penalty"))
    pred = _f(trace.get("predictive_confidence"))
    trap = _f(trace.get("trap_probability"))
    exec_q = _f(trace.get("execution_quality"), _f(pre.get("execution_quality_prediction")))
    mem_adj = _f(trace.get("memory_adjustment"))
    mem = trace.get("memory") or {}

    spread_frac = _f(snap.get("spread_frac"))
    spread_risk = spread_frac / max(float(getattr(config, "DYNAMIC_MAX_SPREAD_PCT", 0.01) or 0.01), 1e-6)
    liq_unstable = bool(pre.get("liquidity_unstable")) or exec_q < 0.35

    uncertainty = min(
        0.75,
        trap * 0.4
        + _f(port.get("correlation_stress")) * 0.25
        + _f(port.get("concentration_risk")) * 0.2,
    )
    cal = calibrate_confidence(pred, pair=pair, regime=regime, market_uncertainty=uncertainty)
    trace["calibration"] = cal
    calibrated_raw = _f(cal.get("calibrated_confidence"), pred)
    calibrated, floor_meta = apply_confidence_floor(
        pred,
        calibrated_raw,
        trap_probability=trap,
        exec_q=exec_q,
        spread_risk=spread_risk,
        liquidity_unstable=liq_unstable,
    )
    trace["confidence_floor"] = floor_meta
    trace["calibrated_confidence"] = round(calibrated, 4)
    trace["calibration_reliability"] = round(_f(cal.get("reliability"), 0.25), 4)

    veto = evaluate_adaptive_veto(
        pair=pair,
        predictive_pre=pre,
        cex=cex,
        mce=mce,
        ob_met=ob_met,
        memory=mem,
        portfolio=port,
        btc_bias=trace.get("_btc_bias", "neutral"),
        open_positions=effective_open,
    )
    trace["veto"] = veto
    trace["veto_severity"] = str(veto.get("severity") or "none")
    veto_pen = _f(veto.get("adaptive_penalty"))
    trap_pen = _f(pre.get("trap_penalty"))

    raw_edge = (
        0.34 * structure
        + 0.30 * calibrated
        + 0.20 * pred
        + 0.08 * (1.0 - trap)
        + 0.08 * _f(trace.get("historical_confidence"), 0.5)
    )
    mem_cap = float(getattr(config, "FUSION_MEMORY_ADJ_CAP", 0.06) or 0.06)
    mem_adj_eff = max(-mem_cap, min(mem_cap, mem_adj))
    raw_edge += mem_adj_eff
    raw_edge -= veto_pen
    raw_edge -= trap_pen
    raw_edge -= struct_pen * float(getattr(config, "FUSION_STRUCTURE_PEN_MULT", 0.08) or 0.08)
    mce_snap = mce or {}
    if _f(mce_snap.get("trend_alignment")) >= 0.52:
        raw_edge += float(getattr(config, "FUSION_STRONG_TREND_BOOST", 0.04) or 0.04)
    ext_mult = _f(mce_snap.get("extension_penalty_mult"), 1.0)
    if ext_mult < 1.0 and str(mce_snap.get("extension_class")) == "HEALTHY_TREND_EXTENSION":
        raw_edge += float(getattr(config, "FUSION_HEALTHY_EXTENSION_BOOST", 0.03) or 0.03)
    if str(trace.get("expansion_state")) == "EUPHORIC_BLOWOFF":
        raw_edge -= float(getattr(config, "EXPANSION_BLOWOFF_EDGE_PENALTY", 0.08) or 0.08)
    elif str(trace.get("expansion_state")) == "HEALTHY_EXPANSION":
        raw_edge += float(getattr(config, "HEALTHY_EXPANSION_EDGE_BOOST", 0.04) or 0.04)
    try:
        from core.ops.phase1_validation import shadow_influences_live

        if shadow_influences_live() and bool(getattr(config, "SHADOW_LIVE_REC_ENABLED", True)):
            from core.ml.shadow_live_recommendations import get_shadow_live_adjustments

            sh = get_shadow_live_adjustments(pair)
            raw_edge += _f(sh.get("edge_boost"))
            if _f(sh.get("edge_boost")) > 0:
                trace["shadow_live_boost"] = round(_f(sh.get("edge_boost")), 4)
    except Exception:
        pass
    try:
        if bool(getattr(config, "NEWS_INTELLIGENCE_ENABLED", True)):
            from core.news_intelligence.news_scoring import news_confidence_adjustment

            adjusted, news_det = news_confidence_adjustment(raw_edge, pair=pair, engine=engine)
            if abs(adjusted - raw_edge) > 1e-9:
                trace["news_intelligence"] = news_det
                raw_edge = adjusted
    except Exception:
        log.debug("[NEWS_INTEL] confidence adjustment skipped pair=%s", pair, exc_info=True)
    try:
        if bool(getattr(config, "CAPITAL_FLOW_ENABLED", True)):
            from core.capital_flow.entry_integration import capital_flow_confidence_adjustment

            adjusted, cf_det = capital_flow_confidence_adjustment(raw_edge, pair=pair, engine=engine)
            if abs(adjusted - raw_edge) > 1e-9:
                trace["capital_flow"] = cf_det
                raw_edge = adjusted
    except Exception:
        log.debug("[CAPITAL_FLOW] confidence adjustment skipped pair=%s", pair, exc_info=True)
    raw_edge *= _f(trace.get("market_risk_multiplier"), 1.0)

    final_edge = _clamp(raw_edge)
    trace["final_edge_score"] = round(final_edge, 4)
    trace["edge_confidence"] = round(
        final_edge * (0.7 + 0.3 * _f(trace.get("calibration_reliability"), 0.25)), 4
    )
    trace["speculative_threshold"] = round(
        float(getattr(config, "SPECULATIVE_EXECUTION_MIN_EDGE", 0.39) or 0.39), 4
    )

    port_stress = _f(port.get("correlation_stress")) + _f(port.get("concentration_risk"))
    sizing = grade_and_size(
        final_edge=final_edge,
        trap_probability=trap,
        calibrated_confidence=calibrated,
        predictive_confidence=pred,
        liquidity_score=_f(pre.get("liquidity_score"), exec_q),
        exec_q=exec_q,
        portfolio_stress=port_stress,
        memory_expectancy=_f(mem.get("pair_expectancy") or mem.get("expectancy")),
        structure_penalty=struct_pen,
    )
    trace["trade_grade"] = sizing.get("trade_grade", "WEAK")
    trace["edge_size_multiplier"] = _f(sizing.get("size_mult"))
    trace["size_mult"] = trace["edge_size_multiplier"]

    _req_edge = round(
        _adaptive_required_edge(
            btc_bias=str(trace.get("_btc_bias") or "neutral"),
            regime=regime,
            portfolio=port,
            risk=risk,
            effective_open=effective_open,
            predictive_confidence=pred,
            trade_grade=str(trace.get("trade_grade") or ""),
        ),
        4,
    )
    # Volume spike override — relax edge requirement when extreme volume detected.
    # Rationale: ML confidence is low after reset; volume spike is a direct market
    # signal that doesn't depend on ML history. Reduce threshold to 0.28 floor.
    if bool(trace.get("_volume_spike_override")):
        spike_floor = float(getattr(config, "EDGE_REQUIRED_SPIKE_OVERRIDE", 0.28) or 0.28)
        if _req_edge > spike_floor:
            log.info(
                "[%s] ⚡ volume_spike_override: required_edge %.3f → %.3f",
                trace.get("pair", "?"), _req_edge, spike_floor,
            )
            _req_edge = spike_floor

    _pair_norm = str(trace.get("pair") or "").strip()
    relax = float(getattr(config, "BYBIT_WINNER_EDGE_RELAX", 0.0) or 0.0)
    if relax > 0 and _pair_norm:
        try:
            from core.intelligence.bybit_only_winners import is_bybit_only_winner_pair

            if is_bybit_only_winner_pair(_pair_norm):
                lo = float(getattr(config, "EDGE_REQUIRED_MIN", 0.42) or 0.42)
                before = _req_edge
                _req_edge = round(max(lo, _req_edge - relax), 4)
                if _req_edge != before:
                    trace["bybit_winner_edge_relax"] = round(before - _req_edge, 4)
                    log.info(
                        "[%s] bybit_winner_edge_relax: required_edge %.3f → %.3f",
                        _pair_norm,
                        before,
                        _req_edge,
                    )
        except Exception:
            pass

    if str(getattr(engine, "mode", "") or "").lower() == "live":
        boost = float(getattr(config, "LIVE_WEAK_EXPECTANCY_EDGE_BOOST", 0.0) or 0.0)
        if boost > 0:
            hi = float(getattr(config, "EDGE_REQUIRED_MAX", 0.78) or 0.78)
            before = _req_edge
            _req_edge = round(min(hi, _req_edge + boost), 4)
            if _req_edge != before:
                log.info(
                    "[WEAK_EXPECTANCY_VETO] pair=%s required_edge %.3f → %.3f "
                    "(live_boost=+%.3f)",
                    trace.get("pair"),
                    before,
                    _req_edge,
                    boost,
                )
        veto_thr = float(
            getattr(config, "LIVE_PAIR_EXPECTANCY_VETO_THRESHOLD", -0.09) or -0.09
        )
        min_n = int(getattr(config, "LIVE_PAIR_EXPECTANCY_VETO_MIN_SAMPLES", 3) or 3)
        pair_exp = _f(mem.get("pair_expectancy"))
        sample_n = int(mem.get("sample_n") or 0)
        if sample_n >= min_n and pair_exp < veto_thr:
            log.warning(
                "[WEAK_EXPECTANCY_VETO] pair=%s action=SKIP_ENTRY "
                "pair_expectancy=%.3f threshold=%.3f samples=%s",
                trace.get("pair"),
                pair_exp,
                veto_thr,
                sample_n,
            )
            return _reject(trace, "memory", "weak_expectancy")

    trace["required_edge"] = _req_edge

    try:
        if bool(getattr(config, "STRESS_CELAH_ENABLED", True)):
            from core.intelligence.opportunity_under_stress import apply_stress_decision_adjustments

            apply_stress_decision_adjustments(trace, engine=engine)
    except Exception:
        log.debug("[CELAH] stress decision adjust skipped pair=%s", trace.get("pair"), exc_info=True)

    trace["components"] = {
        "structure": round(structure, 4),
        "structure_penalty": round(struct_pen, 4),
        "predictive": round(pred, 4),
        "calibrated": round(calibrated, 4),
        "trap": round(trap, 4),
        "trap_penalty": round(trap_pen, 4),
        "memory_adj": round(mem_adj_eff, 4),
        "memory_adj_raw": round(mem_adj, 4),
        "veto_penalty": round(veto_pen, 4),
        "expansion_state": trace.get("expansion_state"),
        "market_mult": _f(trace.get("market_risk_multiplier"), 1.0),
    }

    try:
        from core.intelligence.consensus_engine import (
            apply_consensus_to_trace,
            consensus_fusion_bypass_size_mult,
            consensus_proceeds,
        )

        apply_consensus_to_trace(
            trace,
            predictive_pre=pre,
            btc_bias=str(trace.get("_btc_bias") or "neutral"),
        )
        _consensus_ok = consensus_proceeds(trace)
    except Exception:
        _consensus_ok = False

    if not sizing.get("proceed"):
        if bool(getattr(config, "ADAPTIVE_EXECUTION_ENABLED", True)):
            from core.execution.adaptive_execution_engine import fusion_proceed_with_adaptive_floor

            fb = fusion_proceed_with_adaptive_floor(
                final_edge=final_edge,
                trace=trace,
                post_pred=trace.get("_predictive_pre"),
            )
            if fb:
                trace["proceed_to_signal"] = True
                trace["trade_grade"] = str(fb.get("trade_grade") or "BORDERLINE_C")
                trace["edge_size_multiplier"] = _f(fb.get("size_mult"), 0.35)
                trace["size_mult"] = trace["edge_size_multiplier"]
                trace["adaptive_fusion_bypass"] = True
                prev = fb.get("adaptive_preview") or {}
                trace["execution_confidence"] = _f(prev.get("execution_confidence"))
            elif _consensus_ok:
                trace["proceed_to_signal"] = True
                trace["trade_grade"] = str(trace.get("trade_grade") or "CONSENSUS_C")
                trace["edge_size_multiplier"] = consensus_fusion_bypass_size_mult(trace)
                trace["size_mult"] = trace["edge_size_multiplier"]
                trace["consensus_fusion_bypass"] = True
            else:
                return _reject(
                    trace, "fusion", str(sizing.get("reject_reason") or "EDGE_GRADE_REJECT")
                )
        elif _consensus_ok:
            trace["proceed_to_signal"] = True
            trace["trade_grade"] = str(trace.get("trade_grade") or "CONSENSUS_C")
            trace["edge_size_multiplier"] = consensus_fusion_bypass_size_mult(trace)
            trace["size_mult"] = trace["edge_size_multiplier"]
            trace["consensus_fusion_bypass"] = True
        else:
            return _reject(trace, "fusion", str(sizing.get("reject_reason") or "EDGE_GRADE_REJECT"))

    spec_min = _f(trace.get("speculative_threshold"))
    if final_edge < _f(trace.get("required_edge")):
        if trace.get("trade_grade") == "SPECULATIVE" and final_edge >= spec_min:
            trace["speculative_eligible"] = True
        elif bool(getattr(config, "ADAPTIVE_EXECUTION_ENABLED", True)):
            from core.execution.adaptive_execution_engine import fusion_proceed_with_adaptive_floor

            fb = fusion_proceed_with_adaptive_floor(
                final_edge=final_edge,
                trace=trace,
                post_pred=trace.get("_predictive_pre"),
            )
            if not fb:
                if _consensus_ok:
                    trace["proceed_to_signal"] = True
                    trace["consensus_edge_bypass"] = True
                    trace["edge_size_multiplier"] = consensus_fusion_bypass_size_mult(trace)
                    trace["size_mult"] = trace["edge_size_multiplier"]
                else:
                    trace["dominant_reject"] = "edge_below_required"
                    return _reject(trace, "fusion", "EDGE_BELOW_REQUIRED")
            else:
                trace["adaptive_edge_bypass"] = True
                prev = fb.get("adaptive_preview") or {}
                trace["execution_confidence"] = _f(prev.get("execution_confidence"))
                if _f(fb.get("size_mult")) > 0:
                    trace["edge_size_multiplier"] = _f(fb.get("size_mult"))
                    trace["size_mult"] = trace["edge_size_multiplier"]
        elif _consensus_ok:
            trace["proceed_to_signal"] = True
            trace["consensus_edge_bypass"] = True
            trace["edge_size_multiplier"] = consensus_fusion_bypass_size_mult(trace)
            trace["size_mult"] = trace["edge_size_multiplier"]
        else:
            trace["dominant_reject"] = "edge_below_required"
            return _reject(trace, "fusion", "EDGE_BELOW_REQUIRED")

    trace["proceed_to_signal"] = True
    trace["execution_allowed"] = False
    trace["reject_reason"] = ""
    trace["reject_layer"] = ""
    log_decision_trace(trace)
    persist_trace(trace)
    return trace


def _evaluate_adaptive_execution_gate(
    trace: dict[str, Any],
    *,
    signal: Any,
    post_pred: dict[str, Any],
    risk: Any,
    engine: Any,
    effective_open: int,
    edge: float,
    grade: str,
    required: float,
    spec: dict[str, Any],
) -> dict[str, Any]:
    """Adaptive probabilistic execution gate (replaces binary edge vs required)."""
    from core.execution.adaptive_execution_engine import evaluate_adaptive_live_execution
    from core.execution.speculative_execution_gate import log_execution_trace

    if post_pred.get("hard_veto"):
        reason = str(post_pred.get("hard_veto_reason") or "POST_HARD_VETO")
        try:
            from core.intelligence.consensus_engine import (
                consensus_mode_enabled,
                is_absolute_predictive_veto,
            )

            if consensus_mode_enabled() and not is_absolute_predictive_veto(reason):
                pen = _f(post_pred.get("consensus_veto_penalty"), 0.10)
                trace["post_predictive_soft_veto"] = reason
                trace["post_predictive_veto_penalty"] = round(pen, 4)
            else:
                trace["execution_allowed"] = False
                trace["reject_reason"] = reason
                trace["reject_layer"] = "execution_gate"
                trace["dominant_reject"] = "post_predictive_veto"
                log_decision_trace(trace)
                try:
                    from core.ops.entry_veto_tracker import record_veto

                    record_veto(
                        pair=str(trace.get("pair") or ""),
                        reason=trace["reject_reason"],
                        stage="execution_gate:hard_veto",
                        score=edge,
                        threshold=required,
                        regime=str(trace.get("regime") or ""),
                        mode="live",
                    )
                except Exception:
                    pass
                return trace
        except Exception:
            trace["execution_allowed"] = False
            trace["reject_reason"] = reason
            trace["reject_layer"] = "execution_gate"
            trace["dominant_reject"] = "post_predictive_veto"
            log_decision_trace(trace)
            return trace

    adj = evaluate_adaptive_live_execution(
        trace=trace,
        post_pred=post_pred,
        risk=risk,
        engine=engine,
        effective_open=effective_open,
    )
    trace["adaptive_execution"] = adj
    trace["execution_confidence"] = _f(adj.get("execution_confidence"))
    trace["execution_tier"] = str(adj.get("execution_tier") or "D")
    trace["borderline_execution"] = bool(adj.get("borderline_entry"))

    if adj.get("hard_reject") or not adj.get("allow"):
        trace["execution_allowed"] = False
        trace["reject_reason"] = str(adj.get("block_reason") or "ADAPTIVE_REJECT")
        trace["reject_layer"] = "execution_gate"
        trace["dominant_reject"] = trace["reject_reason"]
        bridge_activated = False
        if engine.mode == "live":
            from core.ml.live_bridge import authorize_live_execution

            trace = authorize_live_execution(
                trace,
                engine=engine,
                post_pred=post_pred,
                risk=risk,
                force_if_score_pass=False,
            )
            bridge_activated = bool(trace.get("live_allow"))
        if not bridge_activated:
            _finalize_exec_gate_trace(trace)
            log_decision_trace(trace)
            persist_trace(trace)
            return trace

    ok, reason = True, ""
    if risk is not None:
        ok, reason = risk.can_trade(str(trace.get("pair") or ""))
    if not ok:
        trace["execution_allowed"] = False
        trace["reject_reason"] = f"RISK_{reason}"
        trace["reject_layer"] = "execution_gate"
        trace["dominant_reject"] = "risk_manager"
        log_decision_trace(trace)
        return trace

    if engine.mode == "live":
        from core.risk.exposure_governance import standard_entry_min_final_score

        min_sc = standard_entry_min_final_score(effective_open, risk=risk)
        conf_bypass = float(getattr(config, "ADAPTIVE_EXPOSURE_CONF_BYPASS", 0.55) or 0.55)
        if min_sc > 0 and edge + 1e-9 < min_sc:
            if trace["execution_confidence"] + 1e-9 < conf_bypass:
                trace["execution_allowed"] = False
                trace["reject_reason"] = "EXPOSURE_SCORE_FLOOR"
                trace["reject_layer"] = "execution_gate"
                trace["dominant_reject"] = "exposure_floor"
                log_decision_trace(trace)
                return trace

    liq_ok, liq_reason = _deploy_liquidity_preflight(trace, engine)
    if not liq_ok:
        trace["execution_allowed"] = False
        trace["reject_reason"] = f"LIQUIDITY_{liq_reason}"
        trace["reject_layer"] = "execution_gate"
        trace["dominant_reject"] = "deploy_liquidity"
        log_decision_trace(trace)
        return trace

    trace["execution_allowed"] = True
    trace["reject_reason"] = ""
    trace["reject_layer"] = ""
    trace["execution_qualified"] = True
    trace["edge_size_multiplier"] = _f(adj.get("size_mult"), _f(trace.get("size_mult")))
    trace["size_mult"] = trace["edge_size_multiplier"]
    if engine.mode == "live":
        try:
            from core.risk.pair_loss_attention import apply_pair_loss_attention_trace_gate

            trace = apply_pair_loss_attention_trace_gate(trace)
            if not trace.get("execution_allowed"):
                _finalize_exec_gate_trace(trace)
                log_decision_trace(trace)
                persist_trace(trace)
                return trace
        except Exception:
            log.debug("[PAIR_LOSS_ATTENTION] gate skipped", exc_info=True)
    if trace.get("borderline_execution"):
        trace["borderline_profile"] = {
            "max_hold_mult": float(getattr(config, "SPECULATIVE_MAX_HOLD_MULT", 0.70) or 0.70),
            "tp_mult": float(getattr(config, "SPECULATIVE_TP_MULT", 0.85) or 0.85),
            "sl_mult": float(getattr(config, "SPECULATIVE_SL_MULT", 0.90) or 0.90),
        }

    if engine.mode == "live":
        from core.execution.live_score_gate import apply_live_entry_score_gate

        _streak = float(getattr(getattr(risk, "state", None), "consecutive_losses", 0) or 0)
        trace = apply_live_entry_score_gate(
            trace,
            engine=engine,
            post_pred=post_pred,
            regime=str(trace.get("regime") or ""),
            btc_bias=str(trace.get("_btc_bias") or "neutral"),
            consecutive_losses=_streak,
        )
        if not trace.get("execution_allowed"):
            from core.ml.live_bridge import authorize_live_execution

            trace = authorize_live_execution(
                trace,
                engine=engine,
                post_pred=post_pred,
                risk=risk,
                force_if_score_pass=False,
            )
        if not trace.get("execution_allowed") and not trace.get("live_allow"):
            from core.ml.full_ml_experiment import try_full_ml_execution_override

            trace = try_full_ml_execution_override(
                trace,
                signal=signal,
                engine=engine,
                risk=risk,
                post_pred=post_pred,
            )
            if trace.get("full_ml_lane"):
                log_execution_trace(trace, spec)
                log.info(
                    "[EXECUTION_GATE] pair=%s FULL_ML lane prob=%.3f thr=%.3f",
                    trace.get("pair"),
                    float(trace.get("full_ml_probability") or 0),
                    float(trace.get("full_ml_threshold") or 0),
                )
                log_decision_trace(trace)
                persist_trace(trace)
                return trace
            _finalize_exec_gate_trace(trace)
            log_decision_trace(trace)
            persist_trace(trace)
            return trace

    log_execution_trace(trace, spec)
    log.info(
        "[EXECUTION_GATE] pair=%s ADAPTIVE tier=%s conf=%.3f edge=%.3f required=%.3f size_mult=%.2f",
        trace.get("pair"),
        trace.get("execution_tier"),
        trace["execution_confidence"],
        edge,
        required,
        _f(trace.get("edge_size_multiplier")),
    )
    log_decision_trace(trace)
    persist_trace(trace)
    return trace


def evaluate_execution_gate(
    trace: dict[str, Any],
    *,
    signal: Any,
    risk: Any,
    engine: Any,
    post_pred: dict[str, Any],
    effective_open: int,
) -> dict[str, Any]:
    """Layer 6 — only gate that may set execution_allowed=True."""
    if trace.get("full_ml_lane") and trace.get("full_ml_unrestricted_salvage"):
        trace["execution_allowed"] = True
        trace["live_allow"] = True
        trace["execution_qualified"] = True
        log_decision_trace(trace)
        persist_trace(trace)
        return trace

    if not trace.get("proceed_to_signal"):
        trace["execution_allowed"] = False
        return trace

    edge = _f(trace.get("final_edge_score"))
    grade = str(trace.get("trade_grade") or "REJECT")
    required = _f(trace.get("required_edge"))

    from core.execution.speculative_execution_gate import (
        evaluate_speculative_execution,
        log_execution_trace,
    )

    spec = evaluate_speculative_execution(
        trace,
        post_pred=post_pred,
        risk=risk,
        effective_open=effective_open,
    )
    trace["speculative_execution"] = spec
    log_execution_trace(trace, spec)

    adaptive_on = bool(getattr(config, "ADAPTIVE_EXECUTION_ENABLED", True))
    if adaptive_on and grade != "SPECULATIVE":
        return _evaluate_adaptive_execution_gate(
            trace,
            signal=signal,
            post_pred=post_pred,
            risk=risk,
            engine=engine,
            effective_open=effective_open,
            edge=edge,
            grade=grade,
            required=required,
            spec=spec,
        )

    if grade == "SPECULATIVE":
        if spec.get("speculative_allowed"):
            liq_ok, liq_reason = _deploy_liquidity_preflight(trace, engine)
            if not liq_ok:
                trace["execution_allowed"] = False
                trace["reject_reason"] = f"LIQUIDITY_{liq_reason}"
                trace["reject_layer"] = "execution_gate"
                trace["dominant_reject"] = "deploy_liquidity"
                log.info(
                    "[EXECUTION_GATE] pair=%s REJECT liquidity_preflight: %s",
                    trace.get("pair"),
                    liq_reason,
                )
                log_decision_trace(trace)
                return trace
            trace["execution_allowed"] = True
            trace["reject_reason"] = ""
            trace["reject_layer"] = ""
            trace["execution_qualified"] = True
            trace["edge_size_multiplier"] = _f(spec.get("size_mult"), _f(trace.get("size_mult")))
            trace["size_mult"] = trace["edge_size_multiplier"]
            trace["speculative_profile"] = {
                "tp_mult": spec.get("tp_pct_mult"),
                "sl_mult": spec.get("sl_pct_mult"),
                "max_hold_mult": spec.get("max_hold_mult"),
            }
            if engine.mode == "live":
                from core.execution.live_score_gate import apply_live_entry_score_gate

                _streak = float(getattr(getattr(risk, "state", None), "consecutive_losses", 0) or 0)
                trace = apply_live_entry_score_gate(
                    trace,
                    engine=engine,
                    post_pred=post_pred,
                    regime=str(trace.get("regime") or ""),
                    btc_bias=str(trace.get("_btc_bias") or "neutral"),
                    consecutive_losses=_streak,
                )
                if not trace.get("execution_allowed"):
                    log_decision_trace(trace)
                    persist_trace(trace)
                    return trace
            log.info(
                "[EXECUTION_GATE] pair=%s EXECUTE_SPECULATIVE edge=%.3f size_mult=%.2f",
                trace.get("pair"),
                edge,
                _f(trace.get("edge_size_multiplier")),
            )
            log_decision_trace(trace)
            persist_trace(trace)
            return trace
        trace["execution_allowed"] = False
        trace["reject_reason"] = str(spec.get("deny_reason") or "SPECULATIVE_DENIED")
        trace["reject_layer"] = "execution_gate"
        trace["dominant_reject"] = str(spec.get("dominant_penalty") or "speculative_gate")
        log_decision_trace(trace)
        return trace

    if edge + 1e-9 < required:
        trace["execution_allowed"] = False
        trace["reject_reason"] = "EDGE_BELOW_REQUIRED"
        trace["reject_layer"] = "execution_gate"
        trace["dominant_reject"] = "edge_below_required"
        log_decision_trace(trace)
        return trace

    if not post_pred.get("allow_entry", True) and not post_pred.get("hard_veto"):
        pass
    elif post_pred.get("hard_veto"):
        trace["execution_allowed"] = False
        trace["reject_reason"] = str(post_pred.get("hard_veto_reason") or "POST_HARD_VETO")
        trace["reject_layer"] = "execution_gate"
        trace["dominant_reject"] = "post_predictive_veto"
        log_decision_trace(trace)
        return trace

    ok, reason = True, ""
    if risk is not None:
        ok, reason = risk.can_trade(str(trace.get("pair") or ""))

    if not ok:
        trace["execution_allowed"] = False
        trace["reject_reason"] = f"RISK_{reason}"
        trace["reject_layer"] = "execution_gate"
        trace["dominant_reject"] = "risk_manager"
        log_decision_trace(trace)
        return trace

    if engine.mode == "live":
        from core.risk.exposure_governance import standard_entry_min_final_score

        min_sc = standard_entry_min_final_score(effective_open, risk=risk)
        if min_sc > 0 and edge + 1e-9 < min_sc:
            trace["execution_allowed"] = False
            trace["reject_reason"] = "EXPOSURE_SCORE_FLOOR"
            trace["reject_layer"] = "execution_gate"
            trace["dominant_reject"] = "exposure_floor"
            log_decision_trace(trace)
            return trace

    liq_ok, liq_reason = _deploy_liquidity_preflight(trace, engine)
    if not liq_ok:
        trace["execution_allowed"] = False
        trace["reject_reason"] = f"LIQUIDITY_{liq_reason}"
        trace["reject_layer"] = "execution_gate"
        trace["dominant_reject"] = "deploy_liquidity"
        log.info(
            "[EXECUTION_GATE] pair=%s REJECT liquidity_preflight: %s",
            trace.get("pair"),
            liq_reason,
        )
        log_decision_trace(trace)
        return trace

    trace["execution_allowed"] = True
    trace["reject_reason"] = ""
    trace["reject_layer"] = ""
    trace["execution_qualified"] = True
    from core.risk.conviction_sizing import grade_and_size

    _mem = trace.get("memory") if isinstance(trace.get("memory"), dict) else {}
    sizing = grade_and_size(
        final_edge=edge,
        trap_probability=_f(trace.get("trap_probability")),
        calibrated_confidence=_f(trace.get("calibrated_confidence")),
        predictive_confidence=_f(trace.get("predictive_confidence")),
        exec_q=_f(trace.get("execution_quality")),
        portfolio_stress=_f((trace.get("portfolio_risk") or {}).get("correlation_stress")),
        memory_expectancy=_f(_mem.get("pair_expectancy") or _mem.get("expectancy")),
        structure_penalty=_f(trace.get("structure_penalty")),
    )
    trace["edge_size_multiplier"] = _f(sizing.get("size_mult"), _f(trace.get("edge_size_multiplier")))
    trace["size_mult"] = trace["edge_size_multiplier"]
    trace["trade_grade"] = str(sizing.get("trade_grade") or grade)

    if engine.mode == "live":
        from core.execution.live_score_gate import apply_live_entry_score_gate

        _streak = float(getattr(getattr(risk, "state", None), "consecutive_losses", 0) or 0)
        trace = apply_live_entry_score_gate(
            trace,
            engine=engine,
            post_pred=post_pred,
            regime=str(trace.get("regime") or ""),
            btc_bias=str(trace.get("_btc_bias") or "neutral"),
            consecutive_losses=_streak,
        )
        if not trace.get("execution_allowed"):
            from core.ml.live_bridge import authorize_live_execution

            trace = authorize_live_execution(
                trace,
                engine=engine,
                post_pred=post_pred,
                risk=risk,
                force_if_score_pass=False,
            )
        if not trace.get("execution_allowed") and not trace.get("live_allow"):
            from core.ml.full_ml_experiment import try_full_ml_execution_override

            trace = try_full_ml_execution_override(
                trace,
                signal=signal,
                engine=engine,
                risk=risk,
                post_pred=post_pred,
            )
            if trace.get("full_ml_lane"):
                log_decision_trace(trace)
                persist_trace(trace)
                return trace
            _finalize_exec_gate_trace(trace)
            log_decision_trace(trace)
            persist_trace(trace)
            return trace

    log.info(
        "[EXECUTION_GATE] pair=%s execution_qualified=true grade=%s final_edge=%.3f "
        "required_edge=%.3f size_mult=%.2f live_score=%.2f",
        trace.get("pair"),
        grade,
        edge,
        required,
        _f(trace.get("edge_size_multiplier"), 0),
        _f(trace.get("final_live_score")),
    )
    log_decision_trace(trace)
    persist_trace(trace)
    return trace


def run_decision_pipeline(
    *,
    pair: str,
    df_primary: pd.DataFrame,
    df_trend: pd.DataFrame,
    ob_met: Any,
    predictive_pre: dict[str, Any],
    regime: str,
    btc_bias: str,
    risk: Any,
    engine: Any,
    rd_detail: Any = None,
    effective_open: int = 0,
    volume_spike_override: bool = False,
) -> dict[str, Any]:
    """Run layers 1–5; execution gate runs after signal construction."""
    if not bool(getattr(config, "DECISION_PIPELINE_ENABLED", True)):
        t = new_trace(pair)
        t["proceed_to_signal"] = True
        t["predictive_confidence"] = _f(predictive_pre.get("predictive_confidence"))
        return t

    trace = new_trace(pair)
    trace["_predictive_pre"] = predictive_pre
    trace["_ob_met"] = ob_met
    trace["_btc_bias"] = btc_bias
    trace["_rd_detail"] = rd_detail
    # FIX: expose regime on trace so live_score_gate._regime_threshold() picks up
    # the correct adaptive threshold (e.g. 3.80 for TRENDING instead of base 4.00).
    trace["regime"] = str(regime or "")
    # Volume spike override — relaxes fusion edge gate when extreme volume detected
    trace["_volume_spike_override"] = bool(volume_spike_override)

    try:
        from core.execution.live_pair_blacklist import is_pair_entry_blacklisted

        blocked, norm_pair = is_pair_entry_blacklisted(pair)
        if blocked:
            return _reject(trace, "market", f"PAIR_BLACKLIST:{norm_pair}")
    except Exception:
        log.debug("[PAIR_BLACKLIST] check skipped pair=%s", pair, exc_info=True)
    try:
        from core.exchange.hybrid_pair_collision import entry_blocked_by_collision

        collided, coll_reason = entry_blocked_by_collision(pair)
        if collided:
            return _reject(trace, "market", coll_reason)
    except Exception:
        log.debug("[HYBRID_COLLISION] check skipped pair=%s", pair, exc_info=True)
    if str(getattr(engine, "mode", "") or "").lower() == "live":
        try:
            from core.risk.tokenized_equity_gate import tokenized_equity_entry_blocked

            te_blocked, te_reason = tokenized_equity_entry_blocked(engine, pair)
            if te_blocked:
                return _reject(trace, "market", te_reason)
        except Exception:
            log.debug("[TOKENIZED_EQUITY] gate skipped pair=%s", pair, exc_info=True)

    trace = _layer1_market_filter(trace, btc_bias=btc_bias, regime=regime, risk=risk, engine=engine)
    if not trace.get("market_permission"):
        return trace

    trace = _layer2_structure(
        trace,
        pair=pair,
        df_primary=df_primary,
        df_trend=df_trend,
        ob_met=ob_met,
        predictive_pre=predictive_pre,
        engine=engine,
        regime=regime,
    )
    if trace.get("reject_reason"):
        return trace

    trace = _layer3_predictive(trace, predictive_pre=predictive_pre)
    if trace.get("reject_reason"):
        return trace

    trace = _layer4_memory(trace, pair=pair, regime=regime, btc_bias=btc_bias)
    trace = _layer5_fusion(
        trace,
        pair=pair,
        regime=regime,
        risk=risk,
        engine=engine,
        effective_open=effective_open,
    )
    return trace
