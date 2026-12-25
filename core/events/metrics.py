"""Event discovery timing metrics."""

from __future__ import annotations

import statistics
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any


@dataclass
class EventMetrics:
    tick_durations_ms: deque[float] = field(default_factory=lambda: deque(maxlen=128))
    filter_durations_ms: deque[float] = field(default_factory=lambda: deque(maxlen=128))
    events_created: int = 0
    events_expired: int = 0
    last_tick_ts: float = 0.0
    last_filter_ts: float = 0.0
    cycles_run: int = 0

    def record_tick(self, duration_ms: float, *, events_n: int) -> None:
        self.tick_durations_ms.append(duration_ms)
        self.events_created += int(events_n)
        self.last_tick_ts = time.time()
        self.cycles_run += 1

    def record_filter(self, duration_ms: float) -> None:
        self.filter_durations_ms.append(duration_ms)
        self.last_filter_ts = time.time()

    def record_expired(self, n: int) -> None:
        self.events_expired += int(n)

    def snapshot(self) -> dict[str, Any]:
        def _stats(d: deque[float]) -> dict[str, float]:
            if not d:
                return {"n": 0, "p50_ms": 0.0, "p90_ms": 0.0}
            vals = sorted(d)
            return {
                "n": len(vals),
                "p50_ms": round(statistics.median(vals), 2),
                "p90_ms": round(vals[int(len(vals) * 0.9)], 2),
            }

        return {
            "cycles_run": self.cycles_run,
            "events_created": self.events_created,
            "events_expired": self.events_expired,
            "tick": _stats(self.tick_durations_ms),
            "fast_filter": _stats(self.filter_durations_ms),
            "last_tick_ts": self.last_tick_ts,
            "last_filter_ts": self.last_filter_ts,
        }
