"""
Sector breadth engine — participation within each sector.
"""

from __future__ import annotations

from typing import Any

BREADTH_LABELS = ("VERY_WEAK", "WEAK", "NEUTRAL", "STRONG", "VERY_STRONG")


def breadth_label(ratio: float) -> str:
    pct = ratio * 100.0 if ratio <= 1.0 else ratio
    if pct < 30:
        return "VERY_WEAK"
    if pct < 45:
        return "WEAK"
    if pct < 55:
        return "NEUTRAL"
    if pct < 70:
        return "STRONG"
    return "VERY_STRONG"


def compute_sector_breadth(coin_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """
    breadth = green_assets / total_assets per sector.
    Also tracks 1h/4h/24h green ratios when return fields present.
    """
    buckets: dict[str, list[dict[str, Any]]] = {}
    for row in coin_rows:
        sec = str(row.get("sector") or "OTHER")
        buckets.setdefault(sec, []).append(row)

    out: dict[str, Any] = {"sectors": {}, "history_point": {}}
    for sec, coins in buckets.items():
        if not coins:
            continue
        total = len(coins)

        def _green(key: str) -> float:
            up = sum(1 for c in coins if float(c.get(key) or 0) > 0)
            return up / max(total, 1)

        b24 = _green("r24h")
        b4 = _green("r4h")
        b1 = _green("r1h")
        primary = b24
        out["sectors"][sec] = {
            "breadth": round(primary, 4),
            "breadth_pct": round(primary * 100.0, 1),
            "label": breadth_label(primary),
            "1h": round(b1, 4),
            "4h": round(b4, 4),
            "24h": round(b24, 4),
            "green_count": int(round(primary * total)),
            "total_assets": total,
        }
    return out
