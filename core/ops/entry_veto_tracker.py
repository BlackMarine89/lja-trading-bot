"""
Centralized entry veto observability — unified rejection tracking across
scanner → enqueue → dequeue → policy evaluation → throttle → governance → commit.

Passive counters and structured logs only. No execution mutations.
Thread-safe via dict-level atomic updates (GIL-protected single-writer).
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from typing import Any

import config

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# In-memory rolling state (survives hot-reload of other modules)
# ---------------------------------------------------------------------------

_veto_stats: dict[str, int] = defaultdict(int)
_cycle_stats: dict[str, Any] = {
    "cycle": 0,
    "candidates": 0,
    "dequeued": 0,
    "policy_pass": 0,
    "throttle_pass": 0,
    "governance_pass": 0,
    "commit_pass": 0,
    "vetoes_total": 0,
    "entries_total": 0,
    "last_entry_ts": 0.0,
    "last_veto_ts": 0.0,
}
_pipeline_traces: list[dict[str, Any]] = []
_PIPELINE_TRACE_CAP = 120
_entry_frequency: dict[str, Any] = {
    "window_start": time.time(),
    "window_entries": 0,
    "window_vetoes": 0,
    "window_candidates": 0,
    "avg_queue_latency_ms": 0.0,
    "latency_samples": 0,
}

# Canonical veto reason categories
VETO_CATEGORIES = (
    "weak_expectancy",
    "trend_decay",
    "confidence_low",
    "liq_fail",
    "portfolio_heat",
    "regime_block",
    "cooldown",
    "throttle_hard",
    "governance_slot",
    "governance_rotation",
    "capital_insufficient",
    "notional_below_min",
    "pair_already_open",
    "price_sanity",
    "catastrophic_veto",
    "policy_disabled",
    "qty_zero",
    "other",
)


def _classify_veto(raw_reason: str) -> str:
    """Map free-form rejection string to canonical category."""
    r = str(raw_reason or "").lower()
    if not r or r == "-":
        return "other"
    if "disabled" in r or "inactive" in r:
        return "policy_disabled"
    if "continuation_below_floor" in r:
        return "trend_decay"
    if any(k in r for k in ("expectancy", "continuation", "mce", "edge_below", "edge_grade")):
        return "weak_expectancy"
    if any(k in r for k in ("trend_decay", "conviction", "trend_mode")):
        return "trend_decay"
    if any(k in r for k in ("confidence", "conf_below", "adaptive_reject", "soft_size")):
        return "confidence_low"
    if any(k in r for k in ("liq", "liquidity", "spread", "deploy_liquidity")):
        return "liq_fail"
    if any(k in r for k in ("catastrophic", "hard_veto")):
        return "catastrophic_veto"
    if any(k in r for k in ("heat", "compression", "drawdown", "dd_")):
        return "portfolio_heat"
    if any(k in r for k in ("regime", "low_participation")):
        return "regime_block"
    if any(k in r for k in ("cooldown", "pair_lock", "session_lock", "rate_limit")):
        return "cooldown"
    if any(k in r for k in ("throttle", "hard_block", "block_hard")):
        return "throttle_hard"
    if any(k in r for k in ("governance", "slot", "capacity")):
        return "governance_slot"
    if "rotation" in r:
        return "governance_rotation"
    if any(k in r for k in ("capital", "cash_below", "insufficient")):
        return "capital_insufficient"
    if any(k in r for k in ("notional", "min_notional", "absolute_floor")):
        return "notional_below_min"
    if "pair_already" in r or "pair_dominant" in r or "pair_open" in r:
        return "pair_already_open"
    if any(k in r for k in ("price_sanity", "synthetic", "invalid_price")):
        return "price_sanity"
    if "qty" in r and "zero" in r:
        return "qty_zero"
    return "other"


# ---------------------------------------------------------------------------
# Core recording API — called from instrumented paths
# ---------------------------------------------------------------------------

def begin_cycle(cycle: int) -> None:
    """Reset per-cycle counters. Call once at start of shadow_lab tick."""
    _cycle_stats["cycle"] = cycle
    _cycle_stats["candidates"] = 0
    _cycle_stats["dequeued"] = 0
    _cycle_stats["policy_pass"] = 0
    _cycle_stats["throttle_pass"] = 0
    _cycle_stats["governance_pass"] = 0
    _cycle_stats["commit_pass"] = 0


def record_candidate(pair: str) -> None:
    """A snapshot was dequeued for evaluation."""
    _cycle_stats["candidates"] += 1
    _cycle_stats["dequeued"] += 1
    _entry_frequency["window_candidates"] += 1


def record_policy_pass(pair: str, policy_id: str) -> None:
    _cycle_stats["policy_pass"] += 1


def record_throttle_pass(pair: str, policy_id: str) -> None:
    _cycle_stats["throttle_pass"] += 1


def record_governance_pass(pair: str, policy_id: str) -> None:
    _cycle_stats["governance_pass"] += 1


def record_entry(pair: str, policy_id: str) -> None:
    """Successful position open."""
    _cycle_stats["commit_pass"] += 1
    _cycle_stats["entries_total"] += 1
    _cycle_stats["last_entry_ts"] = time.time()
    _entry_frequency["window_entries"] += 1


def record_queue_latency_ms(latency_ms: float) -> None:
    """Track time between enqueue and dequeue evaluation."""
    n = _entry_frequency["latency_samples"]
    avg = _entry_frequency["avg_queue_latency_ms"]
    _entry_frequency["avg_queue_latency_ms"] = (avg * n + latency_ms) / (n + 1)
    _entry_frequency["latency_samples"] = n + 1


def record_veto(
    *,
    pair: str,
    policy_id: str = "",
    strategy: str = "",
    reason: str,
    stage: str = "unknown",
    score: float = 0.0,
    threshold: float = 0.0,
    regime: str = "",
    btc_bias: str = "",
    confidence: float = 0.0,
    expectancy: float = 0.0,
    mode: str = "shadow",
    extra: dict[str, Any] | None = None,
) -> None:
    """
    Central veto recorder — EVERY rejection path must call this.
    Emits [ENTRY_VETO] structured log + increments rolling counters.
    """
    cat = _classify_veto(reason)
    _veto_stats[cat] += 1
    _cycle_stats["vetoes_total"] += 1
    _cycle_stats["last_veto_ts"] = time.time()
    _entry_frequency["window_vetoes"] += 1

    try:
        from core.ops.shadow_log_efficiency import record_veto_category

        record_veto_category(cat)
    except Exception:
        pass

    try:
        from core.ops.shadow_log_efficiency import log_verbose_info

        log_verbose_info(
            log,
            "[ENTRY_VETO] pair=%s strategy=%s reason=%s category=%s stage=%s "
            "score=%.4f threshold=%.4f regime=%s btc_bias=%s confidence=%.4f "
            "expectancy=%.4f mode=%s policy=%s",
            pair,
            strategy or policy_id or "-",
            reason,
            cat,
            stage,
            float(score or 0),
            float(threshold or 0),
            regime or "-",
            btc_bias or "-",
            float(confidence or 0),
            float(expectancy or 0),
            mode,
            policy_id or "-",
        )
    except Exception:
        log.info(
            "[ENTRY_VETO] pair=%s strategy=%s reason=%s category=%s",
            pair,
            strategy or policy_id or "-",
            reason,
            cat,
        )


def record_pipeline_trace(
    *,
    pair: str,
    policy_id: str = "",
    scanner: bool = False,
    enqueue: bool = False,
    dequeue: bool = False,
    validation: bool = False,
    policy_pass: bool = False,
    throttle_pass: bool = False,
    governance_pass: bool = False,
    capital_pass: bool = False,
    expectancy_pass: bool = False,
    commit_pass: bool | None = None,
    final_commit: bool = False,
    reject_reason: str = "",
    commit_reason: str = "",
    approved: bool = False,
    veto: str = "",
    mode: str = "shadow",
) -> None:
    """
    End-to-end pipeline trace — emits [ENTRY_PIPELINE] structured log.
    Captures the exact stage where signal was lost.
    """
    resolved_commit = final_commit if commit_pass is None else bool(commit_pass)
    resolved_commit_reason = str(commit_reason or reject_reason or veto or "-")
    trace = {
        "pair": pair,
        "policy_id": policy_id,
        "scanner": scanner,
        "enqueue": enqueue,
        "dequeue": dequeue,
        "validation": validation,
        "policy_pass": policy_pass,
        "throttle_pass": throttle_pass,
        "governance_pass": governance_pass,
        "capital_pass": capital_pass,
        "expectancy_pass": expectancy_pass,
        "commit_pass": resolved_commit,
        "final_commit": final_commit,
        "reject_reason": reject_reason or veto or "-",
        "commit_reason": resolved_commit_reason,
        "approved": approved,
        "veto": veto or "-",
        "mode": mode,
        "ts": time.time(),
    }
    _pipeline_traces.append(trace)
    if len(_pipeline_traces) > _PIPELINE_TRACE_CAP:
        del _pipeline_traces[: len(_pipeline_traces) - _PIPELINE_TRACE_CAP]

    try:
        from core.ops.shadow_log_efficiency import log_verbose_info

        log_verbose_info(
            log,
            "[ENTRY_PIPELINE] candidate=%s policy=%s policy_pass=%s throttle_pass=%s "
            "governance_pass=%s capital_pass=%s expectancy_pass=%s commit_pass=%s "
            "final_commit=%s reject_reason=%s commit_reason=%s scanner=%s enqueue=%s "
            "dequeue=%s validation=%s approved=%s mode=%s",
            pair,
            policy_id or "-",
            policy_pass,
            throttle_pass,
            governance_pass,
            capital_pass,
            expectancy_pass,
            resolved_commit,
            final_commit,
            reject_reason or veto or "-",
            resolved_commit_reason,
            scanner,
            enqueue,
            dequeue,
            validation,
            approved,
            mode,
        )
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Cycle summary — call at end of shadow_lab tick
# ---------------------------------------------------------------------------

def emit_cycle_summary(cycle: int) -> dict[str, Any]:
    """
    Emit [ENTRY_VETO_STATS] and [ENTRY_FREQUENCY] at end of tick.
    Returns snapshot dict for dashboard consumption.
    """
    dist = dict(_veto_stats)
    total = sum(dist.values())
    top = max(dist, key=dist.get, default="-") if dist else "-"

    log.info(
        "[ENTRY_VETO_STATS] cycle=%s total=%s top_reason=%s distribution=%s",
        cycle,
        total,
        top,
        dist,
    )

    cs = dict(_cycle_stats)
    candidates = max(cs.get("candidates", 0), 1)
    approvals = cs.get("commit_pass", 0)
    vetoes_cycle = cs.get("vetoes_total", 0)
    veto_ratio = vetoes_cycle / max(vetoes_cycle + approvals, 1)
    conversion = approvals / candidates

    window_s = max(time.time() - _entry_frequency["window_start"], 1.0)
    freq = {
        "candidates_this_cycle": cs.get("candidates", 0),
        "approvals_this_cycle": approvals,
        "vetoes_this_cycle": vetoes_cycle,
        "veto_ratio": round(veto_ratio, 4),
        "entry_conversion_rate": round(conversion, 4),
        "pipeline_funnel": {
            "dequeued": cs.get("dequeued", 0),
            "policy_pass": cs.get("policy_pass", 0),
            "throttle_pass": cs.get("throttle_pass", 0),
            "governance_pass": cs.get("governance_pass", 0),
            "committed": approvals,
        },
        "rolling_entries": _entry_frequency.get("window_entries", 0),
        "rolling_vetoes": _entry_frequency.get("window_vetoes", 0),
        "rolling_candidates": _entry_frequency.get("window_candidates", 0),
        "avg_queue_latency_ms": round(_entry_frequency.get("avg_queue_latency_ms", 0), 1),
        "window_elapsed_s": round(window_s, 0),
    }

    log.info(
        "[ENTRY_FREQUENCY] cycle=%s candidates=%s approvals=%s "
        "veto_ratio=%.4f conversion=%.4f avg_latency=%.0fms "
        "funnel=%s",
        cycle,
        freq["candidates_this_cycle"],
        freq["approvals_this_cycle"],
        freq["veto_ratio"],
        freq["entry_conversion_rate"],
        freq["avg_queue_latency_ms"],
        freq["pipeline_funnel"],
    )

    return {
        "veto_distribution": dist,
        "veto_total": total,
        "top_veto_reason": top,
        "frequency": freq,
        "cycle_stats": cs,
    }


def get_recent_pipeline_traces(n: int = 20) -> list[dict[str, Any]]:
    """Dashboard accessor."""
    return list(_pipeline_traces[-n:])


def get_veto_stats() -> dict[str, int]:
    return dict(_veto_stats)


def reset_frequency_window() -> None:
    """Call periodically (e.g. every 100 cycles) to prevent counter overflow."""
    _entry_frequency["window_start"] = time.time()
    _entry_frequency["window_entries"] = 0
    _entry_frequency["window_vetoes"] = 0
    _entry_frequency["window_candidates"] = 0
    _entry_frequency["latency_samples"] = 0
    _entry_frequency["avg_queue_latency_ms"] = 0.0


# ---------------------------------------------------------------------------
# Shadow adaptive threshold (optional experimental mode)
# ---------------------------------------------------------------------------

def compute_adaptive_threshold(
    base_threshold: float,
    *,
    queue_healthy: bool = True,
    entries_last_n_cycles: int = 0,
    cycle: int = 0,
) -> tuple[float, bool, str]:
    """
    SHADOW-ONLY adaptive threshold reduction.

    Only activates when SHADOW_ADAPTIVE_THRESHOLD=true.
    NEVER applied to live trading paths.

    Returns (adjusted_threshold, was_adjusted, reason).
    """
    if not bool(getattr(config, "SHADOW_ADAPTIVE_THRESHOLD", False)):
        return base_threshold, False, "disabled"

    max_reduction = float(
        getattr(config, "SHADOW_ADAPTIVE_THRESHOLD_MAX_REDUCTION", 0.4) or 0.4
    )
    hard_floor = float(
        getattr(config, "SHADOW_ADAPTIVE_THRESHOLD_FLOOR", 3.0) or 3.0
    )
    low_entry_threshold = int(
        getattr(config, "SHADOW_ADAPTIVE_LOW_ENTRY_CYCLES", 5) or 5
    )

    reason = "no_adjustment_needed"
    adjusted = base_threshold

    if queue_healthy and entries_last_n_cycles < low_entry_threshold:
        reduction = min(max_reduction, base_threshold - hard_floor)
        if reduction > 0:
            adjusted = max(hard_floor, base_threshold - reduction)
            reason = "low_entry_frequency"
            log.info(
                "[ADAPTIVE_THRESHOLD] base=%.2f adjusted=%.2f reduction=%.2f "
                "reason=%s entries_recent=%s cycle=%s",
                base_threshold,
                adjusted,
                reduction,
                reason,
                entries_last_n_cycles,
                cycle,
            )
            return adjusted, True, reason

    return adjusted, False, reason
