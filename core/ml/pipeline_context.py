"""
Finalize scanner → shadow → live signal context on one candidate object.

Execution layers must read ``final_*`` fields, not empty defaults.
"""

from __future__ import annotations

from typing import Any

import config


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def compute_market_quality_for_snap(
    snap: dict[str, Any],
    *,
    policy_pass: bool = True,
) -> dict[str, Any]:
    from core.ml.governance_engine import compute_market_quality_score

    pre = snap.get("predictive_pre") if isinstance(snap.get("predictive_pre"), dict) else {}
    dt = snap.get("decision_trace") if isinstance(snap.get("decision_trace"), dict) else {}
    sm = snap.get("shadow_mce") if isinstance(snap.get("shadow_mce"), dict) else {}
    conf = _f(
        snap.get("shadow_execution_confidence"),
        _f(dt.get("execution_confidence"), _f(pre.get("predictive_confidence"))),
    )
    cont = _f(
        sm.get("shadow_continuation_score"),
        _f(sm.get("continuation_score"), _f(snap.get("continuation_score"))),
    )
    return compute_market_quality_score(
        predictive_allow=bool(pre.get("allow_entry", True)),
        predictive_conf=_f(pre.get("predictive_confidence"), conf),
        policy_pass=policy_pass,
        continuation_pass=cont
        >= float(getattr(config, "LIVE_CONTINUATION_THRESHOLD", 0.42) or 0.42)
        or bool(sm.get("continuation_allow_shadow")),
        continuation_score=cont,
        regime=str(snap.get("regime") or dt.get("regime") or ""),
        btc_bias=str(snap.get("btc_bias") or "neutral"),
        trap=_f(pre.get("trap_probability"), _f(dt.get("trap_probability"))),
        exec_q=_f(pre.get("execution_quality_prediction"), _f(dt.get("execution_quality"))),
        liquidity_score=_f(pre.get("liquidity_score"), _f(pre.get("execution_quality_prediction"), 0.5)),
        confidence=conf,
        confidence_tier=str(snap.get("shadow_execution_tier") or dt.get("execution_tier") or ""),
    )


def compute_live_score_for_snap(snap: dict[str, Any]) -> dict[str, Any]:
    dt = snap.get("decision_trace") if isinstance(snap.get("decision_trace"), dict) else {}
    pre = snap.get("predictive_pre") if isinstance(snap.get("predictive_pre"), dict) else {}
    sm = snap.get("shadow_mce") if isinstance(snap.get("shadow_mce"), dict) else {}
    cont = _f(
        sm.get("shadow_continuation_score"),
        _f(sm.get("continuation_score"), _f(snap.get("continuation_score"))),
    )
    conf = _f(
        snap.get("shadow_execution_confidence"),
        _f(dt.get("execution_confidence"), _f(pre.get("predictive_confidence"))),
    )
    trace = {
        "pair": snap.get("pair"),
        "regime": snap.get("regime") or dt.get("regime"),
        "_btc_bias": snap.get("btc_bias"),
        "execution_confidence": conf,
        "execution_tier": snap.get("shadow_execution_tier") or dt.get("execution_tier"),
        "predictive_confidence": _f(pre.get("predictive_confidence"), conf),
        "calibrated_confidence": _f(dt.get("calibrated_confidence"), conf),
        "final_edge_score": _f(dt.get("final_edge_score"), conf * 0.85),
        "required_edge": _f(dt.get("required_edge"), 0.45),
        "execution_quality": _f(pre.get("execution_quality_prediction"), dt.get("execution_quality")),
        "market_quality_score": _f(snap.get("final_mq_score")),
        "trap_probability": _f(pre.get("trap_probability"), dt.get("trap_probability")),
        "spread_at_entry": snap.get("spread_pct"),
        "trade_grade": str(snap.get("shadow_execution_tier") or dt.get("trade_grade") or "B"),
        "structure_snapshot": {
            "mce": {
                **sm,
                "continuation_score": cont,
                "continuation_allow": bool(
                    sm.get("continuation_allow_shadow", sm.get("continuation_allow"))
                ),
            },
            "cex": {},
        },
    }
    try:
        from core.execution.live_score_gate import compute_live_entry_score

        return compute_live_entry_score(
            trace,
            post_pred=pre,
            regime=str(snap.get("regime") or ""),
            btc_bias=str(snap.get("btc_bias") or "neutral"),
        )
    except Exception:
        return {"final_live_score": 0.0, "live_score_pass": False}


def attach_finalized_context(
    snap: dict[str, Any],
    *,
    policy_pass: bool = True,
) -> dict[str, Any]:
    """Write final_* fields on snap and nested decision_trace."""
    if not isinstance(snap, dict):
        return snap
    mq = compute_market_quality_for_snap(snap, policy_pass=policy_pass)
    snap["final_mq_score"] = _f(mq.get("market_quality_score"))
    snap["final_mq_band"] = str(mq.get("market_quality_band") or "")
    snap["market_quality_score"] = snap["final_mq_score"]
    snap["market_quality_band"] = snap["final_mq_band"]

    pre = snap.get("predictive_pre") if isinstance(snap.get("predictive_pre"), dict) else {}
    snap["final_confidence"] = _f(
        snap.get("shadow_execution_confidence"),
        _f(pre.get("predictive_confidence")),
    )

    live = compute_live_score_for_snap(snap)
    snap["final_live_score"] = _f(live.get("final_live_score"))
    snap["final_live_score_threshold"] = _f(live.get("live_score_threshold"), 4.0)
    snap["live_score_pass"] = bool(live.get("live_score_pass"))
    snap["final_continuation"] = _f(
        live.get("live_score_components", {}).get("continuation_score"),
        _f(snap.get("continuation_score")),
    )
    snap["final_exec_quality"] = _f(
        live.get("live_score_components", {}).get("liquidity_score"),
        _f(pre.get("execution_quality_prediction")),
    )

    tier = str(snap.get("shadow_execution_tier") or "").upper()
    snap["live_allow"] = bool(
        snap.get("live_allow")
        or (
            snap["live_score_pass"]
            and tier in ("A", "B")
            and bool(snap.get("final_allow") or snap.get("shadow_eligible"))
        )
        or (
            snap["final_live_score"]
            >= float(getattr(config, "LIVE_MIN_ENTRY_SCORE", 4.0) or 4.0)
            and tier in ("A", "B")
            and bool(getattr(config, "LIVE_SCORE_GATE_ENABLED", True))
            and bool(snap.get("final_allow") or snap.get("shadow_eligible"))
        )
    )

    dt = dict(snap.get("decision_trace") or {})
    dt.update(
        {
            "market_quality_score": snap["final_mq_score"],
            "market_quality_band": snap["final_mq_band"],
            "final_mq_score": snap["final_mq_score"],
            "final_mq_band": snap["final_mq_band"],
            "final_confidence": snap["final_confidence"],
            "final_live_score": snap["final_live_score"],
            "final_continuation": snap.get("final_continuation"),
            "final_exec_quality": snap.get("final_exec_quality"),
            "live_allow": snap["live_allow"],
        }
    )
    snap["decision_trace"] = dt
    return snap


def merge_trace_finalized_context(trace: dict[str, Any], snap: dict[str, Any] | None) -> dict[str, Any]:
    """Ensure execution trace logs carry finalized MQ from snap."""
    if not isinstance(trace, dict):
        return trace
    snap = snap if isinstance(snap, dict) else {}
    mq = _f(trace.get("market_quality_score"))
    if mq <= 0:
        mq = _f(snap.get("final_mq_score"), _f(snap.get("market_quality_score")))
    if mq > 0:
        trace["market_quality_score"] = mq
        trace["final_mq_score"] = mq
    band = trace.get("market_quality_band") or snap.get("final_mq_band")
    if band:
        trace["market_quality_band"] = band
        trace["final_mq_band"] = band
    if snap.get("final_live_score"):
        trace["final_live_score"] = snap["final_live_score"]
    if snap.get("final_confidence"):
        trace["final_confidence"] = _f(snap.get("final_confidence"))
    if snap.get("final_continuation"):
        trace["final_continuation"] = _f(snap.get("final_continuation"))
    if snap.get("final_exec_quality"):
        trace["final_exec_quality"] = _f(snap.get("final_exec_quality"))
    if snap.get("live_allow") is not None:
        trace["live_allow"] = bool(snap.get("live_allow"))
    return trace
