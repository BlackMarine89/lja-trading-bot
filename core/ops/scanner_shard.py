"""
Scanner sharding preparation — structure only (not active at runtime).

Future layout:
  Scanner-A / Scanner-B / Scanner-C  →  Signal Bus  →  single Execution Service
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import config

log = logging.getLogger(__name__)


@dataclass
class ScannerShardConfig:
    shard_id: str
    pair_subset: list[str] = field(default_factory=list)
    enabled: bool = False


@dataclass
class ScannerSignal:
    shard_id: str
    pair: str
    payload: dict[str, Any]
    ts: float = field(default_factory=time.time)


class SignalBus:
    """
    In-process signal bus stub. Replace with Redis/NATS when scaling >200 pairs.
    """

    def __init__(self) -> None:
        self._subscribers: list[Callable[[ScannerSignal], None]] = []

    def publish(self, signal: ScannerSignal) -> None:
        for fn in list(self._subscribers):
            try:
                fn(signal)
            except Exception:
                log.debug("[SignalBus] subscriber error", exc_info=True)

    def subscribe(self, handler: Callable[[ScannerSignal], None]) -> None:
        self._subscribers.append(handler)


@dataclass
class ScannerServiceConfig:
    """One scanner worker — evaluates pairs and emits candidates."""

    shard: ScannerShardConfig
    evaluate_fn: Optional[Callable[[str], Any]] = None


@dataclass
class ExecutionServiceConfig:
    """Single execution engine — consumes ranked signals from bus."""

    bus: SignalBus = field(default_factory=SignalBus)
    commit_fn: Optional[Callable[[dict[str, Any]], bool]] = None


def sharding_enabled() -> bool:
    return bool(getattr(config, "SCREENING_SHARD_ENABLED", False))


def build_default_shards(all_pairs: list[str], *, shard_count: int = 3) -> list[ScannerShardConfig]:
    """Split pairs into N shards for future horizontal scaling."""
    clean = [str(p).strip().upper() for p in (all_pairs or []) if str(p).strip()]
    if not clean or shard_count <= 1:
        return [ScannerShardConfig(shard_id="scanner-a", pair_subset=clean, enabled=False)]
    n = max(1, min(shard_count, len(clean)))
    chunk = max(1, (len(clean) + n - 1) // n)
    shards: list[ScannerShardConfig] = []
    for i in range(n):
        start = i * chunk
        subset = clean[start : start + chunk]
        if subset:
            shards.append(
                ScannerShardConfig(
                    shard_id=f"scanner-{chr(ord('a') + i)}",
                    pair_subset=subset,
                    enabled=False,
                )
            )
    return shards


def signal_bus_snapshot(bus: SignalBus) -> str:
    return json.dumps({"subscribers": len(bus._subscribers)})
