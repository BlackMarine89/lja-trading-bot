"""Resolve which pairs to deep-screen based on V4 phase."""

from __future__ import annotations

import logging
from typing import Any

import config

from core.events.ai_decision import EventAIDecision, evaluate_event_candidates
from core.events.fast_filter import EventCandidate
from core.events.phase_config import ai_gate_enabled, event_phase, full_event_discovery, phase_at_least

log = logging.getLogger(__name__)


def _held_set(held_pairs: list[str]) -> list[str]:
    return [str(p).strip() for p in (held_pairs or []) if str(p).strip()]


def _cap(n: int) -> int:
    if full_event_discovery():
        return max(1, int(getattr(config, "EVENT_FAST_FILTER_MAX_CANDIDATES", 5) or 5))
    return max(1, min(n, int(getattr(config, "LIVE_CONSENSUS_SCREEN_MAX_PAIRS", 48) or 48)))


def resolve_screen_pairs(
    tiered_pairs: list[str],
    candidates: list[EventCandidate],
    *,
    held_pairs: list[str] | None = None,
    btc_bias: str = "neutral",
    cycle: int = 0,
) -> tuple[list[str], list[EventAIDecision], dict[str, Any]]:
    """
    Phase 1: rotation cap on full tiered list (legacy).
    Phase 2: event candidates + held only (skip rotation when events exist).
    Phase 3: AI BUY gate on candidates before screening.
    Phase 4: event-only; fallback probes ≤3 pairs when queue empty.
    """
    held = _held_set(held_pairs or [])
    phase = event_phase()
    meta: dict[str, Any] = {"phase": phase, "cycle": int(cycle)}

    ai_decisions: list[EventAIDecision] = []
    if ai_gate_enabled() and candidates:
        ai_decisions = evaluate_event_candidates(candidates, btc_bias=btc_bias)
        meta["ai_buy"] = sum(1 for d in ai_decisions if d.action == "BUY")
        meta["ai_wait"] = sum(1 for d in ai_decisions if d.action == "WAIT")
        meta["ai_ignore"] = sum(1 for d in ai_decisions if d.action == "IGNORE")

    if ai_gate_enabled() and ai_decisions:
        event_pairs = [d.pair for d in ai_decisions if d.action == "BUY"]
    else:
        event_pairs = [c.pair for c in (candidates or [])]

    if phase_at_least(2) and event_pairs:
        cap = _cap(len(event_pairs))
        merged = list(dict.fromkeys(held + event_pairs))[: max(len(held), cap + len(held))]
        meta["mode"] = "event_exclusive"
        meta["screen_n"] = len(merged)
        if int(cycle) % 10 == 1:
            log.info(
                "[EVENT_SCREEN] phase=%s mode=event_exclusive screening=%s (held=%s events=%s)",
                phase,
                len(merged),
                len(held),
                len(event_pairs),
            )
        return merged, ai_decisions, meta

    if full_event_discovery():
        probe = int(getattr(config, "EVENT_EMPTY_QUEUE_PROBE_N", 3) or 3)
        clean = [str(p).strip() for p in (tiered_pairs or []) if str(p).strip()]
        fallback = list(dict.fromkeys(held + clean[:probe]))
        meta["mode"] = "event_empty_probe"
        meta["screen_n"] = len(fallback)
        if int(cycle) % 15 == 1:
            log.info(
                "[EVENT_SCREEN] phase=4 empty queue — probe %s pairs (held=%s)",
                len(fallback),
                len(held),
            )
        return fallback, ai_decisions, meta

    from core.ops.screen_rotation import prepare_screen_watchlist

    if phase_at_least(1) and event_pairs:
        prioritized = list(dict.fromkeys(event_pairs + list(tiered_pairs or [])))
        screen = prepare_screen_watchlist(prioritized, cycle=cycle)
        meta["mode"] = "rotation_with_event_priority"
        meta["screen_n"] = len(screen)
        return screen, ai_decisions, meta

    screen = prepare_screen_watchlist(list(tiered_pairs or []), cycle=cycle)
    meta["mode"] = "rotation_legacy"
    meta["screen_n"] = len(screen)
    return screen, ai_decisions, meta
