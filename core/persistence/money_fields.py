"""
Read/write money fields using canonical ``*_quote`` keys with legacy ``*_idr`` fallback.
"""

from __future__ import annotations

from typing import Any

# canonical → legacy (read fallback)
_QUOTE_TO_LEGACY: dict[str, str] = {
    "equity_quote": "equity_quote",
    "cash_quote": "cash_quote",
    "crypto_mtm_quote": "crypto_mtm_quote",
    "balance_quote": "balance_quote",
    "true_pnl_quote": "true_pnl_quote",
    "trading_pnl_quote": "trading_pnl_quote",
    "total_realized_pnl_quote": "total_realized_pnl_quote",
    "total_unrealized_pnl_quote": "total_unrealized_pnl_quote",
    "realized_pnl_quote": "realized_pnl_quote",
    "unrealized_pnl_quote": "unrealized_pnl_quote",
    "pnl_quote": "pnl_quote",
    "notional_quote": "notional_quote",
    "open_notional_quote": "open_notional_quote",
    "worst_case_sl_loss_quote": "worst_case_sl_loss_quote",
    "total_open_risk_quote": "total_open_risk_quote",
    "avg_win_quote": "avg_win_quote",
    "avg_loss_quote": "avg_loss_quote",
    "best_trade_quote": "best_trade_quote",
    "worst_trade_quote": "worst_trade_quote",
    "initial_capital_quote": "initial_capital_quote",
    "peak_equity_quote": "peak_equity_quote",
    "spread_cost_quote": "spread_cost_quote",
    "friction_quote": "friction_quote",
    "floor_quote": "floor_quote",
    "unrealized_quote": "unrealized_quote",
    "capital_quote": "capital_quote",
    "deployed_quote": "deployed_quote",
    "net_capital_quote": "net_capital_quote",
    "fee_entry_quote": "fee_entry_quote",
    "fee_exit_quote": "fee_exit_quote",
    "fee_total_quote": "fee_total_quote",
    "last_equity_quote": "last_equity_quote",
}

_LEGACY_TO_QUOTE = {v: k for k, v in _QUOTE_TO_LEGACY.items()}


def legacy_key(quote_key: str) -> str:
    if quote_key.endswith("_quote"):
        return quote_key.replace("_quote", "_idr")
    return _QUOTE_TO_LEGACY.get(quote_key, quote_key)


def quote_key(field: str) -> str:
    if field.endswith("_quote"):
        return field
    if field.endswith("_idr"):
        return field.replace("_idr", "_quote")
    return _LEGACY_TO_QUOTE.get(field, field)


def read_money(d: dict[str, Any] | None, field: str, default: float = 0.0) -> float:
    """Read money from dict — prefers ``*_quote``, falls back to ``*_idr``."""
    if not isinstance(d, dict):
        return default
    canon = quote_key(field)
    legacy = legacy_key(canon)
    for key in (canon, legacy, field):
        if key in d and d[key] is not None:
            try:
                return float(d[key])
            except (TypeError, ValueError):
                continue
    return default


def set_money(d: dict[str, Any], field: str, value: Any) -> None:
    """Write canonical ``*_quote`` key (drops legacy ``*_idr`` on write)."""
    canon = quote_key(field)
    legacy = legacy_key(canon)
    d[canon] = value
    d.pop(legacy, None)


def migrate_dict_money_fields(d: dict[str, Any]) -> dict[str, Any]:
    """In-place: copy ``*_idr`` → ``*_quote`` and remove legacy keys."""
    if not isinstance(d, dict):
        return d
    for legacy, canon in _LEGACY_TO_QUOTE.items():
        if legacy in d and canon not in d:
            d[canon] = d[legacy]
        d.pop(legacy, None)
    for v in d.values():
        if isinstance(v, dict):
            migrate_dict_money_fields(v)
        elif isinstance(v, list):
            for item in v:
                if isinstance(item, dict):
                    migrate_dict_money_fields(item)
    return d
