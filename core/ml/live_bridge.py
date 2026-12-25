"""
Live conversion bridge — single-stage activation from finalized scores.

Shadow exploration is independent; this module authorizes LIVE commits only.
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


def _allowed_live_tiers() -> frozenset[str]:
    raw = str(getattr(config, "LIVE_ALLOWED_EXECUTION_TIERS", "A,B,C") or "A,B,C")
    parts = {p.strip().upper() for p in raw.replace(";", ",").split(",") if p.strip()}
    return frozenset(parts or {"A", "B", "C"})


def _tier_ok(tier: str, *, score: float = 0.0, threshold: float = 0.0) -> bool:
    t = str(tier or "").upper().strip()
    allowed = _allowed_live_tiers()
    if t in allowed:
        return True
    if not t or t in ("?", "-", "UNKNOWN"):
        return score >= threshold and score > 0
    return False


def is_catastrophic_candidate(
    snap: dict[str, Any],
    *,
    post_pred: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Hard safety only — liquidity/trap/exec-q catastrophic, not soft MQ/BTC vetoes."""
    pre = post_pred if isinstance(post_pred, dict) else {}
    if not pre and isinstance(snap.get("predictive_pre"), dict):
        pre = snap["predictive_pre"]
    if pre.get("hard_veto"):
        return True, str(pre.get("hard_veto_reason") or "hard_veto")
    trap = _f(pre.get("trap_probability"), _f(snap.get("trap_probability")))
    liq = _f(pre.get("liquidity_score"), _f(pre.get("execution_quality_prediction"), 0.5))
    exec_q = _f(pre.get("execution_quality_prediction"), 0.5)
    if trap >= float(getattr(config, "ADAPTIVE_TRAP_HARD_REJECT", 0.72) or 0.72):
        return True, "trap_catastrophic"
    if liq < float(getattr(config, "ADAPTIVE_LIQ_HARD_REJECT", 0.22) or 0.22):
        return True, "liquidity_catastrophic"
    if exec_q < float(getattr(config, "ADAPTIVE_EXEC_Q_HARD_REJECT", 0.25) or 0.25):
        return True, "exec_quality_catastrophic"
    return False, ""


def evaluate_live_bridge(
    snap: dict[str, Any],
    *,
    post_pred: dict[str, Any] | None = None,
    final_allow: bool | None = None,
) -> dict[str, Any]:
    """
    Direct live activation:
      final_allow + final_live_score >= threshold + tier A/B + not catastrophic.
    """
    from core.ml.pipeline_context import attach_finalized_context

    if not isinstance(snap, dict):
        return {"live_allow": False, "live_bridge_reason": "invalid_snap"}

    attach_finalized_context(snap, policy_pass=True)
    pre = post_pred if isinstance(post_pred, dict) else {}
    if not pre and isinstance(snap.get("predictive_pre"), dict):
        pre = snap["predictive_pre"]

    tier = str(
        snap.get("shadow_execution_tier")
        or snap.get("execution_tier")
        or (snap.get("decision_trace") or {}).get("execution_tier")
        or ""
    ).upper()
    score = _f(snap.get("final_live_score"))
    threshold = _f(
        snap.get("final_live_score_threshold"),
        float(getattr(config, "LIVE_MIN_ENTRY_SCORE", 4.0) or 4.0),
    )
    cat, cat_reason = is_catastrophic_candidate(snap, post_pred=pre)
    allow_flag = final_allow
    if allow_flag is None:
        allow_flag = bool(
            snap.get("final_allow")
            or snap.get("shadow_eligible")
            or snap.get("would_enter")
        )

    dt = dict(snap.get("decision_trace") or {})
    if dt.get("full_ml_lane"):
        score = _f(dt.get("full_ml_probability"), _f(dt.get("final_live_score")))
        threshold = _f(dt.get("full_ml_threshold"), _f(dt.get("final_live_score_threshold"), 0.52))
        live_allow = bool(dt.get("live_allow") or dt.get("execution_allowed"))
        snap["live_allow"] = live_allow
        snap["live_bridge_reason"] = "full_ml_lane" if live_allow else "full_ml_lane_blocked"
        snap["final_live_score"] = score
        snap["final_live_score_threshold"] = threshold
        dt["live_allow"] = live_allow
        dt["final_live_score"] = score
        dt["final_live_score_threshold"] = threshold
        snap["decision_trace"] = dt
        return {
            "live_allow": live_allow,
            "live_bridge_reason": snap["live_bridge_reason"],
            "final_live_score": score,
            "final_live_score_threshold": threshold,
            "execution_tier": tier,
            "catastrophic": cat,
        }

    reasons: list[str] = []
    if cat:
        reasons.append(cat_reason)
    if not _tier_ok(tier, score=score, threshold=threshold):
        reasons.append(f"tier_{tier or 'missing'}")
    if score + 1e-6 < threshold:
        reasons.append(f"score_{score:.2f}_lt_{threshold:.2f}")
    if not allow_flag:
        reasons.append("not_final_allow")

    live_allow = (
        bool(allow_flag)
        and _tier_ok(tier, score=score, threshold=threshold)
        and not cat
        and score + 1e-6 >= threshold
        and bool(getattr(config, "LIVE_SCORE_GATE_ENABLED", True))
    )

    snap["live_allow"] = live_allow
    snap["live_bridge_reason"] = "ok" if live_allow else ",".join(reasons) or "blocked"
    snap["final_live_score"] = score
    snap["final_live_score_threshold"] = threshold
    dt = dict(snap.get("decision_trace") or {})
    dt["live_allow"] = live_allow
    dt["final_live_score"] = score
    dt["final_mq_score"] = _f(snap.get("final_mq_score"))
    dt["final_mq_band"] = snap.get("final_mq_band")
    snap["decision_trace"] = dt
    return {
        "live_allow": live_allow,
        "live_bridge_reason": snap["live_bridge_reason"],
        "final_live_score": score,
        "final_live_score_threshold": threshold,
        "execution_tier": tier,
        "catastrophic": cat,
    }


def finalize_snap_for_live(snap: dict[str, Any], *, post_pred: dict[str, Any] | None = None) -> dict[str, Any]:
    """Call after shadow_execution_confidence/tier are set on snap."""
    snap["final_allow"] = bool(snap.get("shadow_eligible") or snap.get("final_allow"))
    evaluate_live_bridge(snap, post_pred=post_pred, final_allow=snap.get("final_allow"))
    return snap


def log_live_bridge(
    *,
    pair: str,
    shadow_candidate: bool,
    live_conversion: bool,
    commit_attempted: bool = False,
    commit_success: bool = False,
    score: float = 0.0,
    threshold: float = 0.0,
    tier: str = "",
    reason: str = "",
) -> None:
    log.info(
        "[LIVE_BRIDGE] pair=%s shadow_candidate=%s live_conversion=%s "
        "commit_attempted=%s commit_success=%s score=%.2f threshold=%.2f tier=%s reason=%s",
        pair,
        shadow_candidate,
        live_conversion,
        commit_attempted,
        commit_success,
        score,
        threshold,
        tier or "-",
        reason or "-",
    )


def enrich_decision_trace_for_live(
    trace: dict[str, Any],
    *,
    post_pred: dict[str, Any] | None = None,
    btc_bias: str = "neutral",
) -> dict[str, Any]:
    """Propagate finalized MQ + live score onto decision trace."""
    from core.ml.pipeline_context import attach_finalized_context, merge_trace_finalized_context

    pre = post_pred if isinstance(post_pred, dict) else {}
    sm = trace.get("structure_snapshot") if isinstance(trace.get("structure_snapshot"), dict) else {}
    mce = sm.get("mce") if isinstance(sm.get("mce"), dict) else {}
    snap = {
        "pair": trace.get("pair"),
        "regime": trace.get("regime"),
        "btc_bias": btc_bias or trace.get("_btc_bias"),
        "predictive_pre": pre,
        "decision_trace": trace,
        "shadow_mce": mce,
        "spread_pct": trace.get("spread_at_entry"),
        "shadow_execution_confidence": _f(
            trace.get("execution_confidence"),
            _f(trace.get("calibrated_confidence"), _f(trace.get("predictive_confidence"))),
        ),
        "shadow_execution_tier": trace.get("execution_tier"),
        "continuation_score": _f(mce.get("continuation_score")),
    }
    attach_finalized_context(snap, policy_pass=bool(trace.get("proceed_to_signal", True)))
    merge_trace_finalized_context(trace, snap)
    trace["final_confidence"] = _f(snap.get("final_confidence"))
    trace["final_continuation"] = _f(mce.get("continuation_score"), _f(pre.get("continuation_score")))
    trace["final_exec_quality"] = _f(
        trace.get("execution_quality"),
        _f(pre.get("execution_quality_prediction")),
    )
    trace["final_mq_score"] = _f(snap.get("final_mq_score"))
    trace["final_mq_band"] = snap.get("final_mq_band")
    if trace.get("full_ml_lane"):
        trace["final_live_score"] = _f(trace.get("full_ml_probability"), _f(trace.get("final_live_score")))
        trace["final_live_score_threshold"] = _f(
            trace.get("full_ml_threshold"),
            _f(trace.get("final_live_score_threshold"), min_probability_fallback()),
        )
    else:
        trace["final_live_score"] = _f(snap.get("final_live_score"))
        trace["final_live_score_threshold"] = _f(snap.get("final_live_score_threshold"), 4.0)
    return trace


def min_probability_fallback() -> float:
    try:
        from core.ml.full_ml_experiment import min_probability as _full_ml_min_prob

        return float(_full_ml_min_prob())
    except Exception:
        return 0.52


def authorize_live_execution(
    trace: dict[str, Any],
    *,
    engine: Any,
    post_pred: dict[str, Any] | None = None,
    risk: Any = None,
    force_if_score_pass: bool = False,
) -> dict[str, Any]:
    """
    Activate live path when finalized score + tier qualify.
    Keeps liquidity / catastrophic / risk checks.
    """
    if str(getattr(engine, "mode", "") or "").lower() != "live":
        return trace
    if trace.get("full_ml_lane") and (
        trace.get("full_ml_unrestricted_salvage") or trace.get("execution_allowed")
    ):
        trace["live_allow"] = True
        trace["live_bridge"] = {
            "live_allow": True,
            "live_bridge_reason": "full_ml_lane",
            "final_live_score": _f(trace.get("full_ml_probability"), _f(trace.get("final_live_score"))),
            "final_live_score_threshold": _f(
                trace.get("full_ml_threshold"), _f(trace.get("final_live_score_threshold"), 0.52)
            ),
        }
        return trace
    if not bool(getattr(config, "LIVE_BRIDGE_ENABLED", True)):
        trace["live_bridge"] = {"skipped": True}
        return trace

    trace = enrich_decision_trace_for_live(
        trace,
        post_pred=post_pred,
        btc_bias=str(trace.get("_btc_bias") or "neutral"),
    )
    snap = {
        "pair": trace.get("pair"),
        "regime": trace.get("regime"),
        "btc_bias": trace.get("_btc_bias"),
        "predictive_pre": post_pred or trace.get("_predictive_pre"),
        "decision_trace": trace,
        "shadow_execution_confidence": trace.get("execution_confidence"),
        "shadow_execution_tier": trace.get("execution_tier"),
        "final_mq_score": trace.get("final_mq_score"),
        "final_mq_band": trace.get("final_mq_band"),
        "final_live_score": trace.get("final_live_score"),
        "final_allow": bool(trace.get("execution_allowed") or trace.get("proceed_to_signal")),
    }
    bridge = evaluate_live_bridge(snap, post_pred=post_pred, final_allow=snap["final_allow"])
    trace.update(
        {
            "final_live_score": bridge["final_live_score"],
            "final_live_score_threshold": bridge["final_live_score_threshold"],
            "live_allow": bridge["live_allow"],
            "live_bridge": bridge,
        }
    )

    if not bridge["live_allow"]:
        log_live_bridge(
            pair=str(trace.get("pair") or ""),
            shadow_candidate=bool(trace.get("proceed_to_signal")),
            live_conversion=False,
            score=bridge["final_live_score"],
            threshold=bridge["final_live_score_threshold"],
            tier=str(bridge.get("execution_tier") or ""),
            reason=str(bridge.get("live_bridge_reason") or ""),
        )
        return trace

    cat, _ = is_catastrophic_candidate(snap, post_pred=post_pred)
    if cat:
        trace["live_allow"] = False
        return trace

    if risk is not None:
        ok, reason = risk.can_trade(str(trace.get("pair") or ""))
        if not ok:
            trace["live_allow"] = False
            trace["live_bridge_reason"] = f"risk_{reason}"
            log_live_bridge(
                pair=str(trace.get("pair") or ""),
                shadow_candidate=True,
                live_conversion=False,
                reason=trace["live_bridge_reason"],
            )
            return trace

    from core.intelligence.decision_pipeline import _deploy_liquidity_preflight

    liq_ok, liq_reason = _deploy_liquidity_preflight(trace, engine)
    if not liq_ok:
        trace["live_allow"] = False
        trace["live_bridge_reason"] = f"liquidity_{liq_reason}"
        log_live_bridge(
            pair=str(trace.get("pair") or ""),
            shadow_candidate=True,
            live_conversion=False,
            reason=trace["live_bridge_reason"],
        )
        return trace

    trace["live_bridge_activated"] = True
    if force_if_score_pass:
        log.debug(
            "[LIVE_BRIDGE] pair=%s live_allow=True execution_allowed=%s (not overridden)",
            trace.get("pair"),
            trace.get("execution_allowed"),
        )

    log_live_bridge(
        pair=str(trace.get("pair") or ""),
        shadow_candidate=True,
        live_conversion=True,
        score=bridge["final_live_score"],
        threshold=bridge["final_live_score_threshold"],
        tier=str(bridge.get("execution_tier") or ""),
        reason="score_gate_pass",
    )
    return trace
