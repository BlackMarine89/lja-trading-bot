"""
Overnight safe mode, circuit breakers, and live operational status.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Any, Optional
from zoneinfo import ZoneInfo

import config

log = logging.getLogger(__name__)

_RUNTIME_ERRORS: list[float] = []
_LAST_SCAN_OK: float = 0.0
_ENTRIES_PAUSED_UNTIL: float = 0.0


def _wib_session_status() -> dict[str, Any]:
    try:
        from core.ops.wib_trading_session import session_snapshot

        return session_snapshot()
    except Exception:
        return {"enabled": False}


def _fed_macro_status() -> dict[str, Any]:
    try:
        from core.ops.fed_macro_calendar import macro_snapshot

        return macro_snapshot()
    except Exception:
        return {"enabled": False}


def _tz() -> ZoneInfo:
    name = str(getattr(config, "OVERNIGHT_TIMEZONE", "Asia/Jakarta") or "Asia/Jakarta")
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("UTC")


def is_overnight_safe_mode(*, now: Optional[float] = None) -> bool:
    """
    True during configured overnight window (local timezone).

    Crypto trades 24/7 globally — when CRYPTO_MARKET_24_7 is on (default), never
    apply WIB/local-night spread or position caps.
    """
    if bool(getattr(config, "CRYPTO_MARKET_24_7", True)):
        return False
    if not bool(getattr(config, "OVERNIGHT_SAFE_MODE_ENABLED", False)):
        return False
    if str(getattr(config, "OVERNIGHT_SAFE_MODE_FORCE", "auto") or "auto").lower() == "on":
        return True
    if str(getattr(config, "OVERNIGHT_SAFE_MODE_FORCE", "auto") or "auto").lower() == "off":
        return False
    dt = datetime.fromtimestamp(now or time.time(), tz=_tz())
    h = dt.hour
    start = int(getattr(config, "OVERNIGHT_LOCAL_START_HOUR", 22) or 22)
    end = int(getattr(config, "OVERNIGHT_LOCAL_END_HOUR", 7) or 7)
    if start > end:
        return h >= start or h < end
    return start <= h < end


def overnight_spread_mult() -> float:
    """Multiply max spread limit (<1 = stricter)."""
    if not is_overnight_safe_mode():
        return 1.0
    return float(getattr(config, "OVERNIGHT_SPREAD_MULT", 0.88) or 0.88)


def _major_bases_normalized() -> frozenset[str]:
    raw = str(
        getattr(config, "OVERNIGHT_HIGH_QUALITY_MAJOR_BASES", "BTC,ETH,SOL,BNB,ADA") or ""
    )
    bases = {
        x.strip().upper()
        for x in raw.replace(";", ",").split(",")
        if str(x).strip()
    }
    return frozenset(bases) if bases else frozenset({"BTC", "ETH", "SOL", "BNB", "ADA"})


def overnight_major_pair_exception(pair: str) -> bool:
    """
    High-liquidity majors may keep slightly looser overnight spread / trap calibration
    when quality filters elsewhere are strong (never bypasses spread checks entirely).
    """
    if not is_overnight_safe_mode():
        return False
    if not bool(getattr(config, "OVERNIGHT_MAJORS_HIGH_QUALITY_EXCEPTION", True)):
        return False
    p = str(pair or "").strip().upper()
    if "/" not in p:
        return False
    base = p.split("/", 1)[0].strip()
    return base in _major_bases_normalized()


def overnight_spread_mult_for_pair(pair: str) -> float:
    """Overnight spread multiplier; majors get a small relax toward 1.0."""
    m = overnight_spread_mult()
    if overnight_major_pair_exception(pair):
        relax = float(getattr(config, "OVERNIGHT_MAJOR_SPREAD_RELAX", 0.08) or 0.08)
        return min(1.0, m + relax)
    return m


def overnight_trap_veto_threshold(base: float, pair: str = "") -> float:
    """Lower threshold = stricter trap veto during overnight (majors exempt from tightening)."""
    if not is_overnight_safe_mode():
        return base
    if overnight_major_pair_exception(pair):
        return float(base)
    delta = float(getattr(config, "OVERNIGHT_TRAP_VETO_DELTA", 0.03) or 0.03)
    return max(0.40, base - delta)


def overnight_max_positions_cap(default_cap: int) -> int:
    if not bool(getattr(config, "POSITION_COUNT_LIMIT_ENABLED", False)):
        return default_cap
    if not is_overnight_safe_mode():
        return default_cap
    return min(default_cap, int(getattr(config, "OVERNIGHT_MAX_OPEN_POSITIONS", 3) or 3))


def record_runtime_error() -> None:
    global _RUNTIME_ERRORS, _ENTRIES_PAUSED_UNTIL
    now = time.time()
    _RUNTIME_ERRORS.append(now)
    window = float(getattr(config, "CIRCUIT_ERROR_WINDOW_S", 600) or 600)
    _RUNTIME_ERRORS = [t for t in _RUNTIME_ERRORS if now - t < window]
    threshold = int(getattr(config, "CIRCUIT_ERROR_THRESHOLD", 5) or 5)
    if len(_RUNTIME_ERRORS) >= threshold:
        pause_s = float(getattr(config, "CIRCUIT_ENTRY_PAUSE_S", 900) or 900)
        _ENTRIES_PAUSED_UNTIL = now + pause_s
        log.warning(
            "[CIRCUIT] %s runtime errors in %.0fs — new entries paused %.0fs",
            len(_RUNTIME_ERRORS),
            window,
            pause_s,
        )


def record_scan_success() -> None:
    global _LAST_SCAN_OK
    _LAST_SCAN_OK = time.time()


def entries_paused_by_circuit() -> tuple[bool, str]:
    if time.time() < _ENTRIES_PAUSED_UNTIL:
        return True, "circuit_breaker_runtime_errors"
    return False, ""


def api_degraded_scanner_mode(api_health: dict[str, Any]) -> bool:
    if not isinstance(api_health, dict):
        return False
    budget = api_health.get("budget") if isinstance(api_health.get("budget"), dict) else api_health
    rem = int(budget.get("remaining", 999) or 999)
    throttle = int(budget.get("throttle_count", 0) or 0)
    degraded = bool(api_health.get("degraded") or budget.get("degraded_mode"))
    low_rem = rem < int(getattr(config, "API_DEGRADED_REMAINING_THRESHOLD", 25) or 25)
    return degraded or throttle > 1 or low_rem


def signal_starvation_detected(skip_stats: dict[str, Any], *, cycles_idle: int = 0) -> bool:
    """Heuristic: many cycles evaluated but zero signals."""
    gen = int((skip_stats or {}).get("signals_generated", 0) or 0)
    blocked = int((skip_stats or {}).get("_total_blocked", 0) or 0)
    if gen > 0:
        return False
    if cycles_idle >= int(getattr(config, "SIGNAL_STARVATION_CYCLES", 8) or 8):
        return True
    return blocked == 0 and cycles_idle >= 3


def compute_live_status(
    *,
    api_healthy: bool,
    trading_paused: bool,
    scanner_meta: dict[str, Any],
    skip_stats: dict[str, Any],
    cycles_since_signal: int = 0,
) -> dict[str, Any]:
    """Dashboard-facing operational status."""
    meta = scanner_meta if isinstance(scanner_meta, dict) else {}
    fallback = bool(meta.get("fallback_active"))
    scan_mode = str(meta.get("scanner_mode", "normal"))
    circuit, circuit_reason = entries_paused_by_circuit()
    fed_macro = _fed_macro_status()
    fed_block = False
    fed_block_reason = ""
    try:
        from core.ops.fed_macro_calendar import entries_blocked

        fed_block, fed_block_reason = entries_blocked()
    except Exception:
        pass
    overnight = is_overnight_safe_mode()
    degraded = not api_healthy or api_degraded_scanner_mode(meta.get("budget_snapshot") or {})
    starvation = signal_starvation_detected(skip_stats, cycles_idle=cycles_since_signal)

    if trading_paused or circuit or fed_block:
        label = "PROTECTED"
    elif fallback or scan_mode == "fallback":
        label = "FALLBACK"
    elif overnight:
        label = "OVERNIGHT_SAFE"
    elif degraded:
        label = "DEGRADED"
    else:
        label = "SAFE"

    return {
        "live_status": label,
        "overnight_safe_mode": overnight,
        "wib_session": _wib_session_status(),
        "fed_macro": fed_macro,
        "fed_macro_entries_blocked": fed_block,
        "fed_macro_block_reason": fed_block_reason,
        "scanner_fallback_active": fallback,
        "fallback_reason": str(meta.get("fallback_reason", "")),
        "entries_paused_circuit": circuit,
        "circuit_reason": circuit_reason,
        "signal_starvation": starvation,
        "last_scan_ok_ts": _LAST_SCAN_OK,
        "api_degraded": degraded,
    }
