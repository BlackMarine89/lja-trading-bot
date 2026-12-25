"""
Structured execution decision tracing — simplified governance path.

Shadow evaluation uses governance_engine (4 layers). Stacked vetoes removed.
"""

from __future__ import annotations

import json
import logging
import time
from collections import deque
from pathlib import Path
from typing import Any

import config
from core.ml.execution_block_reason import BlockReason

log = logging.getLogger(__name__)

_TRACE_BUFFER: deque[dict[str, Any]] = deque(maxlen=200)
_LOG_PATH = Path(__file__).resolve().parents[2] / "logs" / "execution_trace.log"


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _bool(x: Any) -> bool:
    return bool(x)


def trace_buffer() -> list[dict[str, Any]]:
    return list(_TRACE_BUFFER)


def push_trace(trace: dict[str, Any], *, engine: Any = None) -> None:
    trace = dict(trace)
    trace["ts"] = trace.get("ts") or time.time()
    _TRACE_BUFFER.append(trace)
    if engine is not None:
        buf = getattr(engine, "_execution_trace_buffer", None)
        if not isinstance(buf, deque):
            buf = deque(maxlen=200)
            setattr(engine, "_execution_trace_buffer", buf)
        buf.append(trace)
    _persist_trace_line(trace)


_MAX_TRACE_BYTES = 50 * 1024 * 1024  # 50 MB
_TRACE_CHECK_COUNTER = 0
_trace_sample_counter = 0


def _trace_is_critical(trace: dict[str, Any]) -> bool:
    """Always persist commit outcomes, governance veto, capital block, anomalies."""
    if not isinstance(trace, dict):
        return False
    r = str(
        trace.get("reject_reason")
        or trace.get("final_block_reason")
        or trace.get("commit_reason")
        or ""
    ).lower()
    if trace.get("commit_attempted") or trace.get("commit_success") is not None:
        return True
    if trace.get("final_entry_allowed") is False:
        return True
    if any(k in r for k in ("governance", "veto", "capital", "notional", "anomaly", "invariant")):
        return True
    result = str(trace.get("commit_result") or "").lower()
    if result and "opened" not in result and result not in ("-", ""):
        return True
    if trace.get("final_allow") is False and trace.get("governance_finalized"):
        return True
    return False


def _should_persist_trace(trace: dict[str, Any]) -> bool:
    if _trace_is_critical(trace):
        return True
    rate = float(getattr(config, "EXECUTION_TRACE_SAMPLE_RATE", 0.10) or 0.10)
    if rate >= 1.0:
        return True
    if rate <= 0.0:
        return False
    global _trace_sample_counter
    _trace_sample_counter += 1
    import random

    return random.random() < rate


def _persist_trace_line(trace: dict[str, Any]) -> None:
    if not bool(getattr(config, "SHADOW_EXECUTION_TRACE_PERSIST", True)):
        return
    if not _should_persist_trace(trace):
        return
    try:
        _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        global _TRACE_CHECK_COUNTER
        _TRACE_CHECK_COUNTER += 1
        if _TRACE_CHECK_COUNTER % 500 == 0:
            try:
                if _LOG_PATH.exists() and _LOG_PATH.stat().st_size > _MAX_TRACE_BYTES:
                    rotated = _LOG_PATH.with_suffix(".log.1")
                    if rotated.exists():
                        rotated.unlink()
                    _LOG_PATH.rename(rotated)
                    log.info("[EXECUTION_TRACE_ROTATED] size_mb=%.1f",
                             rotated.stat().st_size / 1024 / 1024)
            except OSError:
                pass
        with open(_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(trace, default=str) + "\n")
    except OSError:
        pass


def compute_btc_threshold_modifiers(
    btc_bias: str,
    *,
    path: str = "shadow",
) -> dict[str, Any]:
    """Separate LIVE vs SHADOW BTC suppression accounting (telemetry)."""
    bias = str(btc_bias or "neutral").lower()
    live_penalty = 0.0
    shadow_penalty = 0.0
    live_block = False
    shadow_block = False

    if bias == "bearish":
        if path == "live":
            live_penalty = float(getattr(config, "BTC_BEARISH_SCORE_DEFAULT", 0.32) or 0.32)
            live_block = bool(getattr(config, "BTC_BEARISH_BLOCKS_ENTRIES", False))
        else:
            if not bool(getattr(config, "SHADOW_IGNORE_BTC_DEFENSIVE_GATE", True)):
                shadow_penalty = float(
                    getattr(config, "SHADOW_BTC_BEARISH_EDGE_PENALTY", 0.06) or 0.06
                )
            shadow_block = False
    base_thr = float(
        getattr(config, "SHADOW_CONTINUATION_THRESHOLD", 0.47) or 0.47
        if path == "shadow"
        else getattr(config, "MCE_MIN_CONTINUATION_SCORE", 0.55) or 0.55
    )
    effective = base_thr + (shadow_penalty if path == "shadow" else live_penalty)
    return {
        "btc_bias": bias,
        "path": path,
        "btc_bias_penalty": round(shadow_penalty if path == "shadow" else live_penalty, 4),
        "btc_bias_block": shadow_block if path == "shadow" else live_block,
        "base_threshold": round(base_thr, 4),
        "effective_threshold": round(effective, 4),
    }


def build_threshold_detail(sm: dict[str, Any], *, path: str = "shadow") -> dict[str, Any]:
    btc = compute_btc_threshold_modifiers(
        str(sm.get("btc_bias") or "neutral"), path=path
    )
    base = float(btc["base_threshold"])
    expl = float(getattr(config, "SHADOW_CONTINUATION_THRESHOLD", 0.47) or 0.47)
    strict = float(getattr(config, "SHADOW_CONTINUATION_THRESHOLD_STRICT", 0.50) or 0.50)
    cont = _f(sm.get("shadow_continuation_score"), _f(sm.get("continuation_score")))
    return {
        **btc,
        "continuation_score": round(cont, 4),
        "continuation_threshold_exploratory": round(expl, 4),
        "continuation_threshold_strict": round(strict, 4),
        "continuation_pass": cont >= float(btc["effective_threshold"]),
        "euphoria_penalty": _f(sm.get("euphoria_penalty")),
        "expansion_penalty": _f(sm.get("expansion_penalty")),
        "penalty_recovery": _f(sm.get("penalty_recovery_applied")),
    }


def evaluate_shadow_execution_trace(
    snap: dict[str, Any],
    *,
    policy_id: str,
    store: dict[str, Any] | None = None,
    regime_hint: str = "",
    engine: Any = None,
) -> dict[str, Any]:
    """
    Simplified shadow gate chain:
      1) hard risk veto only
      2) market quality score (merged gates)
      3) governance throttle (scaling + rate control)
    """
    from core.ml.governance_engine import compute_market_quality_score
    from core.ml.shadow_mce_calibration import attach_shadow_mce_to_snapshot
    from core.ml.shadow_policy_manager import evaluate_entry_exploration
    from core.ml import shadow_throttle as sth

    pair = str(snap.get("pair") or "")
    pre = snap.get("predictive_pre") if isinstance(snap.get("predictive_pre"), dict) else {}
    dt = snap.get("decision_trace") if isinstance(snap.get("decision_trace"), dict) else {}

    if not isinstance(snap.get("shadow_mce"), dict):
        snap = attach_shadow_mce_to_snapshot(snap, engine=engine)

    try:
        from core.ml.pipeline_context import attach_finalized_context

        attach_finalized_context(snap, policy_pass=True)
    except Exception:
        pass

    try:
        from core.ml.shadow_enqueue import shadow_eligible

        elig_ok, elig_reason, conf_block = shadow_eligible(snap)
        if not elig_ok and str(elig_reason or "").startswith("catastrophic"):
            trace_pre: dict[str, Any] = {
                "pair": str(snap.get("pair") or ""),
                "policy_id": policy_id,
                "final_allow": False,
                "final_block_reason": BlockReason.BLOCK_VETO.value,
                "policy_reason": elig_reason,
            }
            return trace_pre
    except Exception:
        elig_ok, elig_reason, conf_block = True, "eligibility_error_soft", {}

    sm = snap.get("shadow_mce") or {}
    btc_bias = str(snap.get("btc_bias") or "neutral").lower()
    thr = build_threshold_detail({**sm, "btc_bias": btc_bias}, path="shadow")
    regime = str(snap.get("regime") or dt.get("regime") or regime_hint or "UNKNOWN").upper()

    predictive_allow = _bool(pre.get("allow_entry", True))
    predictive_veto = _bool(pre.get("hard_veto"))
    predictive_conf = _f(pre.get("predictive_confidence"), _f(pre.get("combined_entry_confidence")))
    trap = _f(dt.get("trap_probability"), _f(pre.get("trap_probability")))
    exec_q = _f(dt.get("execution_quality"), _f(pre.get("execution_quality_prediction")))
    liq = _f(pre.get("liquidity_score"), exec_q)
    spread_pct = _f(snap.get("spread_pct"))

    elig_conf = _f(conf_block.get("execution_confidence")) if isinstance(conf_block, dict) else 0.0
    elig_tier = str(conf_block.get("execution_tier") or "?") if isinstance(conf_block, dict) else "?"
    elig_micro = bool(conf_block.get("micro_entry")) if isinstance(conf_block, dict) else False
    elig_size_hint = _f(conf_block.get("size_mult_hint"), 1.0) if isinstance(conf_block, dict) else 1.0

    cont_pass = thr["continuation_pass"] or _bool(
        sm.get("continuation_allow_shadow", sm.get("continuation_allow"))
    )

    trace: dict[str, Any] = {
        "pair": pair,
        "policy_id": policy_id,
        "path": "shadow",
        "governance_model": "simplified_v1",
        "predictive_allow": predictive_allow,
        "predictive_veto": predictive_veto,
        "predictive_conf": round(predictive_conf, 4),
        "continuation_score": thr["continuation_score"],
        "continuation_threshold": thr["effective_threshold"],
        "continuation_pass": cont_pass,
        "btc_bias": btc_bias,
        "btc_bias_penalty": thr["btc_bias_penalty"],
        "btc_bias_block": False,
        "regime": regime,
        "regime_block": False,
        "liquidity_pass": liq >= 0.45,
        "shadow_mce_allow": _bool(sm.get("continuation_allow_shadow", sm.get("continuation_allow"))),
        "exploration_mode": bool(getattr(config, "SHADOW_EXPLORATION_MODE", True)),
        "shadow_lab_enabled": bool(getattr(config, "SHADOW_LAB_ENABLED", True)),
        "shadow_policy_pass": False,
        "shadow_quota_pass": True,
        "cooldown_pass": True,
        "governance_pass": True,
        "final_allow": False,
        "final_block_reason": BlockReason.BLOCK_UNKNOWN.value,
        "entry_type": "REJECT",
        "execution_confidence": round(elig_conf, 4),
        "execution_tier": elig_tier,
        "shadow_eligible": bool(elig_ok),
        "live_not_blocked_by_shadow": True,
        "shadow_vs_live_gating": {
            "shadow_path": "independent",
            "live_execution_allowed": bool(dt.get("execution_allowed")),
            "live_reject_reason": str(dt.get("reject_reason") or ""),
        },
    }

    if not trace["shadow_lab_enabled"]:
        trace["final_block_reason"] = BlockReason.BLOCK_SHADOW_DISABLED.value
        return trace
    if not trace["exploration_mode"]:
        trace["final_block_reason"] = BlockReason.BLOCK_EXPLORATION_DISABLED.value
        return trace

    try:
        from core.ml.trend_conviction_filter import policy_is_active

        if not policy_is_active(policy_id):
            trace["policy_reason"] = "policy_inactive_skip"
            trace["final_block_reason"] = "policy_inactive_skip"
            trace["final_allow"] = False
            return trace
    except Exception:
        pass

    decision = evaluate_entry_exploration(policy_id, snap, regime_hint=regime)
    trace["shadow_policy_pass"] = _bool(decision.get("enter"))
    trace["policy_reason"] = str(decision.get("reason") or "")
    trace["entry_type"] = str(decision.get("entry_type") or "REJECT")

    mq = compute_market_quality_score(
        predictive_allow=predictive_allow,
        predictive_conf=predictive_conf,
        policy_pass=trace["shadow_policy_pass"],
        continuation_pass=cont_pass,
        continuation_score=thr["continuation_score"],
        regime=regime,
        btc_bias=btc_bias,
        trap=trap,
        exec_q=exec_q,
        liquidity_score=liq,
        confidence=elig_conf,
        confidence_tier=elig_tier,
    )
    trace.update(mq)
    trace["continuation_threshold_base"] = thr["base_threshold"]
    trace["continuation_threshold_exploratory"] = thr["continuation_threshold_exploratory"]
    trace["continuation_threshold_strict"] = thr["continuation_threshold_strict"]

    conv: dict[str, Any] = {}
    try:
        from core.ml.trend_conviction_filter import conviction_from_snap, apply_conviction_to_size

        conv = conviction_from_snap(
            snap,
            policy_id=policy_id,
            mq_score=_f(mq.get("market_quality_score")),
            conf_block=conf_block if isinstance(conf_block, dict) else {},
        )
        trace["trend_conviction"] = conv
        trace["conviction_score"] = conv.get("conviction_score")
        trace["trend_conviction_score"] = conv.get("trend_conviction_score")
        if conv.get("hard_block"):
            trace["final_block_reason"] = BlockReason.BLOCK_VETO.value
            trace["policy_reason"] = str(conv.get("hard_block_reason") or "catastrophic")
            trace["hard_block_reasons"] = [trace["policy_reason"]]
            return trace
    except Exception:
        pass

    # BUG FIX: STRATEGY_ONE_POSITION_PER_PAIR is a LIVE config — not for shadow.
    # When SHADOW_MULTI_POLICY_PAIR_ALLOWED=True (default), all policies can
    # independently evaluate and open positions on the same pair.
    if store is not None and not bool(getattr(config, "SHADOW_MULTI_POLICY_PAIR_ALLOWED", True)):
        from core.ml import shadow_governance as sg

        open_any, dom = sg.pair_open_any_policy(store, pair)
        if open_any and dom != policy_id:
            trace["final_block_reason"] = "pair_dominant_skip"
            trace["governance_reason"] = "pair_dominant_policy_taken"
            trace["dominant_policy"] = dom
            trace["final_allow"] = False
            return trace

    entry_conf = _f(
        decision.get("confidence") or decision.get("edge") or elig_conf,
        0.5,
    )

    throttle = sth.evaluate_shadow_throttle(
        pair,
        policy_id,
        store=store,
        stage="execution_trace",
        entry_type=trace["entry_type"],
        regime=regime,
        confidence=entry_conf,
        predictive_allow=predictive_allow,
        policy_pass=trace["shadow_policy_pass"] or (predictive_allow and mq["market_quality_score"] >= 0.45),
        confidence_tier=elig_tier,
        continuation_pass=cont_pass,
        continuation_score=thr["continuation_score"],
        btc_bias=btc_bias,
        trap=trap,
        exec_q=exec_q,
        liquidity_score=liq,
        spread_pct=spread_pct,
        hard_veto=predictive_veto,
        hard_veto_reason=str(pre.get("hard_veto_reason") or ""),
    )

    ok_th = bool(throttle.get("allow"))
    trace["cooldown_pass"] = ok_th
    trace["shadow_quota_pass"] = ok_th
    trace["throttle_reason"] = str(throttle.get("reason") or "")
    trace["throttle_effective_size"] = throttle.get("effective_size_factor")
    trace["throttle_limit_mode"] = throttle.get("limit_mode")
    trace["governance_layers"] = throttle.get("governance_layers")
    trace["market_quality_band"] = mq.get("market_quality_band")
    trace["governance_finalized"] = bool(throttle.get("governance_finalized"))
    trace["market_quality_score"] = _f(
        throttle.get("market_quality_score") or mq.get("market_quality_score")
    )

    if not ok_th and throttle.get("block_hard"):
        trace["final_block_reason"] = BlockReason.BLOCK_VETO.value
        trace["blocking_rule"] = throttle.get("blocking_rule") or throttle.get("reason")
        trace["hard_block_reasons"] = throttle.get("hard_block_reasons")
        return trace

    base_eff = _f(throttle.get("effective_size_factor"), 1.0)
    try:
        from core.ml.trend_conviction_filter import apply_conviction_to_size

        base_eff = apply_conviction_to_size(base_eff, conv)
    except Exception:
        pass
    floor = float(getattr(config, "EXECUTION_SOFT_SIZE_FLOOR", 0.25) or 0.25)
    trace["throttle_effective_size"] = max(floor, base_eff) if not throttle.get("block_hard") else 0.0

    # Shadow portfolio cap is telemetry-only by default — never blocks live execution.
    if store is not None:
        from core.ml import shadow_governance as sg

        ok_gov, why_gov = sg.can_open_shadow_position(
            store, policy_id=policy_id, pair=pair, notional_quote=1_000_000.0
        )
        trace["governance_pass"] = ok_gov
        trace["governance_reason"] = why_gov
        trace["live_not_blocked_by_shadow"] = True
        cap_hard = bool(getattr(config, "GOVERNANCE_SHADOW_PORTFOLIO_CAP_HARD", False))
        trace["governance_telemetry_only"] = not cap_hard
        if not ok_gov and cap_hard:
            trace["final_block_reason"] = BlockReason.BLOCK_GOVERNANCE.value
            trace["live_not_blocked_by_shadow"] = False
            return trace

    eff = _f(trace.get("throttle_effective_size"))
    trace["shadow_entry_score"] = round(
        _f(trace.get("conviction_score")) + _f(mq.get("market_quality_score")) * 2.0,
        4,
    )
    trace["final_allow"] = eff >= floor
    trace["final_block_reason"] = (
        BlockReason.ALLOW.value if trace["final_allow"] else "soft_size_below_floor"
    )
    trace["effective_size_factor"] = eff
    try:
        from core.ml.pipeline_context import merge_trace_finalized_context
        from core.ml.live_bridge import evaluate_live_bridge
        from core.ml.governance_trace_sync import finalize_governance_trace

        snap["shadow_execution_confidence"] = trace.get("execution_confidence")
        snap["shadow_execution_tier"] = trace.get("execution_tier")
        snap["final_allow"] = bool(trace.get("final_allow"))
        evaluate_live_bridge(snap, final_allow=trace.get("final_allow"))
        merge_trace_finalized_context(trace, snap)
        finalize_governance_trace(
            trace,
            snap=snap,
            throttle=throttle,
            mq=mq,
            decision=decision,
        )
        trace["live_allow"] = bool(snap.get("live_allow"))
        trace["final_continuation"] = _f(snap.get("final_continuation"))
        trace["final_exec_quality"] = _f(snap.get("final_exec_quality"))
    except Exception:
        pass
    return trace


def log_execution_trace(trace: dict[str, Any], *, would_enter: bool = False) -> None:
    mq = _f(trace.get("market_quality_score"))
    gov_ok = bool(trace.get("governance_finalized")) or mq > 0
    if would_enter:
        prefix = "WOULD_ENTER" if gov_ok else "PRE_GOV_TRACE"
    elif trace.get("trace_mode") and trace.get("final_allow"):
        prefix = "WOULD_ENTER" if gov_ok else "PRE_GOV_TRACE"
    else:
        prefix = "EXECUTION_TRACE"
    try:
        from core.ops.shadow_log_efficiency import (
            log_verbose_info,
            record_would_enter_event,
        )

        if prefix == "WOULD_ENTER":
            record_would_enter_event(approved=bool(trace.get("final_allow")))
        log_verbose_info(
            log,
            "[%s] pair=%s policy=%s final_allow=%s block=%s "
            "mq_score=%.3f mq_band=%s live_allow=%s live_score=%.2f pred_allow=%s policy_pass=%s "
            "quota_pass=%s cooldown_pass=%s eff_size=%.4f limit_mode=%s",
            prefix,
            trace.get("pair"),
            trace.get("policy_id"),
            trace.get("final_allow"),
            trace.get("final_block_reason"),
            _f(trace.get("market_quality_score")),
            trace.get("market_quality_band"),
            trace.get("live_allow"),
            _f(trace.get("final_live_score")),
            trace.get("predictive_allow"),
            trace.get("shadow_policy_pass"),
            trace.get("shadow_quota_pass"),
            trace.get("cooldown_pass"),
            _f(trace.get("throttle_effective_size") or trace.get("effective_size_factor")),
            trace.get("throttle_limit_mode"),
        )
    except Exception:
        pass
    push_trace(trace)


def log_policy_trace(
    store: dict[str, Any] | None,
    *,
    pair: str = "",
) -> None:
    from core.ml.policy_ranking_engine import rank_policies

    rankings = rank_policies(store)
    for row in rankings[:6]:
        log.info(
            "[POLICY_TRACE] pair=%s policy=%s trades=%s conf=%.2f raw_score=%.3f "
            "rank_score=%.3f expectancy=%+.3f open=%s",
            pair or "-",
            row.get("policy_id"),
            row.get("trade_count"),
            _f(row.get("ranking_confidence")),
            _f(row.get("raw_rank_score")),
            _f(row.get("rank_score")),
            _f(row.get("expectancy")),
            row.get("open_positions"),
        )


def aggregate_rejection_stats(traces: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    rows = traces if traces is not None else trace_buffer()
    counts: dict[str, int] = {}
    for t in rows:
        r = str(t.get("final_block_reason") or BlockReason.BLOCK_UNKNOWN.value)
        counts[r] = counts.get(r, 0) + 1
    top_rejected = sorted(
        [t for t in rows if not t.get("final_allow")],
        key=lambda x: _f(x.get("market_quality_score")),
        reverse=True,
    )[:12]
    return {
        "total": len(rows),
        "allows": sum(1 for t in rows if t.get("final_allow")),
        "block_counts": counts,
        "top_rejected": top_rejected,
    }
