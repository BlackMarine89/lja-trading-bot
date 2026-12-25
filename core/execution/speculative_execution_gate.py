"""
Speculative execution gate — SPECULATIVE grade may execute with reduced profile.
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


def evaluate_speculative_execution(
    trace: dict[str, Any],
    *,
    post_pred: dict[str, Any] | None = None,
    risk: Any = None,
    effective_open: int = 0,
) -> dict[str, Any]:
    """
    Returns execution decision dict for SPECULATIVE trades.

    SPECULATIVE is not REJECT when edge, liquidity, and veto severity permit.
    """
    pre = post_pred if isinstance(post_pred, dict) else {}
    grade = str(trace.get("trade_grade") or "")
    edge = _f(trace.get("final_edge_score"))
    required = _f(trace.get("required_edge"))
    spec_thresh = float(getattr(config, "SPECULATIVE_EXECUTION_MIN_EDGE", 0.39) or 0.39)
    veto_sev = str(trace.get("veto_severity") or "none").lower()
    exec_q = _f(trace.get("execution_quality"), _f(pre.get("execution_quality_prediction")))
    trap = _f(trace.get("trap_probability"), _f(pre.get("trap_probability")))
    port = trace.get("portfolio_risk") if isinstance(trace.get("portfolio_risk"), dict) else {}
    port_stress = _f(port.get("correlation_stress")) + _f(port.get("concentration_risk"))

    size_mult = _f(trace.get("size_mult") or trace.get("edge_size_multiplier"))
    lo = float(getattr(config, "SPECULATIVE_SIZE_MULT_MIN", 0.25) or 0.25)
    hi = float(getattr(config, "SPECULATIVE_SIZE_MULT_MAX", 0.40) or 0.40)
    size_mult = max(lo, min(hi, size_mult if size_mult > 0 else 0.35))

    out: dict[str, Any] = {
        "grade": grade,
        "final_edge": round(edge, 4),
        "required_edge": round(required, 4),
        "speculative_threshold": round(spec_thresh, 4),
        "speculative_allowed": False,
        "size_mult": round(size_mult, 4),
        "decision": "DENY",
        "deny_reason": "",
        "dominant_penalty": "",
        "tp_pct_mult": float(getattr(config, "SPECULATIVE_TP_MULT", 0.85) or 0.85),
        "sl_pct_mult": float(getattr(config, "SPECULATIVE_SL_MULT", 0.90) or 0.90),
        "max_hold_mult": float(getattr(config, "SPECULATIVE_MAX_HOLD_MULT", 0.70) or 0.70),
    }

    if grade != "SPECULATIVE":
        out["deny_reason"] = "not_speculative_grade"
        return out

    if edge + 1e-9 < spec_thresh:
        out["deny_reason"] = "edge_below_speculative_threshold"
        out["dominant_penalty"] = "low_final_edge"
        return out

    if veto_sev == "high":
        out["deny_reason"] = "veto_severity_high"
        out["dominant_penalty"] = "adaptive_veto"
        return out

    pair = str(trace.get("pair") or "")
    base_exec_q = float(getattr(config, "SPECULATIVE_MIN_EXEC_Q", 0.48) or 0.48)
    min_exec_q = base_exec_q
    try:
        from core.intelligence.adaptive_pair_entry_profile import combined_execution_gate_thresholds

        _conf_thr, min_exec_q, _micro_thr, gate_detail = combined_execution_gate_thresholds(
            pair,
            base_min_conf=float(getattr(config, "EXEC_CONF_HARD_REJECT", 0.48) or 0.48),
            base_min_exec_q=base_exec_q,
            base_micro_exec=float(
                getattr(config, "MICROSTRUCTURE_MIN_EXEC_QUALITY", 0.35) or 0.35
            ),
        )
        out["execution_gate_thresholds"] = gate_detail
    except Exception:
        pass

    if exec_q < min_exec_q:
        out["deny_reason"] = "exec_quality_low"
        out["dominant_penalty"] = "execution_quality"
        return out

    if trap >= float(getattr(config, "SPECULATIVE_MAX_TRAP", 0.58) or 0.58):
        out["deny_reason"] = "trap_elevated"
        out["dominant_penalty"] = "trap_probability"
        return out

    if port_stress >= float(getattr(config, "SPECULATIVE_MAX_PORTFOLIO_STRESS", 0.82) or 0.82):
        out["deny_reason"] = "portfolio_stress"
        out["dominant_penalty"] = "portfolio_stress"
        return out

    if pre.get("hard_veto"):
        out["deny_reason"] = str(pre.get("hard_veto_reason") or "post_hard_veto")
        out["dominant_penalty"] = "predictive_hard_veto"
        return out

    if risk is not None:
        ok, rsn = risk.can_trade(str(trace.get("pair") or ""))
        if not ok:
            out["deny_reason"] = f"risk_{rsn}"
            out["dominant_penalty"] = "risk_manager"
            return out

    max_open = int(getattr(config, "SPECULATIVE_MAX_OPEN_POSITIONS", 0) or 0)
    if max_open <= 0:
        max_open = int(getattr(config, "ASYM_GUARD_MAX_CONCURRENT_POSITIONS", 12) or 12)
    if effective_open >= max_open:
        out["deny_reason"] = "position_cap"
        out["dominant_penalty"] = "crowding"
        return out

    out["speculative_allowed"] = True
    out["decision"] = "EXECUTE_SPECULATIVE"
    out["size_mult"] = round(size_mult, 4)
    return out


def log_execution_trace(trace: dict[str, Any], spec: dict[str, Any]) -> None:
    log.info(
        "[EXECUTION_TRACE] pair=%s final_edge=%.2f required_edge=%.2f speculative_threshold=%.2f "
        "speculative_allowed=%s size_mult=%.2f decision=%s deny=%s dominant=%s",
        trace.get("pair"),
        _f(spec.get("final_edge")),
        _f(spec.get("required_edge")),
        _f(spec.get("speculative_threshold")),
        spec.get("speculative_allowed"),
        _f(spec.get("size_mult")),
        spec.get("decision"),
        spec.get("deny_reason") or "none",
        spec.get("dominant_penalty") or "none",
    )
