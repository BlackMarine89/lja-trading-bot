"""
Smart watchlist fallback when scanner fails or ranks zero candidates.

Priority:
  1. Protected / open-position pairs
  2. Previous high-confidence ranked candidates (persisted)
  3. Major liquid pairs (BTC, ETH, SOL, …)
  4. Config FALLBACK_PAIRS
"""

from __future__ import annotations

from typing import Any, Optional

import config
from core.analysis.market_scanner import normalize_pair
from core.data import scanner_state

_MAJOR_LIQUID = (
    "BTC/IDR",
    "ETH/IDR",
    "SOL/IDR",
    "BNB/IDR",
    "XRP/IDR",
    "USDT/IDR",
)


def build_smart_fallback_watchlist(
    *,
    protected_pairs: Optional[list[str]] = None,
    max_size: int = 15,
    reason: str = "scan_failed",
) -> dict[str, Any]:
    """Build a deterministic fallback watchlist + metadata for dashboard."""
    protected_pairs = protected_pairs or []
    max_size = max(3, int(max_size or 15))
    seen: set[str] = set()
    watchlist: list[str] = []
    prev_ranked = scanner_state.persisted_ranked()

    def _add(p: str) -> None:
        n = normalize_pair(p)
        if not n or n in seen:
            return
        seen.add(n)
        watchlist.append(n)

    for p in protected_pairs:
        _add(p)
        if len(watchlist) >= max_size:
            break
    try:
        from core.intelligence.bybit_radar_pairs import list_radar_pairs

        for p in list_radar_pairs():
            _add(p)
            if len(watchlist) >= max_size:
                break
    except Exception:
        pass

    if len(watchlist) < max_size:
        ranked_sorted = sorted(
            [r for r in prev_ranked if isinstance(r, dict)],
            key=lambda r: float(r.get("market_score", r.get("predictive_confidence", 0)) or 0),
            reverse=True,
        )
        for r in ranked_sorted:
            _add(str(r.get("pair", "")))
            if len(watchlist) >= max_size:
                break

    if len(watchlist) < max_size:
        for p in _MAJOR_LIQUID:
            _add(p)
            if len(watchlist) >= max_size:
                break

    if len(watchlist) < max_size:
        for p in getattr(config, "FALLBACK_PAIRS", []) or []:
            _add(str(p))
            if len(watchlist) >= max_size:
                break

    if not watchlist:
        watchlist = ["BTC/IDR", "ETH/IDR"]

    meta = {
        "fallback_active": True,
        "fallback_reason": str(reason or "unknown")[:80],
        "fallback_source": "smart_fallback",
        "watchlist_size": len(watchlist),
        "scanner_mode": "fallback",
    }
    return {
        "watchlist": watchlist[:max_size],
        "ranked_candidates": prev_ranked[:10],
        "scan_meta": meta,
        "market_health": {
            "scanner_health": "fallback",
            "liquidity_condition": "unknown",
        },
    }
