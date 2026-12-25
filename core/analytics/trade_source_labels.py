"""
Trade source resolution for dashboard (LIVE / SHADOW / PAPER) — read-only, no execution changes.
"""

from __future__ import annotations

from typing import Any

import config

VALID = frozenset({"LIVE", "SHADOW", "PAPER"})


def resolve_trade_source(row: dict[str, Any] | None) -> str:
    """
    Map heterogeneous trade rows to LIVE | SHADOW | PAPER.

    Uses, in order: source, live_or_shadow, position_type, trading_mode, config TRADING_MODE.
    """
    if not isinstance(row, dict):
        return "PAPER"
    explicit = str(row.get("source") or row.get("trade_source") or "").strip().upper()
    if explicit in VALID:
        return explicit
    if row.get("is_shadow") in (True, "true", "1", 1):
        return "SHADOW"
    if row.get("is_live") in (True, "true", "1", 1):
        return "LIVE"
    if row.get("is_paper") in (True, "true", "1", 1):
        return "PAPER"
    em = str(row.get("execution_mode") or "").strip().lower()
    if em in ("shadow",):
        return "SHADOW"
    if em in ("live", "production"):
        return "LIVE"
    if em in ("paper", "sim", "simulation"):
        return "PAPER"
    los = str(
        row.get("live_or_shadow")
        or row.get("position_type")
        or row.get("mode")
        or ""
    ).strip().lower()
    if "shadow" in los:
        return "SHADOW"
    if los in ("live", "production"):
        return "LIVE"
    if los in ("paper", "sim"):
        return "PAPER"
    if str(row.get("policy_id") or row.get("policy") or "").strip() and str(
        row.get("source", "")
    ).upper() == "SHADOW":
        return "SHADOW"
    tm = str(row.get("trading_mode") or getattr(config, "TRADING_MODE", "paper") or "paper").lower()
    if tm == "live":
        return "LIVE"
    return "PAPER"


def source_pill_html(source: str) -> str:
    import html

    s = resolve_trade_source({"source": source}) if isinstance(source, str) else "PAPER"
    cls = "td-pill td-src-paper"
    if s == "LIVE":
        cls = "td-pill td-src-live"
    elif s == "SHADOW":
        cls = "td-pill td-src-shadow"
    return f'<span class="{cls}">{html.escape(s)}</span>'


def count_sources(rows: list[dict[str, Any]]) -> dict[str, int]:
    out = {"LIVE": 0, "SHADOW": 0, "PAPER": 0}
    for r in rows:
        if isinstance(r, dict):
            out[resolve_trade_source(r)] = out.get(resolve_trade_source(r), 0) + 1
    return out


def enrich_row_source(row: dict[str, Any]) -> dict[str, Any]:
    """Return copy with normalized ``source`` field."""
    out = dict(row)
    out["source"] = resolve_trade_source(out)
    return out
