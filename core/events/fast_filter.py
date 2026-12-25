"""Fast filter — priority queue → 3-5 candidates in <300ms target."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

import config

from core.events.event_object import MarketEvent

log = logging.getLogger(__name__)


@dataclass
class EventCandidate:
    pair: str
    events: list[MarketEvent] = field(default_factory=list)
    composite_score: float = 0.0
    primary_event_type: str = ""
    strategy_hint: str = ""
    btc_bias: str = "neutral"
    market_regime: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "pair": self.pair,
            "composite_score": round(self.composite_score, 4),
            "primary_event_type": self.primary_event_type,
            "strategy_hint": self.strategy_hint,
            "btc_bias": self.btc_bias,
            "market_regime": self.market_regime,
            "event_count": len(self.events),
            "events": [e.to_dict() for e in self.events[:3]],
        }


class FastFilter:
    """Three-stage cascade on queued events — no REST."""

    def __init__(self) -> None:
        self._last_ms = 0.0
        self._last_candidates: list[EventCandidate] = []

    @property
    def last_duration_ms(self) -> float:
        return self._last_ms

    @property
    def last_candidates(self) -> list[EventCandidate]:
        return list(self._last_candidates)

    def run(
        self,
        events: list[MarketEvent],
        *,
        btc_bias: str = "neutral",
        max_out: int | None = None,
    ) -> list[EventCandidate]:
        t0 = time.monotonic()
        cap = max(
            1,
            int(max_out or getattr(config, "EVENT_FAST_FILTER_MAX_CANDIDATES", 5) or 5),
        )
        min_strength = float(getattr(config, "EVENT_FAST_FILTER_MIN_STRENGTH", 0.55) or 0.55)

        # Stage A — strength + not expired
        stage_a = [e for e in events if not e.is_expired and e.strength >= min_strength]

        # Group by pair
        by_pair: dict[str, list[MarketEvent]] = {}
        for ev in stage_a:
            by_pair.setdefault(ev.pair, []).append(ev)

        # Stage B — composite score per pair
        scored: list[EventCandidate] = []
        for pair, evs in by_pair.items():
            evs.sort(key=lambda e: -e.priority)
            top = evs[0]
            composite = sum(e.priority * e.strength for e in evs) / max(1, len(evs))
            scored.append(
                EventCandidate(
                    pair=pair,
                    events=evs[:3],
                    composite_score=composite,
                    primary_event_type=top.event_type,
                    strategy_hint=top.strategy_candidate,
                    btc_bias=btc_bias or top.btc_bias,
                    market_regime=top.market_regime,
                )
            )

        # Stage C — top N
        scored.sort(key=lambda c: -c.composite_score)
        out = scored[:cap]
        self._last_candidates = out
        self._last_ms = (time.monotonic() - t0) * 1000.0
        if out and bool(getattr(config, "EVENT_ENGINE_LOG", False)):
            log.info(
                "[EVENT_FAST_FILTER] candidates=%s duration_ms=%.1f top=%s score=%.3f",
                len(out),
                self._last_ms,
                out[0].pair,
                out[0].composite_score,
            )
        return out
