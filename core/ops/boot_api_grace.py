"""Post-restart API grace — defer heavy REST until warm-up / grace window ends."""

from __future__ import annotations

import logging
import time
from typing import Any

import config

log = logging.getLogger(__name__)

_BOOT_TS: float = 0.0


def mark_boot_started(*, engine: Any | None = None, ts: float | None = None) -> float:
    """Record bot boot time (call once from startup lifecycle)."""
    global _BOOT_TS
    now = float(ts if ts is not None else time.time())
    _BOOT_TS = now
    if engine is not None:
        setattr(engine, "_bot_boot_ts", now)
    return now


def boot_ts() -> float:
    if _BOOT_TS > 0:
        return _BOOT_TS
    return 0.0


def _grace_sec() -> float:
    return float(getattr(config, "BOOT_API_GRACE_SEC", 120) or 120)


def _defer_during_warmup() -> bool:
    return bool(getattr(config, "BOOT_SCAN_DEFER_DURING_WARMUP", True))


def warmup_until(engine: Any | None) -> float:
    if engine is None:
        return 0.0
    return float(getattr(engine, "_warmup_until", 0) or 0)


def is_warmup_active(engine: Any | None) -> bool:
    until = warmup_until(engine)
    return until > 0 and time.time() < until


def is_boot_api_grace_active(engine: Any | None = None) -> bool:
    """True for BOOT_API_GRACE_SEC after boot — lighter REST profile."""
    ts = boot_ts()
    if ts <= 0:
        ts = float(getattr(engine, "_bot_boot_ts", 0) or 0) if engine is not None else 0.0
    if ts <= 0:
        return False
    return time.time() < ts + _grace_sec()


def should_defer_market_scan(engine: Any | None) -> bool:
    """Skip full market scan (bulk ticker + deep stage) during warm-up."""
    if not _defer_during_warmup():
        return False
    return is_warmup_active(engine)


def effective_stage2_cap(default: int) -> int:
    if not is_boot_api_grace_active():
        return int(default)
    cap = int(getattr(config, "BOOT_SCAN_STAGE2_CAP", 6) or 6)
    return max(2, min(int(default), cap))


def effective_stage1_top(default: int) -> int:
    if not is_boot_api_grace_active():
        return int(default)
    cap = int(getattr(config, "BOOT_SCAN_STAGE1_TOP_CAP", 40) or 40)
    return max(10, min(int(default), cap))


def should_throttle_position_plane(engine: Any | None, *, urgent: bool = False) -> bool:
    """Reduce wallet REST churn — honor interval, grace, and IP-ban cache-only."""
    if urgent:
        return False
    try:
        from core.data import api_budget

        if api_budget.is_ip_banned() or api_budget.should_prefer_cache_only():
            return True
    except Exception:
        pass
    interval = float(getattr(config, "POSITION_PLANE_INTERVAL_S", 45) or 45)
    if interval <= 0:
        return False
    last = 0.0
    if engine is not None:
        last = float(getattr(engine, "_last_position_plane_ts", 0) or 0)
    if last > 0 and time.time() - last < interval:
        return True
    # First plane tick after boot: allow once, then interval applies.
    if last <= 0 and is_boot_api_grace_active(engine):
        return False
    if is_boot_api_grace_active(engine) and last > 0:
        return time.time() - last < interval
    return False


def note_position_plane_ran(engine: Any | None) -> None:
    if engine is not None:
        setattr(engine, "_last_position_plane_ts", time.time())


def grace_status(engine: Any | None = None) -> dict[str, Any]:
    ts = boot_ts() or (float(getattr(engine, "_bot_boot_ts", 0) or 0) if engine else 0.0)
    grace_end = ts + _grace_sec() if ts > 0 else 0.0
    warm_end = warmup_until(engine)
    now = time.time()
    return {
        "boot_ts": ts,
        "grace_active": is_boot_api_grace_active(engine),
        "grace_remaining_s": max(0.0, grace_end - now) if grace_end > 0 else 0.0,
        "warmup_active": is_warmup_active(engine),
        "warmup_remaining_s": max(0.0, warm_end - now) if warm_end > 0 else 0.0,
        "defer_scan": should_defer_market_scan(engine),
    }
