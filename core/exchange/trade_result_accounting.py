"""
Net-of-fee trade result classification and exit economics.

Round-trip Bybit taker ≈ 0.2%. Gross price wins below that are fee churn, not wins.
"""

from __future__ import annotations

from typing import Any

import config
from core.exchange.bybit_fee import closed_trade_fee_breakdown


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def _trade_qty(trade: dict[str, Any]) -> float:
    """Resolve fill size from trade dict (trade_history uses ``quantity``)."""
    return _f(
        trade.get("qty")
        or trade.get("real_qty")
        or trade.get("size")
        or trade.get("quantity")
    )


def _stored_net_pnl_quote(trade: dict[str, Any]) -> float | None:
    for key in ("realized_pnl_quote", "pnl_quote", "pnl"):
        if trade.get(key) is not None:
            return _f(trade.get(key))
    return None


def _finalize_stored_net_pnl(out: dict[str, Any], *, net: float) -> dict[str, Any]:
    """Trust persisted net PnL when size is unknown — do not re-estimate fees."""
    entry = _f(out.get("entry_price") or out.get("entry"))
    qty = _trade_qty(out)
    notional = entry * qty if entry > 0 and qty > 0 else _f(
        out.get("notional") or out.get("notional_usdt") or out.get("notional_quote") or 20.0
    )
    out["pnl_quote"] = round(net, 2)
    out["realized_pnl_quote"] = round(net, 2)
    if out.get("pnl_pct") is not None:
        out["realized_pnl_pct"] = out.get("pnl_pct")
    out["result"] = classify_trade_result(net, notional_quote=notional)
    return out


def round_trip_fee_frac() -> float:
    return float(getattr(config, "FEE_ROUND_TRIP_TAKER", 0.0015) or 0.002)


def min_net_win_quote(notional_quote: float = 0.0) -> float:
    """Minimum net USDT/quote profit to count as a win (not fee churn)."""
    floor = float(getattr(config, "MIN_NET_WIN_QUOTE", 0.03) or 0.03)
    n = max(0.0, _f(notional_quote))
    if n > 0:
        fee_est = n * round_trip_fee_frac()
        floor = max(floor, fee_est * 0.35)
    return floor


def position_notional_quote(pos: Any) -> float:
    entry = _f(getattr(pos, "entry_price", 0))
    qty = _f(
        getattr(pos, "qty", 0)
        or getattr(pos, "real_qty", 0)
        or getattr(pos, "quantity", 0)
    )
    if entry > 0 and qty > 0:
        return entry * qty
    return _f(getattr(pos, "notional_quote", 0) or getattr(pos, "notional_usdt", 0))


def net_close_breakdown(
    pos: Any,
    exit_price: float,
    *,
    qty: float | None = None,
) -> dict[str, float]:
    entry = _f(getattr(pos, "entry_price", 0))
    q = _f(qty if qty is not None else getattr(pos, "qty", 0) or getattr(pos, "real_qty", 0))
    return closed_trade_fee_breakdown(
        entry_price=entry,
        exit_price=_f(exit_price),
        qty=q,
        fee_entry=_f(getattr(pos, "fee_entry_quote", 0)),
        fee_exit=_f(getattr(pos, "fee_exit_quote", 0)),
    )


def net_profit_frac_at_price(pos: Any, current_price: float) -> float:
    """Net return fraction at mark price (0.002 = 0.2% after fees)."""
    entry = _f(getattr(pos, "entry_price", 0))
    if entry <= 0:
        return 0.0
    bd = net_close_breakdown(pos, current_price)
    cost = max(1e-12, position_notional_quote(pos))
    return bd["pnl_quote"] / cost


def exit_net_profitable(pos: Any, current_price: float) -> bool:
    """True when closing at ``current_price`` yields net PnL above win floor."""
    bd = net_close_breakdown(pos, current_price)
    notional = position_notional_quote(pos)
    return bd["pnl_quote"] > min_net_win_quote(notional)


def classify_trade_result(
    net_pnl_quote: float,
    *,
    notional_quote: float = 0.0,
) -> str:
    """
    win | loss | breakeven — always based on net quote PnL after fees.

    - Any net < 0 → loss (small losses are still losses).
    - Net above win floor → win.
    - Otherwise (0 or sub-threshold positive) → breakeven.
    """
    net = _f(net_pnl_quote)
    if net < 0:
        return "loss"
    band = min_net_win_quote(notional_quote)
    if net > band:
        return "win"
    return "breakeven"


def enrich_trade_fee_accounting(trade: dict[str, Any]) -> dict[str, Any]:
    """
    Recompute fee fields + net PnL + result for a closed trade dict.

    Safe for legacy rows missing fee_included.
    """
    out = dict(trade)
    if out.get("fee_included") and out.get("pnl_quote") is not None:
        entry = _f(out.get("entry_price") or out.get("entry"))
        qty = _trade_qty(out)
        notional = entry * qty if entry > 0 and qty > 0 else _f(
            out.get("notional") or out.get("notional_usdt") or 20.0
        )
        net = _f(out.get("pnl_quote"))
        out["result"] = classify_trade_result(net, notional_quote=notional)
        out["realized_pnl_quote"] = round(net, 2)
        if out.get("pnl_pct") is not None:
            out["realized_pnl_pct"] = out.get("pnl_pct")
        return out
    entry = _f(out.get("entry_price") or out.get("entry"))
    exit_p = _f(out.get("exit_price") or out.get("exit"))
    stored = _stored_net_pnl_quote(out)
    qty = _trade_qty(out)
    if qty <= 0 and entry > 0:
        n = _f(out.get("notional") or out.get("notional_usdt") or out.get("notional_quote"))
        if n > 0:
            qty = n / entry
    if qty <= 0 and entry > 0 and exit_p != entry and stored is not None:
        gross_frac = (exit_p / entry) - 1.0
        # Near-flat exits make qty inference numerically unstable (fee explosion).
        min_frac = 0.0005  # 0.05% minimum move to infer size from net PnL
        if abs(gross_frac) >= min_frac:
            qty = abs(stored / (gross_frac * entry))
    if qty <= 0 and stored is None and entry > 0:
        pair = str(out.get("pair") or "")
        quote = pair.split("/")[-1].upper() if "/" in pair else ""
        approx_n = 20.0 if quote == "USDT" else 250_000.0 if quote == "IDR" else 0.0
        if approx_n > 0:
            qty = approx_n / entry
    if entry <= 0 or exit_p <= 0:
        stored = _stored_net_pnl_quote(out)
        if stored is not None:
            return _finalize_stored_net_pnl(out, net=stored)
        return out
    if qty <= 0:
        stored = _stored_net_pnl_quote(out)
        if stored is not None:
            return _finalize_stored_net_pnl(out, net=stored)
        return out

    # Fee-explosion guard: if the (possibly inferred) size implies an absurd
    # notional vs the bot's real position sizing, the fee recompute is unreliable
    # (near-flat exit → qty inference blows up). Trust the stored net PnL instead
    # of inventing a giant fee (fixes dashboard PnL distortion, e.g. ZBT/MMT).
    if entry > 0 and qty > 0:
        _sane_cap = float(getattr(config, "FEE_RECOMPUTE_MAX_NOTIONAL", 2000.0) or 2000.0)
        if entry * qty > _sane_cap:
            _stored2 = _stored_net_pnl_quote(out)
            if _stored2 is not None:
                return _finalize_stored_net_pnl(out, net=_stored2)

    pair = str(out.get("pair") or "")
    quote = pair.split("/")[-1].upper() if "/" in pair else ""
    fee_entry = _f(out.get("fee_entry_quote"))
    fee_exit = _f(out.get("fee_exit_quote"))
    if fee_entry <= 0 and fee_exit <= 0 and quote == "IDR":
        buy_n = entry * qty
        sell_n = exit_p * qty
        # Indodax taker rates from config (buy + sell on IDR notional)
        fee_entry = buy_n * float(getattr(config, "FEE_TAKER_BUY", 0.00075) or 0.0035)
        fee_exit = sell_n * float(getattr(config, "FEE_TAKER_SELL", 0.00075) or 0.0056)
        gross = (exit_p - entry) * qty
        total_fee = fee_entry + fee_exit
        net = gross - total_fee
        notional = entry * qty
        net_pct = (net / notional) * 100.0 if notional > 0 else 0.0
        out["pnl_gross_quote"] = round(gross, 4)
        out["fee_entry_quote"] = round(fee_entry, 4)
        out["fee_exit_quote"] = round(fee_exit, 4)
        out["fee_total_quote"] = round(total_fee, 4)
        out["pnl_quote"] = round(net, 2)
        out["realized_pnl_quote"] = round(net, 2)
        out["pnl_pct"] = round(net_pct, 4)
        out["realized_pnl_pct"] = round(net_pct, 4)
        out["pnl_pct_gross"] = round(((exit_p / entry) - 1.0) * 100.0, 4) if entry > 0 else 0.0
        out["fee_included"] = True
        out["result"] = classify_trade_result(net, notional_quote=notional)
        return out

    bd = closed_trade_fee_breakdown(
        entry_price=entry,
        exit_price=exit_p,
        qty=qty,
        fee_entry=fee_entry,
        fee_exit=fee_exit,
    )
    notional = entry * qty
    net = bd["pnl_quote"]
    gross_pct = ((exit_p / entry) - 1.0) * 100.0 if entry > 0 else 0.0

    out["pnl_gross_quote"] = bd["pnl_gross_quote"]
    out["fee_entry_quote"] = bd["fee_entry_quote"]
    out["fee_exit_quote"] = bd["fee_exit_quote"]
    out["fee_total_quote"] = bd["fee_total_quote"]
    out["pnl_quote"] = net
    out["realized_pnl_quote"] = net
    out["pnl_pct"] = bd["pnl_pct_net"]
    out["realized_pnl_pct"] = bd["pnl_pct_net"]
    out["pnl_pct_gross"] = round(gross_pct, 4)
    out["fee_included"] = True
    out["result"] = classify_trade_result(net, notional_quote=notional)
    return out
