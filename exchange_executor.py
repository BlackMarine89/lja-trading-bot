"""Exchange-agnostic execution facade — routes to Bybit or Binance."""

from __future__ import annotations

from typing import Any

import config


def active_exchange() -> str:
    return str(getattr(config, "EXCHANGE", "binance") or "binance").strip().lower()


def is_bybit() -> bool:
    return active_exchange() == "bybit"


def is_binance() -> bool:
    return active_exchange() == "binance"


def _buy_result_class():
    if is_binance():
        from binance_executor import BuyResult as cls

        return cls
    from bybit_executor import BuyResult as cls

    return cls


def canonical_execution_pair(pair: str) -> str:
    if is_binance():
        from binance_executor import canonical_execution_pair as fn

        return fn(pair)
    from bybit_executor import canonical_execution_pair as fn

    return fn(pair)


def fetch_orderbook(pair: str) -> dict[str, Any]:
    if is_binance():
        from binance_executor import fetch_orderbook_binance

        return fetch_orderbook_binance(pair)
    from bybit_executor import fetch_orderbook_bybit

    return fetch_orderbook_bybit(pair)


def limit_buy(pair: str, usdt_amount: float, *, dry_run: bool = False) -> dict[str, Any]:
    if is_binance():
        from binance_executor import binance_limit_buy

        return binance_limit_buy(pair, usdt_amount, dry_run=dry_run)
    from bybit_executor import bybit_limit_buy

    return bybit_limit_buy(pair, usdt_amount, dry_run=dry_run)


def limit_sell(pair: str, qty: float, *, dry_run: bool = False) -> dict[str, Any]:
    if is_binance():
        from binance_executor import binance_limit_sell

        return binance_limit_sell(pair, qty, dry_run=dry_run)
    from bybit_executor import bybit_limit_sell

    return bybit_limit_sell(pair, qty, dry_run=dry_run)


def fetch_balance() -> dict[str, float]:
    if is_binance():
        from binance_executor import fetch_binance_balance

        return fetch_binance_balance()
    from bybit_executor import fetch_bybit_balance

    return fetch_bybit_balance()


def fetch_reported_equity() -> float:
    if is_binance():
        from binance_executor import fetch_binance_reported_equity

        return fetch_binance_reported_equity()
    from bybit_executor import fetch_bybit_reported_equity

    return fetch_bybit_reported_equity()


def get_live_exchange() -> Any:
    if is_binance():
        from data import get_live_exchange_binance

        return get_live_exchange_binance()
    from data import get_live_exchange_bybit

    return get_live_exchange_bybit()


BuyResult = _buy_result_class()
