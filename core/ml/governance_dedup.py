"""
Governance deduplication — one finalized governance evaluation per pair/cycle/stage.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import config

log = logging.getLogger(__name__)

_CURRENT_CYCLE: int = 0
_FINALIZED: dict[str, dict[str, Any]] = {}
_EMIT_GUARD: set[str] = set()


def begin_governance_cycle(cycle: int) -> None:
    """Clear per-cycle dedup state."""
    global _CURRENT_CYCLE, _FINALIZED, _EMIT_GUARD
    _CURRENT_CYCLE = int(cycle)
    _FINALIZED.clear()
    _EMIT_GUARD.clear()


def governance_context_id(
    pair: str,
    policy_id: str,
    *,
    stage: str = "execution",
    cycle: int | None = None,
) -> str:
    c = int(cycle if cycle is not None else _CURRENT_CYCLE)
    return f"{c}:{stage}:{policy_id}:{pair}"


def get_cached_governance(ctx_id: str) -> dict[str, Any] | None:
    row = _FINALIZED.get(ctx_id)
    if isinstance(row, dict):
        return dict(row)
    return None


def should_skip_governance_eval(ctx_id: str) -> bool:
    return ctx_id in _FINALIZED


def cache_governance_result(ctx_id: str, result: dict[str, Any]) -> dict[str, Any]:
    out = dict(result)
    out["governance_context_id"] = ctx_id
    out["governance_finalized"] = True
    _FINALIZED[ctx_id] = out
    return out


def should_skip_governance_emit(ctx_id: str) -> bool:
    if not bool(getattr(config, "GOVERNANCE_DEDUP_ENABLED", True)):
        return False
    return ctx_id in _EMIT_GUARD


def mark_governance_emitted(ctx_id: str) -> None:
    _EMIT_GUARD.add(ctx_id)


def log_governance_dedup_skip(pair: str, policy_id: str, *, stage: str = "") -> None:
    log.info(
        "[GOVERNANCE_DEDUP_SKIP] pair=%s policy=%s stage=%s cycle=%s",
        pair,
        policy_id,
        stage or "execution",
        _CURRENT_CYCLE,
    )


def log_governance_finalized(pair: str, policy_id: str, *, stage: str = "") -> None:
    try:
        from core.ops.shadow_log_efficiency import log_verbose_info

        log_verbose_info(
            log,
            "[GOVERNANCE_FINALIZED] pair=%s policy=%s stage=%s cycle=%s",
            pair,
            policy_id,
            stage or "execution",
            _CURRENT_CYCLE,
        )
    except Exception:
        pass


def throttle_from_trace(trace: dict[str, Any]) -> dict[str, Any] | None:
    """Rebuild throttle/governance dict from finalized execution trace (skip re-eval)."""
    if not isinstance(trace, dict):
        return None
    if not trace.get("governance_finalized") and _f(trace.get("market_quality_score")) <= 0:
        return None
    eff = trace.get("throttle_effective_size")
    if eff is None and trace.get("effective_size_factor") is None:
        return None
    allow = bool(trace.get("final_allow", trace.get("cooldown_pass", True)))
    return {
        "pair": trace.get("pair"),
        "policy_id": trace.get("policy_id"),
        "allow": allow and not trace.get("block_hard"),
        "reason": trace.get("throttle_reason") or ("ok_governance" if allow else "trace_block"),
        "block_hard": bool(trace.get("block_hard")),
        "effective_size_factor": _f(eff or trace.get("effective_size_factor"), 1.0),
        "size_factor": _f(trace.get("throttle_effective_size"), 1.0),
        "exposure_tier": trace.get("exposure_tier") or "FULL",
        "limit_mode": trace.get("throttle_limit_mode") or "ALLOW",
        "market_quality_score": _f(trace.get("market_quality_score")),
        "market_quality_band": trace.get("market_quality_band"),
        "rate_pacing_mult": _f(trace.get("rate_pacing_mult"), 1.0),
        "governance_finalized": True,
        "reused_from_trace": True,
        "governance_layers": trace.get("governance_layers") or {},
    }


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d
