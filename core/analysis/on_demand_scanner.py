"""
On-demand scanner helpers for V4 Phase 4.

Stage-1 lite refresh (~1s) replaces periodic full stage-2 bulk scan.
Deep analysis runs only for explicit pair lists (event candidates / WS gaps).
"""

from __future__ import annotations

import logging
import time
from typing import Any

import config

from core.analysis import market_data
from core.analysis.market_scanner import (
    _hard_reject,
    normalize_pair,
)
from core.analysis.pair_validation import is_valid_trading_pair
from core.data import api_budget
from core.data.api_budget import PRIORITY_LOW, PRIORITY_MEDIUM

log = logging.getLogger(__name__)


def refresh_watchlist_stage1_only(
    *,
    protected_pairs: list[str] | None = None,
    max_watch: int | None = None,
) -> dict[str, Any]:
    """Bulk ticker filter only — no per-pair OHLCV stage 2."""
    t0 = time.time()
    protected = {normalize_pair(p) for p in (protected_pairs or []) if p}
    top_n = int(max_watch or getattr(config, "SCANNER_STAGE1_TOP_N", 80) or 80)
    all_tickers = market_data.fetch_all_tickers_quote(priority=PRIORITY_LOW)
    candidates: list[tuple[str, dict]] = []
    for norm, ticker in (all_tickers or {}).items():
        if not is_valid_trading_pair(norm):
            continue
        volume = float(ticker.get("volume", 0) or 0)
        spread_frac = market_data.spread_from_ticker(ticker)
        hard = _hard_reject(pair=norm, ticker=ticker, volume=volume, spread_frac=spread_frac)
        if hard:
            continue
        pct = float(ticker.get("percentage", 0) or 0)
        candidates.append((norm, {"volume": volume, "pct_change": pct, "spread": spread_frac}))

    candidates.sort(
        key=lambda x: (float(x[1].get("volume", 0)), abs(float(x[1].get("pct_change", 0)))),
        reverse=True,
    )
    watchlist = [p for p, _ in candidates[:top_n]]
    for p in protected:
        if p not in watchlist:
            watchlist.insert(0, p)
    watchlist = list(dict.fromkeys(watchlist))[: top_n + len(protected)]
    elapsed_ms = (time.time() - t0) * 1000.0
    log.info(
        "[ON_DEMAND_SCAN] stage1_only watchlist=%s elapsed_ms=%.0f universe=%s",
        len(watchlist),
        elapsed_ms,
        len(all_tickers or {}),
    )
    return {
        "watchlist": watchlist,
        "ranked_candidates": [],
        "scan_meta": {"mode": "stage1_only", "elapsed_ms": elapsed_ms, "universe": len(all_tickers or {})},
    }


def deep_analyze_pairs(
    pairs: list[str],
    *,
    btc_bias: str = "neutral",
    risk: Any | None = None,
) -> list[dict[str, Any]]:
    """Lightweight OHLCV fetch + proxy score for pairs missing WS watcher data."""
    from core.analysis.market_scanner import (
        _compute_atr_pct,
        _volume_spike_ratio,
        fetch_ohlcv,
    )
    from core.prediction.continuation_exhaustion import assess_continuation_exhaustion

    del risk, btc_bias
    clean = [normalize_pair(p) for p in (pairs or []) if p][:8]
    ranked: list[dict[str, Any]] = []
    t0 = time.time()
    deadline = t0 + float(getattr(config, "EVENT_ON_DEMAND_DEEP_DEADLINE_S", 8) or 8)

    for pair in clean:
        if time.time() > deadline:
            break
        if not api_budget.can_request(PRIORITY_MEDIUM, "ohlcv"):
            break
        df_primary = fetch_ohlcv(pair, timeframe=config.TIMEFRAME_PRIMARY, limit=80)
        if df_primary is None or df_primary.empty:
            continue
        if assess_continuation_exhaustion(df_primary).get("blocked"):
            continue
        atr_pct = _compute_atr_pct(df_primary)
        vol_ratio = _volume_spike_ratio(df_primary)
        proxy = min(3.0, vol_ratio) * 0.35 + min(3.0, atr_pct) * 0.25 + 0.4
        ranked.append(
            {
                "pair": pair,
                "market_score": round(proxy, 4),
                "vol_ratio": round(vol_ratio, 3),
                "atr_pct": round(atr_pct, 4),
                "source": "on_demand_deep",
            }
        )

    ranked.sort(key=lambda r: float(r.get("market_score") or 0), reverse=True)
    log.info(
        "[ON_DEMAND_SCAN] deep pairs=%s ranked=%s elapsed_ms=%.0f",
        len(clean),
        len(ranked),
        (time.time() - t0) * 1000.0,
    )
    return ranked
