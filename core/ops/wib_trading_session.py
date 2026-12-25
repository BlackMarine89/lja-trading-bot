"""
WIB crypto session clock — time-of-day entry/scanner calibration.

Binance liquidity is uneven across 24/7 crypto. This module maps Asia/Jakarta
local time to trading modes (aggressive / normal / conservative) and optional
US-open fake-breakout tightening, without blocking the market outright.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Any, Optional
from zoneinfo import ZoneInfo

import config

log = logging.getLogger(__name__)

_SESSION_MODES = frozenset({"aggressive", "normal", "conservative", "neutral"})


def _tz() -> ZoneInfo:
    name = str(
        getattr(config, "WIB_SESSION_TIMEZONE", None)
        or getattr(config, "OVERNIGHT_TIMEZONE", "Asia/Jakarta")
        or "Asia/Jakarta"
    )
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("Asia/Jakarta")


def session_clock_enabled() -> bool:
    return bool(getattr(config, "WIB_SESSION_CLOCK_ENABLED", False))


def _hour_in_range(hour: int, start: int, end: int) -> bool:
    """Local hour in [start, end) with overnight wrap when start > end."""
    if start == end:
        return False
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def _parse_hour_ranges(raw: str) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for chunk in str(raw or "").split(","):
        part = chunk.strip()
        if not part or "-" not in part:
            continue
        a, b = part.split("-", 1)
        try:
            out.append((int(a.strip()), int(b.strip())))
        except ValueError:
            continue
    return out


def _in_any_range(hour: int, ranges: list[tuple[int, int]]) -> bool:
    return any(_hour_in_range(hour, s, e) for s, e in ranges)


def _dangerous_window(dt: datetime) -> bool:
    if not bool(getattr(config, "WIB_SESSION_DANGEROUS_ENABLED", True)):
        return False
    start = str(getattr(config, "WIB_SESSION_DANGEROUS_START", "19:30") or "19:30")
    end = str(getattr(config, "WIB_SESSION_DANGEROUS_END", "22:30") or "22:30")
    try:
        sh, sm = (int(x) for x in start.split(":", 1))
        eh, em = (int(x) for x in end.split(":", 1))
    except (ValueError, TypeError):
        sh, sm, eh, em = 19, 30, 22, 30
    cur = dt.hour * 60 + dt.minute
    s_m = sh * 60 + sm
    e_m = eh * 60 + em
    if s_m <= e_m:
        return s_m <= cur <= e_m
    return cur >= s_m or cur <= e_m


def _primary_mode(hour: int) -> str:
    aggressive = _parse_hour_ranges(
        str(getattr(config, "WIB_SESSION_AGGRESSIVE_HOURS", "19-1") or "19-1")
    )
    normal = _parse_hour_ranges(
        str(getattr(config, "WIB_SESSION_NORMAL_HOURS", "6-10") or "6-10")
    )
    conservative = _parse_hour_ranges(
        str(getattr(config, "WIB_SESSION_CONSERVATIVE_HOURS", "3-6") or "3-6")
    )
    if _in_any_range(hour, aggressive):
        return "aggressive"
    if _in_any_range(hour, normal):
        return "normal"
    if _in_any_range(hour, conservative):
        return "conservative"
    return "neutral"


def _mode_score_delta(mode: str) -> float:
    key = {
        "aggressive": "WIB_SESSION_AGGRESSIVE_SCORE_DELTA",
        "normal": "WIB_SESSION_NORMAL_SCORE_DELTA",
        "conservative": "WIB_SESSION_CONSERVATIVE_SCORE_DELTA",
        "neutral": "WIB_SESSION_NEUTRAL_SCORE_DELTA",
    }.get(mode, "WIB_SESSION_NEUTRAL_SCORE_DELTA")
    return float(getattr(config, key, 0.0) or 0.0)


def entry_score_threshold_delta(*, now: Optional[float] = None) -> tuple[float, dict[str, Any]]:
    """
    Delta added to live entry score threshold (negative = easier entries).

    Returns (total_delta, detail_dict).
    """
    if not session_clock_enabled():
        return 0.0, {"enabled": False}
    dt = datetime.fromtimestamp(now or time.time(), tz=_tz())
    mode = _primary_mode(dt.hour)
    delta = _mode_score_delta(mode)
    detail: dict[str, Any] = {
        "enabled": True,
        "mode": mode,
        "mode_delta": round(delta, 4),
        "dangerous_window": False,
        "dangerous_delta": 0.0,
        "weekend_delta": 0.0,
        "local_time": dt.strftime("%H:%M"),
        "weekday": dt.strftime("%a"),
    }
    if _dangerous_window(dt):
        override_aggressive = bool(
            getattr(config, "WIB_SESSION_DANGEROUS_OVERRIDE_IN_AGGRESSIVE", True)
        )
        detail["dangerous_window"] = True
        if not (override_aggressive and mode == "aggressive"):
            d_delta = float(getattr(config, "WIB_SESSION_DANGEROUS_SCORE_DELTA", 0.25) or 0.25)
            delta += d_delta
            detail["dangerous_delta"] = round(d_delta, 4)
        else:
            detail["dangerous_delta"] = 0.0
            detail["dangerous_overridden"] = True
    if dt.weekday() >= 5 and bool(getattr(config, "WIB_SESSION_WEEKEND_TIGHTEN", True)):
        w_delta = float(getattr(config, "WIB_SESSION_WEEKEND_SCORE_DELTA", 0.15) or 0.15)
        delta += w_delta
        detail["weekend_delta"] = round(w_delta, 4)
    fed_delta = 0.0
    fed_detail: dict[str, Any] = {"enabled": False}
    try:
        from core.ops.fed_macro_calendar import entry_score_threshold_delta as fed_entry_delta

        fed_delta, fed_detail = fed_entry_delta(now=now or time.time())
        if fed_delta:
            delta += fed_delta
            detail["fed_macro_delta"] = round(fed_delta, 4)
        detail["fed_macro"] = fed_detail
    except Exception:
        detail["fed_macro"] = {"enabled": False}
    detail["total_delta"] = round(delta, 4)
    return delta, detail


def session_execution_readiness(*, now: Optional[float] = None) -> dict[str, Any]:
    """
    Execution gate relax + Top-N boost during liquid prime hours (aggressive mode).

    Negative deltas = easier pass at exec_conf / exec_quality gates.
    """
    if not session_clock_enabled():
        return {
            "enabled": False,
            "mode": "off",
            "min_exec_conf_delta": 0.0,
            "min_exec_q_delta": 0.0,
            "top_n_boost": 0,
        }
    dt = datetime.fromtimestamp(now or time.time(), tz=_tz())
    mode = _primary_mode(dt.hour)
    busy_days = str(getattr(config, "WIB_SESSION_BUSY_WEEKDAYS", "1,2,3") or "1,2,3")
    busy_set = {int(x.strip()) for x in busy_days.split(",") if x.strip().isdigit()}
    out: dict[str, Any] = {
        "enabled": True,
        "mode": mode,
        "busy_weekday": dt.weekday() in busy_set,
        "dangerous_window": _dangerous_window(dt),
        "min_exec_conf_delta": 0.0,
        "min_exec_q_delta": 0.0,
        "top_n_boost": 0,
    }
    if mode == "aggressive":
        out["min_exec_conf_delta"] = float(
            getattr(config, "WIB_SESSION_BUSY_EXEC_CONF_DELTA", -0.04) or -0.04
        )
        out["min_exec_q_delta"] = float(
            getattr(config, "WIB_SESSION_BUSY_EXEC_Q_DELTA", -0.05) or -0.05
        )
        out["top_n_boost"] = max(
            0, int(getattr(config, "WIB_SESSION_BUSY_TOP_N_BOOST", 1) or 1)
        )
    return out


def discovery_size_mult(*, now: Optional[float] = None) -> float:
    """Multiply scanner watchlist headroom during aggressive sessions."""
    if not session_clock_enabled():
        return 1.0
    dt = datetime.fromtimestamp(now or time.time(), tz=_tz())
    if _primary_mode(dt.hour) != "aggressive":
        return 1.0
    return float(getattr(config, "WIB_SESSION_AGGRESSIVE_DISCOVERY_MULT", 1.15) or 1.15)


def session_snapshot(*, now: Optional[float] = None) -> dict[str, Any]:
    """Dashboard / runtime_state payload."""
    if not session_clock_enabled():
        return {"enabled": False, "mode": "off"}
    dt = datetime.fromtimestamp(now or time.time(), tz=_tz())
    mode = _primary_mode(dt.hour)
    delta, detail = entry_score_threshold_delta(now=now or time.time())
    fed_macro: dict[str, Any] = {}
    try:
        from core.ops.fed_macro_calendar import macro_snapshot

        fed_macro = macro_snapshot(now=now or time.time())
    except Exception:
        fed_macro = {"enabled": False}
    busy_days = str(getattr(config, "WIB_SESSION_BUSY_WEEKDAYS", "1,2,3") or "1,2,3")
    busy_set = {int(x.strip()) for x in busy_days.split(",") if x.strip().isdigit()}
    return {
        "enabled": True,
        "timezone": str(_tz()),
        "now_wib": dt.strftime("%a %d %b %Y %H:%M WIB"),
        "mode": mode,
        "dangerous_window": bool(detail.get("dangerous_window")),
        "weekend": dt.weekday() >= 5,
        "busy_weekday": dt.weekday() in busy_set,
        "entry_threshold_delta": round(delta, 4),
        "discovery_mult": round(discovery_size_mult(now=now or time.time()), 3),
        "fed_macro": fed_macro,
        "detail": detail,
        "labels": {
            "aggressive": str(getattr(config, "WIB_SESSION_AGGRESSIVE_HOURS", "19-1")),
            "normal": str(getattr(config, "WIB_SESSION_NORMAL_HOURS", "6-10")),
            "conservative": str(getattr(config, "WIB_SESSION_CONSERVATIVE_HOURS", "3-6")),
            "dangerous": f"{getattr(config, 'WIB_SESSION_DANGEROUS_START', '19:30')}-"
            f"{getattr(config, 'WIB_SESSION_DANGEROUS_END', '22:30')}",
        },
    }
