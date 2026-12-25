"""V4 event engine phase helpers (1=shadow … 4=full event-driven)."""

from __future__ import annotations

import config


def event_phase() -> int:
    try:
        p = int(getattr(config, "EVENT_ENGINE_PHASE", 1) or 1)
    except (TypeError, ValueError):
        p = 1
    return max(1, min(4, p))


def phase_at_least(n: int) -> bool:
    return event_phase() >= int(n)


def shadow_mode() -> bool:
    if phase_at_least(2):
        return False
    return bool(getattr(config, "EVENT_ENGINE_SHADOW_MODE", True))


def exclusive_screen() -> bool:
    return phase_at_least(2) or bool(getattr(config, "EVENT_ENGINE_ACTIVE_SCREEN", False))


def ai_gate_enabled() -> bool:
    return phase_at_least(3) or bool(getattr(config, "EVENT_AI_GATE_ENABLED", False))


def full_event_discovery() -> bool:
    return phase_at_least(4)
