"""
Telemetry money field labels — canonical ``*_quote`` keys map to display names.
"""

from __future__ import annotations

from typing import Any

from core.quote_money import fmt_money, quote_asset

_LABEL_MAP = {
    "cash_quote": "cash",
    "equity_quote": "equity",
    "balance_quote": "balance",
    "notional_quote": "notional",
    "capital_quote": "capital",
    "realized_pnl_quote": "realized_pnl",
    "unrealized_pnl_quote": "unrealized_pnl",
    "deployed_quote": "deployed",
    "pnl_quote": "pnl",
}


def telemetry_label(field: str) -> str:
    """Map internal field name to neutral telemetry label."""
    base = _LABEL_MAP.get(str(field or ""), str(field or ""))
    return f"{base}_{quote_asset().lower()}"


def format_money_telemetry(field: str, value: Any, *, precision: int = 2) -> str:
    """Format a money value for logs using active quote asset."""
    return f"{telemetry_label(field)}={fmt_money(value, precision=precision)}"
