"""
Cycle performance monitor — timing diagnostics for main loop variability.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from typing import Any

import config
from core.ops.structured_logging import log_event

log = logging.getLogger(__name__)

_HISTORY: deque[float] = deque(maxlen=64)


def record_cycle_duration(cycle: int, duration_s: float) -> dict[str, Any]:
    _HISTORY.append(float(duration_s))
    hist = list(_HISTORY)
    avg = sum(hist) / max(1, len(hist))
    mx = max(hist) if hist else 0.0
    mn = min(hist) if hist else 0.0
    warn_thresh = float(getattr(config, "CYCLE_WARN_DURATION_S", 12) or 12)
    stats = {
        "cycle": int(cycle),
        "duration_s": round(duration_s, 3),
        "avg_s": round(avg, 3),
        "max_s": round(mx, 3),
        "min_s": round(mn, 3),
        "samples": len(hist),
        "slow": duration_s >= warn_thresh,
    }
    if duration_s >= warn_thresh or int(cycle) % 20 == 0:
        log.info(
            "[CYCLE_TIMING] cycle=%s duration=%.2fs avg=%.2fs max=%.2fs",
            cycle,
            duration_s,
            avg,
            mx,
        )
        log_event(
            "system",
            "cycle_timing",
            f"duration={duration_s:.2f}s",
            cycle=cycle,
            avg=round(avg, 2),
        )
    return stats
