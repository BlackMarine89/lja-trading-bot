"""
Sector momentum engine — multi-horizon performance with persistence filter.
"""

from __future__ import annotations

from typing import Any

MOMENTUM_STATES = ("ACCELERATING", "STABLE", "DECELERATING")


def _sector_avg(coins: list[dict[str, Any]], key: str) -> float:
    if not coins:
        return 0.0
    return sum(float(c.get(key) or 0) for c in coins) / len(coins)


def momentum_state(r1: float, r4: float, r24: float) -> str:
    """Avoid single-candle spikes — require alignment across horizons."""
    if r1 > 0.002 and r4 > r24 * 0.5 and r4 > 0:
        return "ACCELERATING"
    if r1 < -0.002 and r4 < r24 * 0.5 and r4 < 0:
        return "DECELERATING"
    return "STABLE"


def compute_sector_momentum(coin_rows: list[dict[str, Any]]) -> dict[str, Any]:
    buckets: dict[str, list[dict[str, Any]]] = {}
    for row in coin_rows:
        sec = str(row.get("sector") or "OTHER")
        buckets.setdefault(sec, []).append(row)

    sectors: dict[str, Any] = {}
    for sec, coins in buckets.items():
        if sec == "OTHER" or not coins:
            continue
        r1 = _sector_avg(coins, "r1h")
        r4 = _sector_avg(coins, "r4h")
        r24 = _sector_avg(coins, "r24h")
        sectors[sec] = {
            "1h_pct": round(r1 * 100.0, 3),
            "4h_pct": round(r4 * 100.0, 3),
            "24h_pct": round(r24 * 100.0, 3),
            "state": momentum_state(r1, r4, r24),
            "persistence": round(min(1.0, abs(r4) / max(abs(r1), 1e-6)), 3),
        }
    return {"sectors": sectors}
