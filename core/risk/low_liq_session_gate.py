"""
Low-liquidity WIB session gate — block new entries during thin local hours.

Default window: 02:00–05:30 WIB.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import config

log = logging.getLogger(__name__)

_BLOCK_REASON = "LOW_LIQUIDITY_SESSION_BLOCK"


def _enabled() -> bool:
    return bool(getattr(config, "LOW_LIQ_SESSION_GATE_ENABLED", True))


def _tz() -> ZoneInfo:
    name = str(getattr(config, "WIB_SESSION_TIMEZONE", "Asia/Jakarta") or "Asia/Jakarta")
    return ZoneInfo(name)


def _window_minutes() -> tuple[int, int]:
    start_h = int(getattr(config, "LOW_LIQ_SESSION_START_WIB", 2) or 2)
    start_m = int(getattr(config, "LOW_LIQ_SESSION_START_MINUTE_WIB", 0) or 0)
    end_h = int(getattr(config, "LOW_LIQ_SESSION_END_WIB", 5) or 5)
    end_m = int(getattr(config, "LOW_LIQ_SESSION_END_MINUTE_WIB", 30) or 30)
    return start_h * 60 + start_m, end_h * 60 + end_m


def low_liq_session_active(*, now: float | None = None) -> bool:
    if not _enabled():
        return False
    ts = float(now if now is not None else __import__("time").time())
    dt = datetime.fromtimestamp(ts, tz=_tz())
    minute_of_day = dt.hour * 60 + dt.minute
    start, end = _window_minutes()
    if start <= end:
        return start <= minute_of_day <= end
    # Wrap midnight (not used by default window).
    return minute_of_day >= start or minute_of_day <= end


def low_liq_session_blocks_entry(*, now: float | None = None) -> tuple[bool, str]:
    """Return (blocked, reason). reason is empty when not blocked."""
    if not low_liq_session_active(now=now):
        return False, ""
    start, end = _window_minutes()
    sh, sm = divmod(start, 60)
    eh, em = divmod(end, 60)
    reason = (
        f"{_BLOCK_REASON}:window={sh:02d}:{sm:02d}-{eh:02d}:{em:02d}WIB"
    )
    return True, reason


def log_low_liq_session_block(pair: str = "", *, now: float | None = None) -> str:
    blocked, reason = low_liq_session_blocks_entry(now=now)
    if not blocked:
        return ""
    if pair:
        log.info("[%s] SKIP — %s", pair, reason)
    else:
        log.warning("[ENTRY_GATE] %s — new entries halted", reason)
    return reason
