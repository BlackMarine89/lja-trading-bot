"""Execution governance transparency — last decision per pair for dashboard/logs."""

from __future__ import annotations

import time
from typing import Any, Optional


def record_execution_decision(
    engine: Any,
    pair: str,
    *,
    status: str,
    reason: str,
    dominant_penalty: str = "",
    spread_pct: float = 0.0,
    spread_limit_pct: float = 0.0,
    mce_state: str = "",
    continuation_score: float = 0.0,
    extra: Optional[dict[str, Any]] = None,
) -> None:
    """Store last governance outcome on engine (best-effort)."""
    if not pair:
        return
    cache = getattr(engine, "_execution_governance", None)
    if not isinstance(cache, dict):
        cache = {}
        setattr(engine, "_execution_governance", cache)
    row = {
        "pair": pair,
        "execution_status": str(status),
        "execution_reason": str(reason),
        "dominant_penalty": str(dominant_penalty or ""),
        "spread_pct": round(float(spread_pct or 0), 4),
        "spread_limit_pct": round(float(spread_limit_pct or 0), 4),
        "mce_state": str(mce_state or ""),
        "continuation_score": round(float(continuation_score or 0), 4),
        "ts": time.time(),
    }
    if isinstance(extra, dict):
        row.update(extra)
    cache[pair] = row
    cache["_last"] = row


def build_execution_governance_snapshot(engine: Any) -> dict[str, Any]:
    cache = getattr(engine, "_execution_governance", None)
    if not isinstance(cache, dict):
        return {}
    last = cache.get("_last")
    recent = {k: v for k, v in cache.items() if k != "_last" and isinstance(v, dict)}
    return {"last": last if isinstance(last, dict) else {}, "by_pair": recent}
