"""MarketEvent dataclass — V4 event object schema."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field, asdict
from typing import Any

from core.events.event_taxonomy import (
    DEFAULT_EXPIRY_SEC,
    EVENT_EXPIRY_SEC,
    EVENT_STRATEGY_HINT,
    EVENT_TYPE_URGENCY,
)


def _new_id() -> str:
    return uuid.uuid4().hex[:16]


@dataclass
class MarketEvent:
    event_id: str = field(default_factory=_new_id)
    timestamp: float = field(default_factory=time.time)
    pair: str = ""
    event_type: str = ""
    strength: float = 0.0
    priority: float = 0.0
    confidence: float = 0.0
    expected_edge: float = 0.0
    expiry_time: float = 0.0
    strategy_candidate: str = ""
    market_regime: str = ""
    session: str = ""
    btc_bias: str = "neutral"
    metadata: dict[str, Any] = field(default_factory=dict)
    lifecycle_state: str = "created"

    def __post_init__(self) -> None:
        if not self.expiry_time and self.event_type:
            ttl = float(EVENT_EXPIRY_SEC.get(self.event_type, DEFAULT_EXPIRY_SEC))
            self.expiry_time = self.timestamp + ttl
        if not self.strategy_candidate and self.event_type:
            self.strategy_candidate = EVENT_STRATEGY_HINT.get(self.event_type, "")

    @property
    def age_s(self) -> float:
        return max(0.0, time.time() - self.timestamp)

    @property
    def is_expired(self) -> bool:
        return time.time() >= float(self.expiry_time or 0)

    @property
    def freshness(self) -> float:
        ttl = max(1.0, float(self.expiry_time or 0) - self.timestamp)
        return max(0.0, 1.0 - self.age_s / ttl)

    def compute_priority(
        self,
        *,
        session_mult: float = 1.0,
        regime_mult: float = 1.0,
    ) -> float:
        urgency = float(EVENT_TYPE_URGENCY.get(self.event_type, 0.5))
        self.priority = round(
            0.30 * self.freshness
            + 0.25 * min(1.0, max(0.0, self.strength))
            + 0.25 * min(1.0, max(0.0, self.expected_edge))
            + 0.10 * urgency
            + 0.10 * min(1.0, session_mult * regime_mult),
            4,
        )
        return self.priority

    def to_dict(self) -> dict[str, Any]:
        row = asdict(self)
        row["age_s"] = round(self.age_s, 2)
        row["freshness"] = round(self.freshness, 3)
        row["is_expired"] = self.is_expired
        return row

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MarketEvent":
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        kwargs = {k: v for k, v in data.items() if k in known}
        return cls(**kwargs)
