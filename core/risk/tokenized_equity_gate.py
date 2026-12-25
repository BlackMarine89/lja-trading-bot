"""
Tokenized US equity (Binance bStock spot) — live entry gates.

Shadow / paper entries are allowed for learning unless US-hours gate is
explicitly applied to all modes via TOKENIZED_EQUITY_US_HOURS_SHADOW=1.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, time as dt_time
from typing import Any
from zoneinfo import ZoneInfo

import config
from core.analysis.asset_classifier import TOKENIZED_EQUITY, classify_pair, split_pair

log = logging.getLogger(__name__)


def is_tokenized_equity_pair(pair: str) -> bool:
    aci = classify_pair(pair)
    return aci.asset_class == TOKENIZED_EQUITY


def tokenized_equity_min_volume_quote() -> float:
    return float(
        getattr(config, "TOKENIZED_EQUITY_MIN_VOLUME_QUOTE", 500_000) or 500_000
    )


def count_open_tokenized_equity_positions(engine: Any | None) -> int:
    if engine is None:
        return 0
    n = 0
    for raw in getattr(engine, "open_positions", []) or []:
        pair = str(getattr(raw, "pair", "") or "")
        if is_tokenized_equity_pair(pair):
            n += 1
    return n


def _parse_hhmm(raw: str, *, default: tuple[int, int]) -> dt_time:
    text = str(raw or "").strip()
    if not text or ":" not in text:
        h, m = default
        return dt_time(h, m)
    parts = text.split(":", 1)
    try:
        return dt_time(int(parts[0]), int(parts[1]))
    except (TypeError, ValueError):
        h, m = default
        return dt_time(h, m)


def _us_market_tz() -> ZoneInfo:
    name = str(
        getattr(config, "TOKENIZED_EQUITY_US_TIMEZONE", "America/New_York") or "America/New_York"
    )
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("America/New_York")


def is_us_equity_rth_open(*, now: float | None = None) -> bool:
    """True during US regular trading hours (weekdays, configurable window)."""
    if not bool(getattr(config, "TOKENIZED_EQUITY_US_HOURS_ENABLED", True)):
        return True
    ts = float(now if now is not None else time.time())
    dt = datetime.fromtimestamp(ts, tz=_us_market_tz())
    if dt.weekday() >= 5:
        return False
    start = _parse_hhmm(
        str(getattr(config, "TOKENIZED_EQUITY_US_RTH_START", "09:30") or "09:30"),
        default=(9, 30),
    )
    end = _parse_hhmm(
        str(getattr(config, "TOKENIZED_EQUITY_US_RTH_END", "16:00") or "16:00"),
        default=(16, 0),
    )
    now_t = dt.time()
    return start <= now_t < end


def tokenized_equity_entry_blocked(
    engine: Any | None,
    pair: str,
    *,
    volume_quote: float = 0.0,
) -> tuple[bool, str]:
    """
    Gate new entries on tokenized equity pairs.

    Returns (blocked, reason_code). Non-equity pairs always pass.
    """
    if not is_tokenized_equity_pair(pair):
        return False, ""

    min_vol = tokenized_equity_min_volume_quote()
    if float(volume_quote or 0) > 0 and float(volume_quote) < min_vol:
        return True, f"tokenized_equity_low_volume:{volume_quote:.0f}<{min_vol:.0f}"

    mode = str(getattr(engine, "mode", "") or "").lower()
    us_hours_all = bool(getattr(config, "TOKENIZED_EQUITY_US_HOURS_SHADOW", False))
    if mode == "live" or us_hours_all:
        if not is_us_equity_rth_open():
            return True, "tokenized_equity_outside_us_rth"

    if mode != "live":
        return False, ""

    if not bool(getattr(config, "TOKENIZED_EQUITY_LIVE_ENABLED", False)):
        return True, "tokenized_equity_live_disabled"

    max_open = int(getattr(config, "TOKENIZED_EQUITY_MAX_OPEN", 1) or 1)
    open_n = count_open_tokenized_equity_positions(engine)
    base, _ = split_pair(config.normalize_pair(pair))
    already = any(
        str(getattr(p, "pair", "") or "") == config.normalize_pair(pair)
        for p in (getattr(engine, "open_positions", []) or [])
    )
    if not already and open_n >= max_open:
        return True, f"tokenized_equity_max_open:{open_n}>={max_open}"

    return False, ""


def clear_tokenized_equity_gate_cache() -> None:
    """Reserved for future cached market-calendar lookups."""
    return None


def market_hours_snapshot(*, now: float | None = None) -> dict[str, Any]:
    """
    Dashboard / ops snapshot: US RTH window vs New York and WIB clocks.
    """
    ts = float(now if now is not None else time.time())
    tz_ny = _us_market_tz()
    tz_wib = ZoneInfo("Asia/Jakarta")
    dt_ny = datetime.fromtimestamp(ts, tz=tz_ny)
    dt_wib = dt_ny.astimezone(tz_wib)

    start = _parse_hhmm(
        str(getattr(config, "TOKENIZED_EQUITY_US_RTH_START", "09:30") or "09:30"),
        default=(9, 30),
    )
    end = _parse_hhmm(
        str(getattr(config, "TOKENIZED_EQUITY_US_RTH_END", "16:00") or "16:00"),
        default=(16, 0),
    )

    session_start_ny = dt_ny.replace(
        hour=start.hour, minute=start.minute, second=0, microsecond=0
    )
    session_end_ny = dt_ny.replace(
        hour=end.hour, minute=end.minute, second=0, microsecond=0
    )
    start_wib = session_start_ny.astimezone(tz_wib)
    end_wib = session_end_ny.astimezone(tz_wib)

    rth_open = is_us_equity_rth_open(now=ts)
    is_weekend = dt_ny.weekday() >= 5
    live_on = bool(getattr(config, "TOKENIZED_EQUITY_LIVE_ENABLED", False))
    shadow_rth = bool(getattr(config, "TOKENIZED_EQUITY_US_HOURS_SHADOW", False))

    return {
        "rth_open": rth_open,
        "is_weekend": is_weekend,
        "session_start_et": start.strftime("%H:%M"),
        "session_end_et": end.strftime("%H:%M"),
        "session_start_wib": start_wib.strftime("%H:%M"),
        "session_end_wib": end_wib.strftime("%H:%M"),
        "session_start_wib_day": start_wib.strftime("%a %d %b"),
        "session_end_wib_day": end_wib.strftime("%a %d %b"),
        "now_et": dt_ny.strftime("%H:%M:%S"),
        "now_wib": dt_wib.strftime("%H:%M:%S"),
        "now_et_label": f"{dt_ny.strftime('%a %d %b %Y %H:%M:%S')} {dt_ny.strftime('%Z')}",
        "now_wib_label": dt_wib.strftime("%a %d %b %Y %H:%M:%S WIB"),
        "weekday_et": dt_ny.strftime("%A"),
        "timezone_et": str(tz_ny),
        "live_entries_enabled": live_on,
        "shadow_rth_gated": shadow_rth,
        "bot_live_entries_allowed": live_on and rth_open and not is_weekend,
        "orderbook_note": (
            "Binance spot orderbook (e.g. SPCXB/USDT) trades 24/7 on-exchange. "
            "Our live stock bot only enters during US RTH when TOKENIZED_EQUITY_LIVE_ENABLED=1. "
            "Crypto bot shadow may paper-trade bStock for ML outside RTH."
        ),
    }
