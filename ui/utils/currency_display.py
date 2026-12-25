"""Exchange-aware currency labels for Rich terminal panels (no Streamlit dependency)."""

from __future__ import annotations

from typing import Any

import config


def currency_label() -> str:
    return str(getattr(config, "QUOTE_ASSET", "USDT") or "USDT").upper()


def compact_amount(x: Any) -> str:
    """Compact notional display — USDT or IDR based on QUOTE_ASSET."""
    try:
        v = float(x or 0)
    except (TypeError, ValueError):
        return "—"
    av = abs(v)
    quote = currency_label()
    if quote == "USDT":
        if av >= 1_000_000:
            return f"{v/1e6:.2f}M"
        if av >= 1_000:
            return f"{v/1e3:.2f}k"
        return f"{v:,.2f}"
    if av >= 1e12:
        return f"{v/1e12:.2f}T"
    if av >= 1e9:
        return f"{v/1e9:.2f}B"
    if av >= 1e6:
        return f"{v/1e6:.2f}M"
    if av >= 1e3:
        return f"{v/1e3:.1f}k"
    return f"{v:,.0f}"


def format_row_amount(v: Any, *, signed: bool = False) -> str:
    """Fixed-width friendly amount with currency suffix."""
    ccy = currency_label()
    try:
        n = float(v or 0)
    except (TypeError, ValueError):
        return f"— {ccy}"
    if signed:
        return f"{n:+,.2f} {ccy}"
    return f"{n:,.2f} {ccy}"
