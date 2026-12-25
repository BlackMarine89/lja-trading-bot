"""
Bybit spot fee extraction and net PnL helpers.

Uses exchange-reported fees when CCXT order/trades include them; falls back to
configured taker rates (0.1% per leg on Bybit).
"""

from __future__ import annotations

from typing import Any

import config

_USDT_LIKE = frozenset({"USDT", "USD", "USDC"})


def _f(x: Any, default: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def taker_fee_rate(side: str) -> float:
    s = str(side or "").lower()
    if s in ("sell", "ask"):
        return float(getattr(config, "FEE_TAKER_SELL", 0.00075) or 0.001)
    return float(getattr(config, "FEE_TAKER_BUY", 0.00075) or 0.001)


def estimate_taker_fee_usdt(notional_usdt: float, side: str) -> float:
    n = max(0.0, _f(notional_usdt))
    if n <= 0:
        return 0.0
    return round(n * taker_fee_rate(side), 6)


def _fee_from_fee_obj(fee_obj: Any) -> float:
    if not isinstance(fee_obj, dict):
        return 0.0
    cur = str(fee_obj.get("currency") or "").upper()
    cost = _f(fee_obj.get("cost"))
    if cost <= 0:
        return 0.0
    if cur in _USDT_LIKE:
        return cost
    return 0.0


def extract_fee_usdt_from_order(order: dict[str, Any] | None) -> tuple[float, str]:
    """
    Parse CCXT order dict for USDT fee paid on this fill.

    Returns (fee_usdt, source) where source is ``exchange`` or ``missing``.
    """
    if not isinstance(order, dict):
        return 0.0, "missing"

    total = _fee_from_fee_obj(order.get("fee"))
    if total > 0:
        return round(total, 6), "exchange"

    fees = order.get("fees")
    if isinstance(fees, list):
        for item in fees:
            total += _fee_from_fee_obj(item)
        if total > 0:
            return round(total, 6), "exchange"

    trade_sum = 0.0
    for tr in order.get("trades") or []:
        if not isinstance(tr, dict):
            continue
        trade_sum += _fee_from_fee_obj(tr.get("fee"))
        fcost = _f(tr.get("fee", {}).get("cost") if isinstance(tr.get("fee"), dict) else 0)
        if fcost > 0 and str((tr.get("fee") or {}).get("currency", "")).upper() in _USDT_LIKE:
            trade_sum += fcost
    if trade_sum > 0:
        return round(trade_sum, 6), "exchange"

    return 0.0, "missing"


def resolve_fill_fee_usdt(
    order: dict[str, Any] | None,
    *,
    notional_usdt: float,
    side: str,
) -> tuple[float, str]:
    """Exchange fee if present, else estimate from notional."""
    fee, src = extract_fee_usdt_from_order(order)
    if fee > 0:
        return fee, src
    est = estimate_taker_fee_usdt(notional_usdt, side)
    return est, "estimated"


def compute_net_pnl_quote(
    entry_price: float,
    exit_price: float,
    qty: float,
    *,
    fee_entry: float = 0.0,
    fee_exit: float = 0.0,
) -> tuple[float, float, float, float, float]:
    """
    Returns (gross_pnl, fee_buy, fee_sell, total_fee, net_pnl) in quote (USDT).
    """
    q = max(0.0, _f(qty))
    entry = _f(entry_price)
    exit_p = _f(exit_price)
    gross = (exit_p - entry) * q if q > 0 and entry > 0 else 0.0
    f_buy = max(0.0, _f(fee_entry))
    f_sell = max(0.0, _f(fee_exit))
    if f_buy <= 0 and q > 0 and entry > 0:
        f_buy = estimate_taker_fee_usdt(entry * q, "buy")
    if f_sell <= 0 and q > 0 and exit_p > 0:
        f_sell = estimate_taker_fee_usdt(exit_p * q, "sell")
    total = f_buy + f_sell
    net = gross - total
    return gross, f_buy, f_sell, total, net


def estimate_round_trip_fee_usdt(notional_usdt: float) -> float:
    """Worst-case taker buy + sell on ``notional_usdt``."""
    n = max(0.0, _f(notional_usdt))
    return round(
        estimate_taker_fee_usdt(n, "buy") + estimate_taker_fee_usdt(n, "sell"),
        6,
    )


def closed_trade_fee_breakdown(
    *,
    entry_price: float,
    exit_price: float,
    qty: float,
    fee_entry: float = 0.0,
    fee_exit: float = 0.0,
) -> dict[str, float]:
    """
    Mandatory fee-inclusive PnL for any closed trade (live, paper, reconcile).

    Uses actual fee legs when provided; otherwise estimates from config taker rates.
    """
    gross, f_buy, f_sell, f_total, net = compute_net_pnl_quote(
        entry_price,
        exit_price,
        qty,
        fee_entry=fee_entry,
        fee_exit=fee_exit,
    )
    cost = max(1e-9, _f(entry_price) * max(0.0, _f(qty)))
    net_pct = (net / cost) * 100.0 if cost > 0 else 0.0
    return {
        "pnl_gross_quote": round(gross, 4),
        "fee_entry_quote": round(f_buy, 4),
        "fee_exit_quote": round(f_sell, 4),
        "fee_total_quote": round(f_total, 4),
        "pnl_quote": round(net, 2),
        "pnl_pct_net": round(net_pct, 4),
    }


def apply_fees_to_position(pos: Any, *, sell_fee: float = 0.0) -> dict[str, float]:
    """
    Compute net PnL with fees and write fee fields back onto ``pos``.
    """
    entry = _f(getattr(pos, "entry_price", 0))
    exit_p = _f(getattr(pos, "exit_price", 0))
    qty = _f(getattr(pos, "qty", 0) or getattr(pos, "real_qty", 0))
    f_entry = _f(getattr(pos, "fee_entry_quote", 0))
    f_exit = sell_fee if sell_fee > 0 else _f(getattr(pos, "fee_exit_quote", 0))
    breakdown = closed_trade_fee_breakdown(
        entry_price=entry,
        exit_price=exit_p,
        qty=qty,
        fee_entry=f_entry,
        fee_exit=f_exit,
    )
    try:
        pos.pnl = breakdown["pnl_quote"]
        pos.pnl_gross_quote = breakdown["pnl_gross_quote"]
        pos.fee_entry_quote = breakdown["fee_entry_quote"]
        pos.fee_exit_quote = breakdown["fee_exit_quote"]
    except Exception:
        pass
    return breakdown
