"""Priority queue for market events — freshness × strength × edge."""

from __future__ import annotations

import heapq
import logging
import threading
import time
from typing import Any

import config

from core.events.event_object import MarketEvent

log = logging.getLogger(__name__)


class EventPriorityQueue:
    def __init__(self, max_size: int | None = None) -> None:
        self._lock = threading.RLock()
        self._max_size = max(
            10,
            int(max_size or getattr(config, "EVENT_PRIORITY_QUEUE_MAX", 200) or 200),
        )
        self._heap: list[tuple[float, float, str, MarketEvent]] = []
        self._by_key: dict[tuple[str, str], MarketEvent] = {}
        self._expired_count = 0

    def _dedupe_key(self, event: MarketEvent) -> tuple[str, str]:
        return (str(event.pair), str(event.event_type))

    def push(self, event: MarketEvent) -> bool:
        if not event.pair or not event.event_type:
            return False
        event.compute_priority()
        key = self._dedupe_key(event)
        with self._lock:
            existing = self._by_key.get(key)
            if existing is not None:
                if event.strength < existing.strength * 1.15 and not event.is_expired:
                    return False
            self._by_key[key] = event
            heapq.heappush(self._heap, (-event.priority, event.timestamp, event.event_id, event))
            self._trim()
        return True

    def _trim(self) -> None:
        while len(self._by_key) > self._max_size:
            self._sweep_expired(force_drop_oldest=True)

    def pop_top(self, n: int = 5) -> list[MarketEvent]:
        self._sweep_expired()
        n = max(0, int(n))
        out: list[MarketEvent] = []
        seen: set[str] = set()
        with self._lock:
            heap_copy = list(self._heap)
            heap_copy.sort(key=lambda x: (-x[0], x[1]))
            for _, _, eid, ev in heap_copy:
                if ev.is_expired:
                    continue
                if eid in seen:
                    continue
                seen.add(eid)
                out.append(ev)
                if len(out) >= n:
                    break
        return out

    def all_active(self) -> list[MarketEvent]:
        self._sweep_expired()
        with self._lock:
            active = [ev for ev in self._by_key.values() if not ev.is_expired]
        active.sort(key=lambda e: -e.priority)
        return active

    def _sweep_expired(self, *, force_drop_oldest: bool = False) -> int:
        removed = 0
        with self._lock:
            if force_drop_oldest and self._by_key:
                oldest = min(self._by_key.values(), key=lambda e: e.priority)
                self._by_key.pop(self._dedupe_key(oldest), None)
                removed += 1
                self._expired_count += 1
            expired_keys = [k for k, ev in self._by_key.items() if ev.is_expired]
            for k in expired_keys:
                self._by_key.pop(k, None)
                removed += 1
                self._expired_count += 1
            if expired_keys or force_drop_oldest:
                self._rebuild_heap()
        return removed

    def _rebuild_heap(self) -> None:
        self._heap = []
        for ev in self._by_key.values():
            ev.compute_priority()
            heapq.heappush(self._heap, (-ev.priority, ev.timestamp, ev.event_id, ev))

    def stats(self) -> dict[str, Any]:
        with self._lock:
            active = len(self._by_key)
        return {
            "active": active,
            "max_size": self._max_size,
            "expired_total": self._expired_count,
        }
