"""Thread-safe cache for Binance user-data websocket (account / orders)."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

Listener = Callable[[str, dict[str, Any]], None]


@dataclass
class CachedSnapshot:
    data: dict[str, Any] = field(default_factory=dict)
    updated_at: float = 0.0


class BinanceWsCache:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._wallet: CachedSnapshot | None = None
        self._orders: dict[str, CachedSnapshot] = {}
        self._executions: list[dict[str, Any]] = []
        self._listeners: list[Listener] = []
        self._last_event_ts = 0.0

    def register_listener(self, cb: Listener) -> None:
        with self._lock:
            if cb not in self._listeners:
                self._listeners.append(cb)

    def _emit(self, kind: str, payload: dict[str, Any]) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(kind, payload)
            except Exception:
                pass

    def update_wallet(self, payload: dict[str, Any]) -> None:
        now = time.time()
        with self._lock:
            self._wallet = CachedSnapshot(data=dict(payload), updated_at=now)
            self._last_event_ts = now
        self._emit("wallet", dict(payload))

    def update_order(self, row: dict[str, Any]) -> None:
        oid = str(row.get("orderId") or row.get("i") or "")
        if not oid:
            return
        now = time.time()
        with self._lock:
            self._orders[oid] = CachedSnapshot(data=dict(row), updated_at=now)
            self._last_event_ts = now
        self._emit("order", dict(row))

    def update_execution(self, row: dict[str, Any]) -> None:
        now = time.time()
        with self._lock:
            self._executions.append(dict(row))
            if len(self._executions) > 500:
                self._executions = self._executions[-500:]
            self._last_event_ts = now
        self._emit("execution", dict(row))

    def get_wallet(self) -> CachedSnapshot | None:
        with self._lock:
            return self._wallet

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "orders": len(self._orders),
                "executions": len(self._executions),
                "last_event_ts": self._last_event_ts,
            }
