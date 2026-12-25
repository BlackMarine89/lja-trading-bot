"""
Governance telemetry → execution_trace — final hydration only (no premature sync).
"""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _bool(x: Any, default: bool = False) -> bool:
    if x is None:
        return default
    return bool(x)


def _hydrate_trace_fields(
    trace: dict[str, Any],
    *,
    snap: dict[str, Any] | None = None,
    throttle: dict[str, Any] | None = None,
    mq: dict[str, Any] | None = None,
    decision: dict[str, Any] | None = None,
) -> bool:
    """Fill trace fields in-place. Returns True if governance is materially complete."""
    snap = snap if isinstance(snap, dict) else {}
    throttle = throttle if isinstance(throttle, dict) else {}
    mq = mq if isinstance(mq, dict) else {}
    decision = decision if isinstance(decision, dict) else {}

    mq_score = _f(trace.get("market_quality_score"))
    if mq_score <= 0:
        mq_score = _f(
            trace.get("final_mq_score"),
            _f(snap.get("final_mq_score"), _f(mq.get("market_quality_score"))),
        )
    trace["market_quality_score"] = mq_score
    trace["final_mq_score"] = mq_score

    band = trace.get("market_quality_band") or trace.get("final_mq_band")
    if not band or str(band).lower() in ("unknown", "none", ""):
        band = snap.get("final_mq_band") or mq.get("market_quality_band") or ""
    trace["market_quality_band"] = band or "unknown"
    trace["final_mq_band"] = trace["market_quality_band"]

    if trace.get("shadow_policy_pass") is None:
        trace["shadow_policy_pass"] = _bool(
            decision.get("enter"),
            _bool(trace.get("final_allow"), False),
        )

    if trace.get("shadow_quota_pass") is None:
        trace["shadow_quota_pass"] = _bool(
            throttle.get("allow"),
            _bool(trace.get("cooldown_pass"), True),
        )

    if trace.get("cooldown_pass") is None:
        trace["cooldown_pass"] = _bool(throttle.get("allow"), True)

    if trace.get("live_allow") is None:
        trace["live_allow"] = _bool(snap.get("live_allow"), False)

    eff = _f(trace.get("effective_size_factor"))
    if eff <= 0:
        eff = _f(
            trace.get("throttle_effective_size"),
            _f(throttle.get("effective_size_factor"), 0.0),
        )
    trace["effective_size_factor"] = eff
    trace["throttle_effective_size"] = _f(trace.get("throttle_effective_size"), eff)

    if not trace.get("throttle_limit_mode"):
        trace["throttle_limit_mode"] = str(
            throttle.get("limit_mode") or trace.get("limit_mode") or "none"
        )

    if trace.get("predictive_allow") is None:
        pre = snap.get("predictive_pre") if isinstance(snap.get("predictive_pre"), dict) else {}
        trace["predictive_allow"] = _bool(pre.get("allow_entry"), True)

    trace["governance_finalized"] = True
    complete = mq_score > 0 and str(trace.get("market_quality_band", "")).lower() not in (
        "",
        "unknown",
        "none",
    )
    return complete


def sync_governance_to_trace(
    trace: dict[str, Any],
    *,
    snap: dict[str, Any] | None = None,
    throttle: dict[str, Any] | None = None,
    mq: dict[str, Any] | None = None,
    decision: dict[str, Any] | None = None,
    emit_log: bool = False,
) -> dict[str, Any]:
    """
    Internal hydration — does NOT log by default (avoids race with WOULD_ENTER).
    Use ``finalize_governance_trace`` at end of pipeline.
    """
    _hydrate_trace_fields(trace, snap=snap, throttle=throttle, mq=mq, decision=decision)
    if emit_log:
        _log_final_sync(trace)
    return trace


def finalize_governance_trace(
    trace: dict[str, Any],
    *,
    snap: dict[str, Any] | None = None,
    throttle: dict[str, Any] | None = None,
    mq: dict[str, Any] | None = None,
    decision: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Call ONLY after governance flow, sizing, routing, and cooldown are complete.
    Emits [GOV_TRACE_SYNC_FINAL] with final hydrated values — never placeholders.
    """
    if not isinstance(trace, dict):
        return trace
    try:
        from core.ml.pipeline_context import merge_trace_finalized_context

        if isinstance(snap, dict):
            merge_trace_finalized_context(trace, snap)
    except Exception:
        pass

    complete = _hydrate_trace_fields(
        trace, snap=snap, throttle=throttle, mq=mq, decision=decision
    )

    if not complete and isinstance(snap, dict):
        recover_trace_from_snap(trace, snap, emit_final=False)

    if _f(trace.get("market_quality_score")) > 0:
        _log_final_sync(trace)
    elif trace.get("final_allow"):
        log.info(
            "[GOV_TRACE_RECOVER] pair=%s mq_missing after finalize block=%s",
            trace.get("pair"),
            trace.get("final_block_reason"),
        )
    return trace


def _log_final_sync(trace: dict[str, Any]) -> None:
    try:
        from core.ops.shadow_log_efficiency import log_verbose_info

        log_verbose_info(
            log,
            "[GOV_TRACE_SYNC_FINAL] pair=%s policy=%s mq=%.3f band=%s live_allow=%s "
            "policy_pass=%s quota_pass=%s cooldown_pass=%s eff_size=%.4f limit_mode=%s "
            "final_allow=%s",
            trace.get("pair"),
            trace.get("policy_id"),
            _f(trace.get("market_quality_score")),
            trace.get("market_quality_band"),
            trace.get("live_allow"),
            trace.get("shadow_policy_pass"),
            trace.get("shadow_quota_pass"),
            trace.get("cooldown_pass"),
            _f(trace.get("effective_size_factor")),
            trace.get("throttle_limit_mode"),
            trace.get("final_allow"),
        )
    except Exception:
        pass


def recover_trace_from_snap(
    trace: dict[str, Any],
    snap: dict[str, Any],
    *,
    emit_final: bool = True,
) -> dict[str, Any]:
    """Fallback hydration when trace evaluated before snap was complete."""
    if not isinstance(snap, dict):
        return trace
    try:
        from core.ml.pipeline_context import attach_finalized_context, merge_trace_finalized_context

        attach_finalized_context(snap, policy_pass=True)
        merge_trace_finalized_context(trace, snap)
    except Exception:
        pass
    _hydrate_trace_fields(trace, snap=snap)
    if emit_final and _f(trace.get("market_quality_score")) > 0:
        _log_final_sync(trace)
    return trace
