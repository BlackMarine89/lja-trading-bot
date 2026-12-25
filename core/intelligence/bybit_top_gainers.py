"""
Bybit-style top gainers board (24h % change from bulk ticker API).

Mirrors the intent of Bybit Markets → Opportunities → Top Gainers without scraping the web UI.
Feeds scanner deep analysis, watchlist priority, trending registry, live score boost, and shadow feed.
"""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def enabled() -> bool:
    ex = str(getattr(config, "EXCHANGE", "binance") or "binance").strip().lower()
    if ex not in ("bybit", "binance"):
        return False
    return bool(getattr(config, "BYBIT_TOP_GAINERS_ATTENTION_ENABLED", True))


def build_top_gainers_board(
    candidates_fast: list[tuple[str, dict[str, Any]]],
    *,
    max_n: int | None = None,
    min_pct: float | None = None,
) -> list[dict[str, Any]]:
    """
    Rank USDT pairs by positive 24h percentage change (ticker bulk), with liquidity floor.
    """
    if not enabled() or not candidates_fast:
        return []
    max_n = max(1, int(max_n or getattr(config, "SCANNER_TOP_GAINERS_N", 15) or 15))
    min_pct = _f(
        min_pct if min_pct is not None else getattr(config, "SCANNER_TOP_GAINERS_MIN_PCT", 0.8),
        0.8,
    )
    vol_norm = _f(getattr(config, "SHADOW_UNIVERSE_VOL_NORM", 5e6) or 5e6, 5e6)
    min_vol = vol_norm * _f(getattr(config, "SCANNER_TOP_GAINERS_MIN_VOLUME_FRAC", 0.015) or 0.015)

    rows: list[tuple[str, float, float, dict[str, Any]]] = []
    for pair, meta in candidates_fast:
        pct = _f(meta.get("pct_change"))
        if pct < min_pct:
            continue
        vol = _f(meta.get("volume"))
        if vol < min_vol:
            continue
        rows.append((str(pair), pct, vol, meta))

    rows.sort(key=lambda x: x[1], reverse=True)
    board: list[dict[str, Any]] = []
    for i, (pair, pct, vol, meta) in enumerate(rows[:max_n], start=1):
        board.append(
            {
                "pair": pair,
                "pct_change_24h": round(pct, 3),
                "volume": vol,
                "spread": _f(meta.get("spread")),
                "market_score": round(min(1.0, pct / 12.0), 4),
                "gainer_rank": i,
                "source": "bybit_ticker_24h",
                "attention_tag": "top_gainer",
            }
        )
    return board


def gainer_pair_keys(board: list[dict[str, Any]]) -> set[str]:
    try:
        from core.analysis.pair_validation import normalize_pair
    except Exception:
        normalize_pair = lambda p: str(p or "").upper()  # noqa: E731
    out: set[str] = set()
    for row in board:
        if isinstance(row, dict) and row.get("pair"):
            out.add(normalize_pair(str(row["pair"])))
    return out


def ingest_gainers_to_trending(board: list[dict[str, Any]]) -> dict[str, Any]:
    if not board:
        return {"enabled": False, "updated": 0}
    pairs = [str(r.get("pair") or "") for r in board if r.get("pair")]
    try:
        from core.intelligence.trending_coin_engine import ingest_trending_list

        base = float(getattr(config, "TOP_GAINERS_TRENDING_BASE_SCORE", 0.78) or 0.78)
        return ingest_trending_list(
            pairs,
            source="bybit_top_gainers",
            base_score=base,
        )
    except Exception:
        log.debug("[TOP_GAINERS] trending ingest skipped", exc_info=True)
        return {"enabled": False, "updated": 0}


def merge_into_shortlists(
    board: list[dict[str, Any]],
    *,
    stage1_shortlist: list[str],
    deep_pairs: list[str],
    stage1_cap: int,
) -> tuple[list[str], list[str]]:
    """Prepend top gainers into stage1 + force deep analysis slots."""
    if not board:
        return stage1_shortlist, deep_pairs
    force_deep = int(getattr(config, "SCANNER_TOP_GAINERS_DEEP_FORCE", 6) or 6)
    gainers = [str(r.get("pair") or "") for r in board if r.get("pair")]

    new_deep = list(deep_pairs)
    for p in gainers[:force_deep]:
        if p and p not in new_deep:
            new_deep.insert(0, p)

    merged = list(dict.fromkeys(gainers + list(stage1_shortlist)))
    cap = max(stage1_cap, len(merged))
    return merged[:cap], new_deep


def prioritize_watchlist(
    ranked: list[dict[str, Any]],
    board: list[dict[str, Any]],
    *,
    watch_n: int,
) -> list[str]:
    """Put vetted top gainers that made ranked list first in watchlist."""
    reserve = int(getattr(config, "SCANNER_TOP_GAINERS_WATCHLIST_RESERVE", 5) or 5)
    keys = gainer_pair_keys(board[:reserve])
    gainer_rows = [r for r in ranked if str(r.get("pair") or "") in keys]
    other_rows = [r for r in ranked if str(r.get("pair") or "") not in keys]
    ordered = gainer_rows + other_rows
    wl = [str(r.get("pair") or "") for r in ordered if r.get("pair")]
    return list(dict.fromkeys(wl))[:watch_n]


def apply_live_score_boost(
    market_components: dict[str, Any],
    *,
    pair: str,
    gainer_keys: set[str],
) -> dict[str, Any]:
    if not enabled() or not gainer_keys:
        return market_components
    try:
        from core.analysis.pair_validation import normalize_pair

        pk = normalize_pair(pair)
    except Exception:
        pk = str(pair or "").upper()
    if pk not in gainer_keys:
        return market_components
    boost = _f(getattr(config, "TOP_GAINERS_LIVE_SCORE_BOOST", 1.12) or 1.12, 1.12)
    ms = _f(market_components.get("market_score"))
    if ms > 0:
        market_components["market_score"] = round(min(1.0, ms * boost), 5)
        market_components["top_gainer_boost"] = boost
        market_components["is_top_gainer"] = True
    return market_components


def prepend_shadow_feed(
    live_pairs: list[str],
    scan: dict[str, Any] | None,
    *,
    max_extra: int | None = None,
) -> list[str]:
    """Shadow orchestration: prioritize current top gainers in feed list."""
    if not enabled():
        return list(live_pairs or [])
    scan = scan if isinstance(scan, dict) else {}
    board = scan.get("top_gainers") if isinstance(scan.get("top_gainers"), list) else []
    extra = max_extra or int(getattr(config, "SCANNER_TOP_GAINERS_SHADOW_FEED_N", 8) or 8)
    gainers = [str(r.get("pair") or "") for r in board if isinstance(r, dict) and r.get("pair")][:extra]
    if not gainers:
        return list(live_pairs or [])
    live = list(live_pairs or [])
    keys = {_pair_key(p) for p in live}
    out = list(live)
    for p in gainers:
        pk = _pair_key(p)
        if pk and pk not in keys:
            out.append(p)
            keys.add(pk)
    return out


def _pair_key(pair: str) -> str:
    try:
        from core.ml.shadow_universe_diversity import _pair_key as pk_fn

        return pk_fn(pair)
    except Exception:
        return str(pair or "").upper().replace("-", "/")
