"""
Runtime pipeline orchestration trace — per-cycle stage visibility.
"""

from __future__ import annotations

import logging
import time
from typing import Any

log = logging.getLogger(__name__)

_CYCLE_STAGES: list[dict[str, Any]] = []


def reset_cycle_trace(cycle: int) -> None:
    global _CYCLE_STAGES
    _CYCLE_STAGES = [{"cycle": cycle, "started_at": time.time()}]


def trace_stage(
    stage_name: str,
    *,
    executed: bool,
    duration_ms: float = 0.0,
    candidate_count: int = 0,
    skip_reason: str = "",
    extra: dict[str, Any] | None = None,
) -> None:
    global _CYCLE_STAGES
    entry = {
        "stage": stage_name,
        "executed": executed,
        "duration_ms": round(duration_ms, 2),
        "candidate_count": candidate_count,
        "skip_reason": skip_reason or "",
        "extra": extra or {},
    }
    _CYCLE_STAGES.append(entry)
    log.info(
        "[RUNTIME_PIPELINE_TRACE] stage=%s executed=%s duration_ms=%.1f "
        "candidate_count=%s skip_reason=%s %s",
        stage_name,
        executed,
        duration_ms,
        candidate_count,
        skip_reason or "-",
        extra or "",
    )


def cycle_trace_summary() -> list[dict[str, Any]]:
    return list(_CYCLE_STAGES)
