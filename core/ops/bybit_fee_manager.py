"""
Bybit fee ledger and daily budget gates.

Tracks every recorded fee leg, exposes summaries for dashboard/runtime, and
blocks new entries when daily fee spend exceeds configured caps.
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_LEDGER_PATH = os.path.join(_REPO, "data", "ops", "bybit_fee_ledger.jsonl")
_STATE_PATH = os.path.join(_REPO, "data", "ops", "bybit_fee_state.json")


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _ensure_ops_dir() -> None:
    os.makedirs(os.path.dirname(_LEDGER_PATH), exist_ok=True)


def _load_state() -> dict[str, Any]:
    _ensure_ops_dir()
    if not os.path.isfile(_STATE_PATH):
        return {"schema_version": 1, "updated_at": 0.0, "days": {}}
    try:
        with open(_STATE_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            data.setdefault("days", {})
            return data
    except Exception:
        log.debug("[BYBIT_FEE] state load failed", exc_info=True)
    return {"schema_version": 1, "updated_at": 0.0, "days": {}}


def _save_state(state: dict[str, Any]) -> None:
    _ensure_ops_dir()
    state["updated_at"] = time.time()
    tmp = _STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)
    os.replace(tmp, _STATE_PATH)


def _day_bucket(state: dict[str, Any], day: str | None = None) -> dict[str, Any]:
    d = day or _today()
    days = state.setdefault("days", {})
    bucket = days.get(d)
    if not isinstance(bucket, dict):
        bucket = {
            "date": d,
            "total_fee_usdt": 0.0,
            "buy_fee_usdt": 0.0,
            "sell_fee_usdt": 0.0,
            "legs": 0,
            "estimated_legs": 0,
            "exchange_legs": 0,
        }
        days[d] = bucket
    return bucket


def record_bybit_fee_leg(
    *,
    pair: str,
    side: str,
    fee_usdt: float,
    order_id: str = "",
    notional_usdt: float = 0.0,
    fee_source: str = "estimated",
    engine: Any | None = None,
) -> None:
    """Append fee leg to ledger and roll daily totals."""
    if str(getattr(config, "EXCHANGE", "")).lower() != "bybit":
        return
    if not bool(getattr(config, "BYBIT_FEE_MANAGEMENT_ENABLED", True)):
        return

    fee = max(0.0, _f(fee_usdt))
    if fee <= 0:
        return

    _ensure_ops_dir()
    row = {
        "ts": time.time(),
        "date": _today(),
        "pair": str(pair or ""),
        "side": str(side or "").lower(),
        "fee_usdt": round(fee, 6),
        "notional_usdt": round(_f(notional_usdt), 4),
        "order_id": str(order_id or ""),
        "fee_source": str(fee_source or "estimated"),
    }
    try:
        with open(_LEDGER_PATH, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, separators=(",", ":")) + "\n")
    except Exception:
        log.warning("[BYBIT_FEE] ledger append failed pair=%s", pair, exc_info=True)

    state = _load_state()
    bucket = _day_bucket(state)
    bucket["total_fee_usdt"] = round(_f(bucket.get("total_fee_usdt")) + fee, 6)
    bucket["legs"] = int(bucket.get("legs") or 0) + 1
    s = str(side or "").lower()
    if s == "sell":
        bucket["sell_fee_usdt"] = round(_f(bucket.get("sell_fee_usdt")) + fee, 6)
    else:
        bucket["buy_fee_usdt"] = round(_f(bucket.get("buy_fee_usdt")) + fee, 6)
    if fee_source == "exchange":
        bucket["exchange_legs"] = int(bucket.get("exchange_legs") or 0) + 1
    else:
        bucket["estimated_legs"] = int(bucket.get("estimated_legs") or 0) + 1
    _save_state(state)

    if engine is not None:
        eng_day = getattr(engine, "_bybit_fee_day_total", None)
        if not isinstance(eng_day, dict) or eng_day.get("day") != _today():
            eng_day = {"day": _today(), "total": 0.0}
        eng_day["total"] = round(_f(eng_day.get("total")) + fee, 6)
        setattr(engine, "_bybit_fee_day_total", eng_day)


def get_daily_fee_total(day: str | None = None) -> float:
    state = _load_state()
    bucket = _day_bucket(state, day or _today())
    return _f(bucket.get("total_fee_usdt"))


def get_fee_summary() -> dict[str, Any]:
    state = _load_state()
    today = _today()
    bucket = _day_bucket(state, today)
    days = state.get("days") or {}
    last7 = 0.0
    for k, v in days.items():
        if isinstance(v, dict) and k >= datetime.now().strftime("%Y-%m"):
            last7 += _f(v.get("total_fee_usdt"))
    return {
        "today": today,
        "today_fee_usdt": _f(bucket.get("total_fee_usdt")),
        "today_legs": int(bucket.get("legs") or 0),
        "today_buy_fee_usdt": _f(bucket.get("buy_fee_usdt")),
        "today_sell_fee_usdt": _f(bucket.get("sell_fee_usdt")),
        "today_exchange_legs": int(bucket.get("exchange_legs") or 0),
        "today_estimated_legs": int(bucket.get("estimated_legs") or 0),
        "month_fee_usdt": round(last7, 4),
        "ledger_path": _LEDGER_PATH,
    }


def bybit_fee_budget_blocked(
    engine: Any | None,
    *,
    equity_usdt: float,
    est_round_trip_fee: float = 0.0,
) -> tuple[bool, str]:
    """
    Return (blocked, reason) when daily fee budget would be exceeded.

    Checks absolute USDT cap and optional % of equity cap before a new entry.
    """
    if str(getattr(config, "EXCHANGE", "")).lower() != "bybit":
        return False, ""
    if not bool(getattr(config, "BYBIT_FEE_MANAGEMENT_ENABLED", True)):
        return False, ""
    if not bool(getattr(config, "BYBIT_FEE_GATE_BEFORE_ENTRY", True)):
        return False, ""

    max_daily = _f(getattr(config, "BYBIT_MAX_DAILY_FEE_USDT", 15.0))
    pct_cap = _f(getattr(config, "BYBIT_FEE_BUDGET_PCT_EQUITY", 0.015))
    equity = max(0.0, _f(equity_usdt))
    spent = get_daily_fee_total()
    if engine is not None:
        eng = getattr(engine, "_bybit_fee_day_total", None)
        if isinstance(eng, dict) and eng.get("day") == _today():
            spent = max(spent, _f(eng.get("total")))

    projected = spent + max(0.0, _f(est_round_trip_fee))
    if max_daily > 0 and projected > max_daily + 1e-9:
        return True, f"bybit_fee_daily_cap:{projected:.2f}>{max_daily:.2f}"

    if pct_cap > 0 and equity > 0:
        cap = equity * pct_cap
        if projected > cap + 1e-9:
            return True, f"bybit_fee_equity_cap:{projected:.2f}>{cap:.2f}({pct_cap:.2%})"

    return False, ""


def sync_runtime_fee_stats(engine: Any | None) -> dict[str, Any]:
    """Attach fee summary on engine for dashboard consumers."""
    summary = get_fee_summary()
    if engine is not None:
        setattr(engine, "_bybit_fee_summary", summary)
    return summary
