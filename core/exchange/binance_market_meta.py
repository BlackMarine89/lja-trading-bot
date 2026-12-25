"""Binance spot market metadata — precision and min-notional from CCXT markets."""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def _ensure_markets_loaded(ex: Any) -> None:
    markets = getattr(ex, "markets", None)
    if not markets:
        ex.load_markets()


def market_for_pair(ex: Any, pair: str) -> dict[str, Any]:
    from binance_executor import canonical_execution_pair

    norm = canonical_execution_pair(pair)
    _ensure_markets_loaded(ex)
    if norm in ex.markets:
        return dict(ex.markets[norm])
    return dict(ex.market(norm))


def precision_fields(market: dict[str, Any]) -> dict[str, Any]:
    prec = market.get("precision") or {}
    limits = market.get("limits") or {}
    amount_lim = limits.get("amount") or {}
    cost_lim = limits.get("cost") or {}
    price_lim = limits.get("price") or {}
    return {
        "amount_precision": prec.get("amount"),
        "price_precision": prec.get("price"),
        "min_amount": amount_lim.get("min"),
        "max_amount": amount_lim.get("max"),
        "min_cost": cost_lim.get("min"),
        "max_cost": cost_lim.get("max"),
        "min_price": price_lim.get("min"),
        "max_price": price_lim.get("max"),
    }


def exchange_min_notional(market: dict[str, Any], *, price: float = 0.0) -> float:
    fields = precision_fields(market)
    cost_min = _f(fields.get("min_cost"))
    if cost_min > 0:
        return cost_min
    amt_min = _f(fields.get("min_amount"))
    px = _f(price)
    if amt_min > 0 and px > 0:
        return amt_min * px
    return 0.0


def resolve_effective_min_notional(pair: str, *, price: float = 0.0) -> tuple[float, float, float]:
    config_min = _f(getattr(config, "MIN_ORDER_VALUE_QUOTE", 0))
    exchange_min = 0.0
    try:
        from data import get_live_exchange_binance

        ex = get_live_exchange_binance()
        market = market_for_pair(ex, pair)
        exchange_min = exchange_min_notional(market, price=price)
    except Exception:
        log.debug("[BINANCE_MIN_NOTIONAL] market metadata unavailable", exc_info=True)

    effective = max(config_min, exchange_min) if exchange_min > 0 else config_min
    log.info(
        "[BINANCE_MIN_NOTIONAL] pair=%s exchange_min=%.8f config_min=%.8f effective_min=%.8f",
        pair,
        exchange_min,
        config_min,
        effective,
    )
    return exchange_min, config_min, effective


def _base_free_balance(ex: Any, pair: str) -> float:
    base = str(pair).split("/")[0].upper()
    try:
        bal = ex.fetch_balance()
        free_map = bal.get("free") or {}
        if isinstance(free_map, dict):
            return float(free_map.get(base, 0) or 0)
    except Exception:
        log.debug("[BINANCE_BALANCE] free fetch failed pair=%s", pair, exc_info=True)
    return 0.0


def resolve_sell_qty_from_wallet(
    ex: Any,
    pair: str,
    *,
    qty: float,
    price: float,
) -> tuple[float, float, dict[str, Any]]:
    requested = max(_f(qty), 0.0)
    free = _base_free_balance(ex, pair)
    candidate = min(requested, free) if free > 0 else requested
    if free > 0 and candidate < requested - 1e-12:
        log.warning(
            "[BINANCE_SELL_CLAMP] pair=%s requested=%.8f free=%.8f capped=%.8f",
            pair,
            requested,
            free,
            candidate,
        )
    qty_out, price_out, meta = apply_order_precision(ex, pair, qty=candidate, price=price)
    meta["free_balance"] = free
    meta["requested_qty"] = requested
    return qty_out, price_out, meta


def apply_order_precision(
    ex: Any,
    pair: str,
    *,
    qty: float,
    price: float,
) -> tuple[float, float, dict[str, Any]]:
    market = market_for_pair(ex, pair)
    fields = precision_fields(market)
    qty_out = float(ex.amount_to_precision(pair, qty))
    price_out = float(ex.price_to_precision(pair, price))
    cost = qty_out * price_out
    log.info(
        "[BINANCE_PRECISION] pair=%s qty=%.12f price=%.12f cost=%.8f "
        "amount_precision=%s price_precision=%s",
        pair,
        qty_out,
        price_out,
        cost,
        fields.get("amount_precision"),
        fields.get("price_precision"),
    )
    meta = {**fields, "qty": qty_out, "price": price_out, "cost": cost}
    return qty_out, price_out, meta
