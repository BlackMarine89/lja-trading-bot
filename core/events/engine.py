"""Coordinate pair watchers, queue, fast filter — V4 discovery facade."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

import config

from core.events.ai_decision import EventAIDecision, evaluate_event_candidates
from core.events.event_object import MarketEvent
from core.events.fast_filter import EventCandidate, FastFilter
from core.events.lifecycle import ensure_event_dirs, persist_active_snapshot
from core.events.metrics import EventMetrics
from core.events.pair_watcher import PairWatcher
from core.events.pattern_memory import dashboard_snapshot as pattern_memory_snapshot
from core.events.pattern_memory import pattern_boost
from core.events.phase_config import ai_gate_enabled, event_phase, full_event_discovery, shadow_mode
from core.events.priority_queue import EventPriorityQueue
from core.events.screen_resolver import resolve_screen_pairs

log = logging.getLogger(__name__)

_ENGINE: "EventDiscoveryEngine | None" = None
_ENGINE_LOCK = threading.Lock()


def _enabled() -> bool:
    return bool(getattr(config, "EVENT_ENGINE_ENABLED", True))


class EventDiscoveryEngine:
    """V4 event-driven candidate discovery — phases 1–4."""

    def __init__(self) -> None:
        ensure_event_dirs()
        self._watchers: dict[str, PairWatcher] = {}
        self.queue = EventPriorityQueue()
        self.fast_filter = FastFilter()
        self.metrics = EventMetrics()
        self._last_candidates: list[EventCandidate] = []
        self._last_ai_decisions: list[EventAIDecision] = []
        self._last_screen_meta: dict[str, Any] = {}
        self._started = False

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        log.info(
            "[EVENT_ENGINE] started phase=%s shadow=%s ai_gate=%s",
            event_phase(),
            shadow_mode(),
            ai_gate_enabled(),
        )

    def sync_watchers(self, pairs: list[str]) -> None:
        clean = [str(p).strip() for p in (pairs or []) if str(p).strip()]
        cap = max(10, int(getattr(config, "EVENT_WATCHER_MAX_PAIRS", 82) or 82))
        clean = clean[:cap]
        for p in clean:
            if p not in self._watchers:
                self._watchers[p] = PairWatcher(p)
        stale = set(self._watchers.keys()) - set(clean)
        for p in stale:
            self._watchers.pop(p, None)

    def tick(
        self,
        pairs: list[str],
        *,
        btc_bias: str = "neutral",
        cycle: int = 0,
    ) -> list[EventCandidate]:
        if not _enabled():
            return []
        t0 = time.monotonic()
        self.sync_watchers(pairs)
        new_events: list[MarketEvent] = []
        for watcher in self._watchers.values():
            for ev in watcher.tick(btc_bias=btc_bias):
                boost = pattern_boost(ev.event_type, session=ev.session, regime=ev.market_regime)
                if boost:
                    ev.expected_edge = min(1.0, ev.expected_edge + boost)
                ev.compute_priority()
                if self.queue.push(ev):
                    new_events.append(ev)

        expired = self.queue._sweep_expired()
        if expired:
            self.metrics.record_expired(expired)

        active = self.queue.all_active()
        persist_active_snapshot(active)
        candidates = self.fast_filter.run(active, btc_bias=btc_bias)
        self._last_candidates = candidates

        if ai_gate_enabled():
            self._last_ai_decisions = evaluate_event_candidates(candidates, btc_bias=btc_bias)
        else:
            self._last_ai_decisions = []

        tick_ms = (time.monotonic() - t0) * 1000.0
        self.metrics.record_tick(tick_ms, events_n=len(new_events))
        self.metrics.record_filter(self.fast_filter.last_duration_ms)

        if new_events and bool(getattr(config, "EVENT_ENGINE_LOG", False)):
            log.info(
                "[EVENT_ENGINE] cycle=%s new_events=%s queue=%s candidates=%s tick_ms=%.1f",
                cycle,
                len(new_events),
                len(active),
                len(candidates),
                tick_ms,
            )
        elif int(cycle) % 30 == 1 and active:
            log.info(
                "[EVENT_ENGINE] cycle=%s queue_active=%s top=%s priority=%.3f phase=%s",
                cycle,
                len(active),
                active[0].pair if active else "-",
                active[0].priority if active else 0,
                event_phase(),
            )
        return candidates

    def resolve_screening(
        self,
        tiered_pairs: list[str],
        *,
        held_pairs: list[str] | None = None,
        btc_bias: str = "neutral",
        cycle: int = 0,
    ) -> list[str]:
        screen, ai, meta = resolve_screen_pairs(
            tiered_pairs,
            self._last_candidates,
            held_pairs=held_pairs,
            btc_bias=btc_bias,
            cycle=cycle,
        )
        self._last_ai_decisions = ai
        self._last_screen_meta = meta
        return screen

    def prioritize_watchlist(self, pairs: list[str], *, cycle: int = 0) -> list[str]:
        """Legacy overlay — used when phase < 2."""
        if event_phase() >= 2:
            return list(pairs or [])
        priority_pairs = [c.pair for c in self._last_candidates]
        if not priority_pairs:
            return list(pairs or [])
        seen: set[str] = set()
        out: list[str] = []
        for p in priority_pairs + list(pairs or []):
            ps = str(p).strip()
            if not ps or ps in seen:
                continue
            seen.add(ps)
            out.append(ps)
        if int(cycle) % 10 == 1:
            log.info(
                "[EVENT_ENGINE] screen priority overlay: %s event pairs first (of %s)",
                len(priority_pairs),
                len(out),
            )
        return out

    def watchlist_additions(self) -> list[str]:
        if ai_gate_enabled():
            return [d.pair for d in self._last_ai_decisions if d.action == "BUY"]
        return [c.pair for c in self._last_candidates]

    def pairs_needing_on_demand_deep(self) -> list[str]:
        cands = set(self.watchlist_additions())
        out: list[str] = []
        for pair, watcher in self._watchers.items():
            if pair in cands and watcher.status in ("no_data", "idle"):
                out.append(pair)
        return out[:5]

    def get_screen_priority_pairs(self, max_n: int = 5) -> list[str]:
        return self.watchlist_additions()[: max(0, int(max_n))]

    def dashboard_snapshot(self) -> dict[str, Any]:
        active = self.queue.all_active()
        watchers = [w.dashboard_row() for w in self._watchers.values()]
        stale = sum(1 for w in watchers if w.get("status") == "no_data")
        errors = sum(1 for w in watchers if w.get("status") == "error")
        return {
            "enabled": _enabled(),
            "phase": event_phase(),
            "shadow_mode": shadow_mode(),
            "active_screen": event_phase() >= 2,
            "ai_gate": ai_gate_enabled(),
            "screen_meta": dict(self._last_screen_meta or {}),
            "queue": self.queue.stats(),
            "metrics": self.metrics.snapshot(),
            "current_events": [e.to_dict() for e in active[:15]],
            "priority_queue_top": [e.to_dict() for e in active[:10]],
            "fast_filter_candidates": [c.to_dict() for c in self._last_candidates],
            "ai_decisions": [d.to_dict() for d in self._last_ai_decisions],
            "watcher_status": {
                "total": len(watchers),
                "active": sum(1 for w in watchers if w.get("status") == "active"),
                "no_data": stale,
                "error": errors,
                "sample": watchers[:12],
            },
            "top_opportunities": [c.to_dict() for c in self._last_candidates[:5]],
            "lost_opportunities": [],
            "pattern_memory": pattern_memory_snapshot(),
            "reaction_time_ms": {
                "last_tick_ms": round(
                    self.metrics.tick_durations_ms[-1] if self.metrics.tick_durations_ms else 0,
                    2,
                ),
                "last_filter_ms": round(self.fast_filter.last_duration_ms, 2),
            },
        }


def get_event_discovery_engine() -> EventDiscoveryEngine:
    global _ENGINE
    with _ENGINE_LOCK:
        if _ENGINE is None:
            _ENGINE = EventDiscoveryEngine()
        return _ENGINE
