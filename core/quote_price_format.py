"""
Adaptive quote-currency price strings for dashboards and exit-intel.

Works for USDT micro-prices and IDR integer quotes (threshold-based compact).
"""

from __future__ import annotations

import math
from typing import Any

QUOTE_PRICE_COMPACT_THRESHOLD = 10_000


def format_quote_price(x: Any, *, compact: bool = True) -> str:
    """Format a single quote price for tables and labels."""
    try:
        v = float(x or 0)
    except (TypeError, ValueError):
        return "0"
    if not math.isfinite(v):
        return "0"
    av = abs(v)
    if not compact or av < QUOTE_PRICE_COMPACT_THRESHOLD:
        return f"{v:.0f}"
    sign = "-" if v < 0 else ""
    if av >= 1e9:
        return f"{sign}{av / 1e9:.2f}B"
    if av >= 1e6:
        return f"{sign}{av / 1e6:.2f}M"
    k = av / 1e3
    body = f"{k:.2f}".rstrip("0").rstrip(".")
    return f"{sign}{body}k"


def price_ladder_detail(pair: str, entry: float, cur: float, tp: float) -> str:
    """One-line ``entry → now → TP`` hint using adaptive prices."""
    try:
        e = float(entry or 0)
        c = float(cur or 0)
        t = float(tp or 0)
    except (TypeError, ValueError):
        return ""
    if e <= 0 and c <= 0 and t <= 0:
        return ""
    slug = (pair or "").strip()
    if "/" in slug:
        slug = slug.split("/", 1)[0].strip() or slug[:10]
    else:
        slug = (slug[:10] or "—").strip()
    parts: list[str] = []
    if e > 0:
        parts.append(format_quote_price(e))
    if c > 0:
        parts.append(format_quote_price(c))
    mid = " → ".join(parts) if parts else ""
    if t > 0:
        tail = f"TP {format_quote_price(t)}"
        if mid:
            return f"{slug}: {mid} → {tail}"
        return f"{slug}: {tail}"
    return f"{slug}: {mid}" if mid else ""


# Deprecated aliases — remove after downstream imports updated
format_idr_price = format_quote_price
IDR_COMPACT_THRESHOLD = QUOTE_PRICE_COMPACT_THRESHOLD
