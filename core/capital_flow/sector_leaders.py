"""
Sector leader engine — top performers within each sector.
"""

from __future__ import annotations

from typing import Any


def _leader_score(row: dict[str, Any]) -> float:
    r24 = float(row.get("r24h") or 0)
    vol = float(row.get("volume_expansion") or row.get("vol_ratio") or 1.0)
    r1 = float(row.get("r1h") or 0)
    persistence = 1.0 if r24 > 0 and r1 > 0 else 0.5 if r24 > 0 else 0.0
    return r24 * 40.0 + min(vol, 3.0) * 8.0 + persistence * 12.0


def compute_sector_leaders(coin_rows: list[dict[str, Any]], *, top_n: int = 3) -> dict[str, Any]:
    buckets: dict[str, list[dict[str, Any]]] = {}
    for row in coin_rows:
        sec = str(row.get("sector") or "OTHER")
        buckets.setdefault(sec, []).append(row)

    leaders: dict[str, list[dict[str, Any]]] = {}
    for sec, coins in buckets.items():
        if sec == "OTHER" or not coins:
            continue
        ranked = sorted(coins, key=_leader_score, reverse=True)[:top_n]
        leaders[sec] = [
            {
                "rank": i + 1,
                "pair": c.get("pair"),
                "base": str(c.get("pair") or "").split("/")[0],
                "r24h_pct": round(float(c.get("r24h") or 0) * 100.0, 2),
                "volume_expansion": round(float(c.get("volume_expansion") or 1.0), 2),
                "leader_score": round(_leader_score(c), 2),
            }
            for i, c in enumerate(ranked)
        ]
    return {"leaders": leaders, "updated_sectors": list(leaders.keys())}


def is_sector_leader(pair: str, leaders: dict[str, Any]) -> tuple[bool, int]:
    base = str(pair or "").split("/")[0].upper()
    for sec_rows in (leaders.get("leaders") or {}).values():
        for row in sec_rows:
            if str(row.get("base") or "").upper() == base:
                return True, int(row.get("rank") or 99)
    return False, 99
