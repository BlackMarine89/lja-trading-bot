"""
Microstructure hard gate for live entry (Jun 2026 final_score audit).

trap_at_entry, exec_quality_at_entry, and spread_at_entry showed AUC > 0.61 vs
final_score_open AUC ~0.48. Live commits require minimum execution quality.
"""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)


def microstructure_gate_enabled() -> bool:
    return bool(getattr(config, "MICROSTRUCTURE_ENTRY_GATE_ENABLED", True))


def _f(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else default
    except (TypeError, ValueError):
        return default


def _resolve_metrics(
    signal: Any,
    decision_trace: dict[str, Any] | None = None,
) -> tuple[float, float, float]:
    trap = _f(getattr(signal, "trap_at_entry", 0))
    exec_q = _f(getattr(signal, "exec_quality_at_entry", 0))
    spread = _f(getattr(signal, "spread_at_entry", 0))
    trace = decision_trace if isinstance(decision_trace, dict) else {}
    if trap <= 0:
        trap = _f(trace.get("trap_probability"))
    if exec_q <= 0:
        exec_q = _f(
            trace.get("execution_quality")
            or trace.get("execution_quality_prediction")
            or trace.get("exec_quality_at_entry")
        )
    if spread <= 0:
        spread = _f(trace.get("spread_at_entry") or trace.get("spread_pct"))
    return trap, exec_q, spread


def microstructure_blocks_entry(
    signal: Any,
    decision_trace: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """
    Return (blocked, reason). Shadow paths are unaffected — call from live_commit only.
    """
    if not microstructure_gate_enabled():
        return False, ""

    trap, exec_q, spread = _resolve_metrics(signal, decision_trace)
    require = bool(getattr(config, "MICROSTRUCTURE_REQUIRE_POPULATED", True))
    base_min_exec = float(getattr(config, "MICROSTRUCTURE_MIN_EXEC_QUALITY", 0.35) or 0.35)
    max_trap = float(getattr(config, "MICROSTRUCTURE_MAX_TRAP", 0.45) or 0.45)
    max_spread = float(getattr(config, "MICROSTRUCTURE_MAX_SPREAD_PCT", 0.12) or 0.12)

    pair = str(getattr(signal, "pair", "") or "")
    min_exec = base_min_exec
    try:
        from core.intelligence.adaptive_pair_entry_profile import combined_execution_gate_thresholds

        _conf_thr, _eq_thr, min_exec, gate_detail = combined_execution_gate_thresholds(
            pair,
            base_min_conf=float(getattr(config, "EXEC_CONF_HARD_REJECT", 0.48) or 0.48),
            base_min_exec_q=float(getattr(config, "SPECULATIVE_MIN_EXEC_Q", 0.48) or 0.48),
            base_micro_exec=base_min_exec,
        )
        if isinstance(decision_trace, dict):
            decision_trace["execution_gate_thresholds"] = gate_detail
    except Exception:
        pass

    if require and exec_q <= 0 and trap <= 0:
        return True, "microstructure_unpopulated"

    if exec_q > 0 and exec_q < min_exec:
        return True, f"microstructure_exec_quality_low:{exec_q:.3f}<{min_exec:.3f}"

    if trap > max_trap:
        return True, f"microstructure_trap_high:{trap:.3f}>{max_trap:.3f}"

    if spread > 0 and spread > max_spread:
        return True, f"microstructure_spread_wide:{spread:.3f}>{max_spread:.3f}"

    return False, ""
