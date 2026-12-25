"""
Rotating watchlist subset for live consensus screening.

Covers the full universe over multiple cycles without scanning every pair
each cycle (REST / CPU budget).
"""

from __future__ import annotations

import logging

import config

log = logging.getLogger(__name__)


def screen_cap_enabled() -> int:
    try:
        cap = int(getattr(config, "LIVE_CONSENSUS_SCREEN_MAX_PAIRS", 0) or 0)
    except (TypeError, ValueError):
        cap = 0
    return max(0, cap)


def rotate_enabled() -> bool:
    return bool(getattr(config, "LIVE_CONSENSUS_SCREEN_ROTATE", True))


def prepare_screen_watchlist(
    pairs: list[str],
    *,
    cycle: int,
    cap: int | None = None,
) -> list[str]:
    """
    Return pairs to screen this cycle.

    When ``cap`` > 0 and len(pairs) > cap, use round-robin rotation so every
    pair is reached within ceil(n/cap) scan cycles.
    """
    clean = [str(p).strip() for p in (pairs or []) if str(p).strip()]
    if not clean:
        return []

    try:
        from core.events.phase_config import full_event_discovery

        if full_event_discovery():
            return clean
    except Exception:
        pass

    limit = screen_cap_enabled() if cap is None else max(0, int(cap or 0))
    if limit <= 0 or len(clean) <= limit:
        return clean

    if not rotate_enabled():
        subset = clean[:limit]
        if int(cycle) % 5 == 1:
            log.info(
                "[PAIR_SCREEN_CAP] screening %s/%s pairs (fixed head, REST budget)",
                len(subset),
                len(clean),
            )
        return subset

    n = len(clean)
    start = (max(0, int(cycle)) * limit) % n
    if start + limit <= n:
        subset = clean[start : start + limit]
    else:
        subset = clean[start:] + clean[: start + limit - n]

    if int(cycle) % 5 == 1:
        log.info(
            "[PAIR_SCREEN_ROTATE] cycle=%s screening %s/%s pairs offset=%s",
            cycle,
            len(subset),
            n,
            start,
        )
    return subset
