"""
Reconcile Bybit UM transaction log CSV against trade_history.json and capital files.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


@dataclass
class BybitOrderLeg:
    order_id: str
    pair: str
    side: str  # BUY | SELL
    qty: float
    price: float
    usdt_change: float
    fee_usdt: float
    ts: float
    time_str: str


@dataclass
class BybitRoundTrip:
    pair: str
    qty: float
    entry_price: float
    exit_price: float
    buy_usdt: float
    sell_usdt: float
    fee_usdt: float
    pnl_usdt: float
    opened_ts: float
    closed_ts: float
    opened_at: str
    closed_at: str
    buy_order_id: str
    sell_order_id: str


@dataclass
class ReconcileReport:
    transfers: list[dict[str, Any]] = field(default_factory=list)
    round_trips: list[BybitRoundTrip] = field(default_factory=list)
    open_lots: list[dict[str, Any]] = field(default_factory=list)
    matched: list[dict[str, Any]] = field(default_factory=list)
    missing_in_bot: list[dict[str, Any]] = field(default_factory=list)
    extra_in_bot: list[dict[str, Any]] = field(default_factory=list)
    pnl_mismatch: list[dict[str, Any]] = field(default_factory=list)
    capital: dict[str, Any] = field(default_factory=dict)
    wallet_usdt_latest: float = 0.0


def _f(x: Any, default: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _parse_time(s: str) -> tuple[float, str]:
    s = (s or "").strip()
    if not s:
        return 0.0, ""
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.timestamp(), dt.strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    return 0.0, s


def _pair_from_contract(contract: str) -> str:
    c = (contract or "").strip().upper()
    if not c:
        return ""
    if c.endswith("USDT"):
        base = c[:-4]
        return f"{base}/USDT"
    return c


def parse_bybit_transaction_csv(text: str) -> tuple[list[BybitOrderLeg], list[dict[str, Any]], float]:
    """Parse Bybit export; return order legs, TRANSFER_IN rows, latest USDT wallet."""
    reader = csv.DictReader(io.StringIO(text.strip()))
    by_order: dict[str, dict[str, Any]] = {}
    transfers: list[dict[str, Any]] = []
    latest_usdt_wallet = 0.0
    latest_usdt_ts = 0.0

    for row in reader:
        typ = str(row.get("Type") or "").strip().upper()
        cur = str(row.get("Currency") or "").strip().upper()
        ts, tstr = _parse_time(str(row.get("Time") or ""))
        if cur == "USDT":
            wb = _f(row.get("Wallet Balance"))
            if wb > 0 and ts >= latest_usdt_ts:
                latest_usdt_ts = ts
                latest_usdt_wallet = wb
        if typ == "TRANSFER_IN":
            amt = _f(row.get("Change"))
            transfers.append(
                {
                    "amount_usdt": amt,
                    "wallet_after": _f(row.get("Wallet Balance")),
                    "time": tstr,
                    "ts": ts,
                }
            )
            continue
        if typ != "TRADE":
            continue
        oid = str(row.get("OrderId") or "").strip()
        if not oid or oid == "--":
            continue
        bucket = by_order.setdefault(
            oid,
            {
                "order_id": oid,
                "contract": str(row.get("Contract") or ""),
                "direction": str(row.get("Direction") or "").strip().upper(),
                "time": str(row.get("Time") or ""),
            },
        )
        if cur == "USDT":
            bucket["usdt_change"] = _f(row.get("Change"))
            bucket["fee_usdt"] = abs(_f(row.get("Fee Paid")))
            bucket["wallet_after"] = _f(row.get("Wallet Balance"))
        else:
            bucket["coin"] = cur
            bucket["qty"] = abs(_f(row.get("Quantity")))
            bucket["price"] = _f(row.get("Filled Price"))

    legs: list[BybitOrderLeg] = []
    for oid, b in by_order.items():
        if not b.get("coin"):
            continue
        ts, tstr = _parse_time(str(b.get("time") or ""))
        pair = _pair_from_contract(str(b.get("contract") or ""))
        legs.append(
            BybitOrderLeg(
                order_id=oid,
                pair=pair,
                side=str(b.get("direction") or ""),
                qty=_f(b.get("qty")),
                price=_f(b.get("price")),
                usdt_change=_f(b.get("usdt_change")),
                fee_usdt=_f(b.get("fee_usdt")),
                ts=ts,
                time_str=tstr,
            )
        )
    legs.sort(key=lambda x: x.ts)
    transfers.sort(key=lambda x: float(x.get("ts") or 0))
    return legs, transfers, latest_usdt_wallet


def build_round_trips(legs: list[BybitOrderLeg]) -> tuple[list[BybitRoundTrip], list[dict[str, Any]]]:
    """FIFO match BUY/SELL per pair."""
    stacks: dict[str, list[BybitOrderLeg]] = {}
    trips: list[BybitRoundTrip] = []
    open_lots: list[dict[str, Any]] = []

    for leg in legs:
        if leg.side == "BUY":
            stacks.setdefault(leg.pair, []).append(leg)
            continue
        if leg.side != "SELL":
            continue
        stack = stacks.get(leg.pair) or []
        if not stack:
            continue
        buy = stack.pop(0)
        sell_qty = leg.qty
        buy_qty = buy.qty
        qty = min(sell_qty, buy_qty)
        if qty <= 0:
            continue
        # Scale USDT legs if partial (rare on spot UM log)
        buy_scale = qty / buy_qty if buy_qty > 0 else 1.0
        sell_scale = qty / sell_qty if sell_qty > 0 else 1.0
        buy_usdt = abs(buy.usdt_change) * buy_scale
        sell_usdt = leg.usdt_change * sell_scale
        fee = (buy.fee_usdt * buy_scale) + (leg.fee_usdt * sell_scale)
        pnl = sell_usdt - buy_usdt
        trips.append(
            BybitRoundTrip(
                pair=leg.pair,
                qty=round(qty, 8),
                entry_price=buy.price,
                exit_price=leg.price,
                buy_usdt=round(buy_usdt, 6),
                sell_usdt=round(sell_usdt, 6),
                fee_usdt=round(fee, 6),
                pnl_usdt=round(pnl, 6),
                opened_ts=buy.ts,
                closed_ts=leg.ts,
                opened_at=buy.time_str,
                closed_at=leg.time_str,
                buy_order_id=buy.order_id,
                sell_order_id=leg.order_id,
            )
        )
        if buy_qty > qty + 1e-12:
            remainder = BybitOrderLeg(
                order_id=buy.order_id,
                pair=buy.pair,
                side="BUY",
                qty=round(buy_qty - qty, 8),
                price=buy.price,
                usdt_change=buy.usdt_change * (1.0 - buy_scale),
                fee_usdt=buy.fee_usdt * (1.0 - buy_scale),
                ts=buy.ts,
                time_str=buy.time_str,
            )
            stacks.setdefault(leg.pair, []).insert(0, remainder)

    for pair, stack in stacks.items():
        for b in stack:
            open_lots.append(
                {
                    "pair": pair,
                    "qty": b.qty,
                    "entry_price": b.price,
                    "cost_usdt": abs(b.usdt_change),
                    "opened_at": b.time_str,
                    "order_id": b.order_id,
                }
            )
    return trips, open_lots


def bybit_trade_ledger_path() -> str:
    return os.path.join(_REPO, "data", "ops", "bybit_trade_ledger.json")


def _find_bot_match_for_trip(
    trip: BybitRoundTrip, bot_trades: list[dict[str, Any]]
) -> dict[str, Any] | None:
    for b in bot_trades or []:
        if not isinstance(b, dict):
            continue
        if str(b.get("pair") or "") != trip.pair:
            continue
        if abs(_f(b.get("quantity")) - trip.qty) >= max(trip.qty * 0.02, 0.5):
            continue
        if abs(_parse_time(str(b.get("closed_at") or ""))[0] - trip.closed_ts) >= 10800:
            continue
        return b
    return None


def trips_to_dashboard_rows(
    trips: list[BybitRoundTrip],
    *,
    bot_trades: list[dict[str, Any]] | None = None,
    epoch_ts: float = 0.0,
) -> list[dict[str, Any]]:
    """Convert Bybit FIFO round trips to dashboard trade-history rows (exchange truth)."""
    from core.persistence.trade_history_json import normalize_exit_reason

    scoped = [t for t in trips if epoch_ts <= 0 or t.closed_ts >= epoch_ts - 1.0]
    bot = list(bot_trades or [])
    rows: list[dict[str, Any]] = []
    for trip in scoped:
        pnl = round(trip.pnl_usdt, 4)
        buy_usdt = max(trip.buy_usdt, 1e-9)
        pnl_pct = round((pnl / buy_usdt) * 100.0, 4)
        hold_m = max(0.0, (trip.closed_ts - trip.opened_ts) / 60.0)
        row: dict[str, Any] = {
            "pair": trip.pair,
            "side": "LONG",
            "quote": "USDT",
            "entry_price": trip.entry_price,
            "exit_price": trip.exit_price,
            "quantity": trip.qty,
            "realized_pnl_quote": pnl,
            "pnl_quote": pnl,
            "realized_pnl_pct": pnl_pct,
            "pnl_pct": pnl_pct,
            "fee_total_quote": round(trip.fee_usdt, 4),
            "opened_at": trip.opened_at,
            "closed_at": trip.closed_at,
            "duration_minutes": hold_m,
            "exit_reason": "BYBIT_LEDGER",
            "strategy": "BYBIT_LEDGER",
            "strategy_name": "BYBIT_LEDGER",
            "source": "BYBIT_CSV",
            "live_or_shadow": "live",
            "trade_id": f"bybit_{trip.sell_order_id[-8:]}",
            "bybit_order_buy": trip.buy_order_id,
            "bybit_order_sell": trip.sell_order_id,
            "bybit_ledger": True,
        }
        match = _find_bot_match_for_trip(trip, bot)
        if match:
            for field in (
                "exit_reason",
                "strategy",
                "strategy_name",
                "regime",
                "trade_id",
            ):
                val = match.get(field)
                if val not in (None, ""):
                    row[field] = val
            if match.get("exit_reason"):
                row["exit_reason"] = normalize_exit_reason(str(match.get("exit_reason")))
            row["bot_trade_id"] = str(match.get("trade_id") or "")
            row["bot_matched"] = True
        rows.append(row)
    rows.sort(key=lambda r: _parse_time(str(r.get("closed_at") or ""))[0], reverse=True)
    return rows


def save_bybit_trade_ledger(
    trips: list[BybitRoundTrip],
    *,
    bot_trades: list[dict[str, Any]] | None = None,
    epoch_ts: float = 0.0,
    csv_path: str = "",
) -> dict[str, Any]:
    rows = trips_to_dashboard_rows(trips, bot_trades=bot_trades, epoch_ts=epoch_ts)
    path = bybit_trade_ledger_path()
    payload = {
        "schema_version": 1,
        "updated_at": time.time(),
        "source_csv": csv_path,
        "epoch_ts": epoch_ts,
        "round_trips": len(rows),
        "total_pnl_quote": round(sum(_f(r.get("pnl_quote")) for r in rows), 4),
        "rows": rows,
    }
    _atomic_write_json(path, payload)
    log.warning(
        "[BYBIT_LEDGER] saved rows=%s pnl=%.4f path=%s",
        len(rows),
        float(payload["total_pnl_quote"]),
        path,
    )
    return {"ok": True, "path": path, "rows": len(rows), "total_pnl_quote": payload["total_pnl_quote"]}


def _trip_key(t: BybitRoundTrip) -> str:
    return f"{t.pair}|{round(t.qty, 4)}|{t.closed_at[:16]}"


def _bot_key(t: dict[str, Any]) -> str:
    pair = str(t.get("pair") or "")
    qty = round(_f(t.get("quantity")), 4)
    closed = str(t.get("closed_at") or "")[:16]
    return f"{pair}|{qty}|{closed}"


def reconcile_against_bot(
    trips: list[BybitRoundTrip],
    transfers: list[dict[str, Any]],
    *,
    bot_trades: list[dict[str, Any]],
    epoch_ts: float,
    latest_usdt_wallet: float = 0.0,
) -> ReconcileReport:
    report = ReconcileReport()
    report.transfers = list(transfers)
    report.round_trips = [t for t in trips if t.closed_ts >= epoch_ts - 1.0]

    scoped_bot = []
    for t in bot_trades or []:
        if not isinstance(t, dict):
            continue
        closed = str(t.get("closed_at") or "")
        ts, _ = _parse_time(closed)
        if ts >= epoch_ts - 1.0:
            scoped_bot.append(t)

    bybit_map = {_trip_key(t): t for t in report.round_trips}
    bot_map = {_bot_key(t): t for t in scoped_bot}

    for key, trip in bybit_map.items():
        bot_row = bot_map.get(key)
        if bot_row is None:
            # fuzzy: same pair + close within 3h
            bot_row = next(
                (
                    b
                    for b in scoped_bot
                    if str(b.get("pair")) == trip.pair
                    and abs(_f(b.get("quantity")) - trip.qty) < max(trip.qty * 0.02, 0.5)
                    and abs(_parse_time(str(b.get("closed_at") or ""))[0] - trip.closed_ts) < 10800
                ),
                None,
            )
        if bot_row is None:
            report.missing_in_bot.append(
                {
                    "pair": trip.pair,
                    "qty": trip.qty,
                    "pnl_usdt": trip.pnl_usdt,
                    "closed_at": trip.closed_at,
                    "entry": trip.entry_price,
                    "exit": trip.exit_price,
                }
            )
            continue
        bot_pnl = _f(bot_row.get("realized_pnl_quote") or bot_row.get("pnl_quote"))
        if abs(bot_pnl - trip.pnl_usdt) > max(0.02, abs(trip.pnl_usdt) * 0.15):
            report.pnl_mismatch.append(
                {
                    "pair": trip.pair,
                    "closed_at": trip.closed_at,
                    "bybit_pnl": trip.pnl_usdt,
                    "bot_pnl": bot_pnl,
                    "delta": round(trip.pnl_usdt - bot_pnl, 4),
                }
            )
        report.matched.append(
            {
                "pair": trip.pair,
                "closed_at": trip.closed_at,
                "bybit_pnl": trip.pnl_usdt,
                "bot_pnl": bot_pnl,
            }
        )

    matched_bot_keys = {str(m.get("closed_at", ""))[:16] + m.get("pair", "") for m in report.matched}
    for b in scoped_bot:
        sig = str(b.get("closed_at") or "")[:16] + str(b.get("pair") or "")
        if sig not in matched_bot_keys:
            report.extra_in_bot.append(
                {
                    "pair": b.get("pair"),
                    "qty": b.get("quantity"),
                    "pnl": _f(b.get("realized_pnl_quote") or b.get("pnl_quote")),
                    "closed_at": b.get("closed_at"),
                    "trade_id": b.get("trade_id"),
                }
            )

    if transfers:
        report.wallet_usdt_latest = latest_usdt_wallet or _f(transfers[-1].get("wallet_after"))
    epoch = epoch_ts
    if transfers:
        # Baseline = all TRANSFER_IN on the epoch calendar day; later days = deposits.
        epoch_day = datetime.fromtimestamp(epoch).date()
        baseline_transfers = [
            t for t in transfers if datetime.fromtimestamp(_f(t.get("ts"))).date() == epoch_day
        ]
        after_transfers = [
            t for t in transfers if datetime.fromtimestamp(_f(t.get("ts"))).date() != epoch_day
        ]
    else:
        baseline_transfers = []
        after_transfers = []
    baseline = sum(_f(t.get("amount_usdt")) for t in baseline_transfers)
    if baseline <= 0 and transfers:
        baseline = sum(_f(t.get("amount_usdt")) for t in transfers[:1])
    report.capital = {
        "starting_capital_usdt": round(baseline, 6),
        "total_deposit_usdt": round(sum(_f(t.get("amount_usdt")) for t in after_transfers), 6),
        "total_withdrawal_usdt": 0.0,
        "transfer_count": len(transfers),
        "transfers": transfers,
    }
    return report


def _atomic_write_json(path: str, payload: dict[str, Any]) -> None:
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def apply_reconciliation(
    report: ReconcileReport,
    *,
    import_missing: bool = True,
    fix_pnl: bool = True,
    sync_capital: bool = True,
) -> dict[str, Any]:
    """Persist capital fixes and optionally patch trade_history.json."""
    from core.persistence.trade_history_json import (
        TRADE_HISTORY_JSON_PATH,
        load_trade_history_json,
        pnl_stats_epoch_ts,
    )

    result: dict[str, Any] = {"capital_updated": False, "trades_imported": 0, "trades_patched": 0}

    cap = report.capital if isinstance(report.capital, dict) else {}
    starting = float(cap.get("starting_capital_usdt") or 0)
    dep = float(cap.get("total_deposit_usdt") or 0)
    wdw = float(cap.get("total_withdrawal_usdt") or 0)
    if sync_capital and cap and starting + dep <= 0 and not report.transfers:
        log.info("[BYBIT_RECONCILE] capital sync skipped (CSV has no TRANSFER_IN rows)")
        sync_capital = False

    if sync_capital and cap:
        acct_path = os.path.join(_REPO, "data", "capital_accounting.json")
        acct = {
            "schema_version": 1,
            "updated_at": time.time(),
            "exchange": "bybit",
            "quote_asset": "USDT",
            "starting_capital": round(starting, 6),
            "total_deposit": round(dep, 6),
            "total_withdrawal": round(wdw, 6),
            "net_invested_capital": round(starting, 6),
            "notes": "Reconciled from Bybit TRANSFER_IN transaction log.",
        }
        _atomic_write_json(acct_path, acct)

        cap_path = os.path.join(_REPO, "capital.json")
        cap_state = {
            "initial_capital": round(starting, 6),
            "total_deposit": round(dep, 6),
            "total_withdraw": round(wdw, 6),
            "last_known_equity": round(report.wallet_usdt_latest or starting + dep - wdw, 6),
            "peak_equity": round(starting + dep - wdw, 6),
            "last_updated": time.time(),
            "last_updated_str": time.strftime("%Y-%m-%d %H:%M:%S"),
            "reconciled_from": "bybit_transaction_log",
        }
        _atomic_write_json(cap_path, cap_state)
        result["capital_updated"] = True
        result["starting_capital_usdt"] = starting
        result["total_deposit_usdt"] = dep

    trades = load_trade_history_json(raw=True)
    if not isinstance(trades, list):
        trades = []

    epoch = pnl_stats_epoch_ts()
    bybit_by_key = {_trip_key(t): t for t in report.round_trips if t.closed_ts >= epoch - 1.0}

    if fix_pnl:
        for row in trades:
            if not isinstance(row, dict):
                continue
            closed = str(row.get("closed_at") or "")
            pair = str(row.get("pair") or "")
            qty = round(_f(row.get("quantity")), 4)
            trip = next(
                (
                    t
                    for t in report.round_trips
                    if t.pair == pair
                    and abs(t.qty - qty) < max(qty * 0.02, 0.5)
                    and abs(_parse_time(closed)[0] - t.closed_ts) < 10800
                ),
                None,
            )
            if trip is None:
                continue
            old = _f(row.get("realized_pnl_quote") or row.get("pnl_quote"))
            if abs(old - trip.pnl_usdt) <= 0.015:
                continue
            row["realized_pnl_quote"] = round(trip.pnl_usdt, 4)
            row["pnl_quote"] = round(trip.pnl_usdt, 4)
            row["realized_pnl_pct"] = round(
                (trip.pnl_usdt / max(trip.buy_usdt, 1e-9)) * 100.0, 4
            )
            row["fee_total_quote"] = round(trip.fee_usdt, 4)
            row["fee_entry_quote"] = round(trip.fee_usdt * 0.5, 4)
            row["fee_exit_quote"] = round(trip.fee_usdt * 0.5, 4)
            row["bybit_pnl_synced"] = True
            row["bybit_order_sell"] = trip.sell_order_id
            result["trades_patched"] += 1

    if import_missing:
        existing_sigs = {
            (str(t.get("pair")), round(_f(t.get("quantity")), 4), str(t.get("closed_at") or "")[:16])
            for t in trades
            if isinstance(t, dict)
        }
        for miss in report.missing_in_bot:
            pair = str(miss.get("pair") or "")
            qty = round(_f(miss.get("qty")), 4)
            closed_at = str(miss.get("closed_at") or "")
            sig = (pair, qty, closed_at[:16])
            if sig in existing_sigs:
                continue
            closed_ts, _ = _parse_time(closed_at)
            trip = next(
                (
                    t
                    for t in report.round_trips
                    if t.pair == pair
                    and abs(t.qty - qty) < max(qty * 0.02, 0.5)
                    and t.closed_at[:16] == closed_at[:16]
                ),
                None,
            )
            if trip is None:
                trip = next(
                    (
                        t
                        for t in report.round_trips
                        if t.pair == pair
                        and abs(t.qty - qty) < max(qty * 0.02, 0.5)
                        and abs(t.closed_ts - closed_ts) < 300
                    ),
                    None,
                )
            if trip is None:
                continue
            entry = trip.entry_price
            exit_p = trip.exit_price
            pnl = trip.pnl_usdt
            trades.append(
                {
                    "pair": pair,
                    "side": "LONG",
                    "quote": "USDT",
                    "entry_price": entry,
                    "exit_price": exit_p,
                    "quantity": qty,
                    "realized_pnl_quote": round(pnl, 4),
                    "pnl_quote": round(pnl, 4),
                    "realized_pnl_pct": round((pnl / max(trip.buy_usdt, 1e-9)) * 100.0, 4),
                    "fee_total_quote": round(trip.fee_usdt, 4),
                    "fee_entry_quote": round(trip.fee_usdt * 0.5, 4),
                    "fee_exit_quote": round(trip.fee_usdt * 0.5, 4),
                    "exit_reason": "RECONCILE_CLOSE",
                    "duration_minutes": max(0.0, (trip.closed_ts - trip.opened_ts) / 60.0),
                    "opened_at": trip.opened_at,
                    "closed_at": trip.closed_at,
                    "trade_id": f"bybit_{trip.sell_order_id[-8:]}",
                    "source": "LIVE",
                    "live_or_shadow": "live",
                    "strategy": "EXCHANGE_RECONCILE",
                    "strategy_name": "EXCHANGE_RECONCILE",
                    "reconciled_bybit": True,
                    "bybit_order_buy": trip.buy_order_id,
                    "bybit_order_sell": trip.sell_order_id,
                    "trade_outcome_class": "excluded",
                    "counts_toward_strategy_learning": False,
                }
            )
            existing_sigs.add(sig)
            result["trades_imported"] += 1

    if result["trades_imported"] or result["trades_patched"]:
        payload = {
            "schema_version": 1,
            "updated_at": time.time(),
            "trades": trades,
        }
        _atomic_write_json(TRADE_HISTORY_JSON_PATH, payload)

    return result


def run_reconcile_from_csv(path: str, *, apply: bool = False) -> dict[str, Any]:
    from core.persistence.trade_history_json import load_trade_history_json, pnl_stats_epoch_ts

    with open(path, encoding="utf-8") as f:
        text = f.read()
    legs, transfers, latest_usdt_wallet = parse_bybit_transaction_csv(text)
    trips, open_lots = build_round_trips(legs)
    epoch = pnl_stats_epoch_ts()
    bot_trades = load_trade_history_json(raw=True)
    report = reconcile_against_bot(
        trips, transfers, bot_trades=bot_trades, epoch_ts=epoch, latest_usdt_wallet=latest_usdt_wallet
    )
    report.open_lots = open_lots

    out: dict[str, Any] = {
        "csv_path": path,
        "epoch_ts": epoch,
        "transfers": report.transfers,
        "capital": report.capital,
        "round_trips_since_epoch": len(report.round_trips),
        "matched": len(report.matched),
        "missing_in_bot": report.missing_in_bot,
        "extra_in_bot": report.extra_in_bot,
        "pnl_mismatch": report.pnl_mismatch,
        "open_lots": open_lots,
        "total_bybit_pnl": round(sum(t.pnl_usdt for t in report.round_trips), 4),
        "total_bot_pnl": round(
            sum(_f(m.get("bot_pnl")) for m in report.matched),
            4,
        ),
    }
    ledger_rows = trips_to_dashboard_rows(
        trips, bot_trades=bot_trades, epoch_ts=epoch
    )
    out["ledger_rows"] = len(ledger_rows)
    out["ledger_pnl"] = round(sum(_f(r.get("pnl_quote")) for r in ledger_rows), 4)

    if apply:
        out["apply"] = apply_reconciliation(report)
        out["ledger"] = save_bybit_trade_ledger(
            trips,
            bot_trades=bot_trades,
            epoch_ts=epoch,
            csv_path=path,
        )
        try:
            from core.risk.risk import RiskManager

            risk = RiskManager()
            risk.sync_streak_from_trade_history()
            out["risk_consecutive_losses"] = risk.state.consecutive_losses
        except Exception as e:
            out["risk_sync_error"] = str(e)
    return out
