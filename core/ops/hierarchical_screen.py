"""
Hierarchical screening — cheap Stage-1 filters before deep pair analysis.

Stage 1 (zero REST): volume, spread, volatility, liquidity from bulk ticker cache.
Stage 2–4: existing _evaluate_pair pipeline (candles, indicators, scoring, signal).

Does not change trading logic — only skips pairs unlikely to pass gates.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

import config

log = logging.getLogger(__name__)


@dataclass
class HierarchicalScreenStats:
    input_pairs: int = 0
    passed: int = 0
    skipped: int = 0
    skip_reasons: dict[str, int] = field(default_factory=dict)
    bulk_cache_hit: bool = False
    stage1_ms: float = 0.0

    def record_skip(self, reason: str) -> None:
        self.skipped += 1
        self.skip_reasons[reason] = int(self.skip_reasons.get(reason, 0) or 0) + 1

    def emit(self) -> None:
        if not hierarchical_enabled():
            return
        top = sorted(self.skip_reasons.items(), key=lambda x: -x[1])[:5]
        log.info(
            "[PERF] HIER_STAGE1 in=%s pass=%s skip=%s ms=%.0f bulk_hit=%s top_skip=%s",
            self.input_pairs,
            self.passed,
            self.skipped,
            self.stage1_ms,
            self.bulk_cache_hit,
            top,
        )


def hierarchical_enabled() -> bool:
    return bool(getattr(config, "HIERARCHICAL_SCREEN_ENABLED", True))


def _dead_volume_quote() -> float:
    return float(getattr(config, "SCANNER_DEAD_VOLUME_QUOTE", 3000) or 3000)


def _min_volume_quote_for_pair(pair: str) -> float:
    try:
        from core.analysis.asset_classifier import TOKENIZED_EQUITY, classify_pair

        if classify_pair(pair).asset_class == TOKENIZED_EQUITY:
            return float(
                getattr(config, "TOKENIZED_EQUITY_MIN_VOLUME_QUOTE", 500_000) or 500_000
            )
    except Exception:
        pass
    return _dead_volume_quote()


def _max_spread_frac() -> float:
    return float(getattr(config, "DYNAMIC_MAX_SPREAD_PCT", 0.01) or 0.01)


def _min_volatility_pct() -> float:
    return float(getattr(config, "HIER_MIN_ABS_CHANGE_PCT", 0.15) or 0.15)


def _max_volatility_pct() -> float:
    return float(getattr(config, "HIER_MAX_ABS_CHANGE_PCT", 25.0) or 25.0)


def load_bulk_ticker_map() -> tuple[dict[str, dict[str, Any]], bool]:
    """
    Return (symbol → ticker dict, cache_was_fresh).
    No REST — reads market_cache only.
    """
    try:
        from core.data.market_cache import get_bulk_tickers, get_bulk_tickers_stale

        fresh = get_bulk_tickers()
        if fresh:
            return fresh, True
        stale = get_bulk_tickers_stale(max_age=300.0)
        return stale or {}, False
    except Exception:
        return {}, False


def _ticker_metrics(pair: str, tick: dict[str, Any]) -> dict[str, float]:
    last = float(tick.get("last") or tick.get("close") or 0)
    bid = float(tick.get("bid") or last or 0)
    ask = float(tick.get("ask") or last or 0)
    spread_frac = (ask - bid) / last if last > 0 and ask >= bid else 0.0
    quote_vol = float(
        tick.get("quoteVolume")
        or tick.get("quote_volume")
        or tick.get("volume")
        or 0
    )
    if quote_vol <= 0 and last > 0:
        base_vol = float(tick.get("baseVolume") or tick.get("base_volume") or 0)
        quote_vol = base_vol * last
    pct = float(tick.get("percentage") or tick.get("change") or 0)
    if abs(pct) <= 1.0 and tick.get("percentage") is None:
        pct *= 100.0
    return {
        "last": last,
        "spread_frac": spread_frac,
        "quote_volume": quote_vol,
        "pct_change": pct,
    }


def stage1_filter_pair(
    pair: str,
    bulk: dict[str, dict[str, Any]],
    *,
    stats: HierarchicalScreenStats | None = None,
) -> tuple[bool, str]:
    """
    Stage 1 hierarchical filter. Returns (pass, reason_if_skip).
    If bulk empty, pass through (do not block — deep eval may still work).
    """
    if not bulk:
        return True, ""

    norm = config.normalize_pair(pair)
    tick = bulk.get(norm) or bulk.get(pair)
    if not tick:
        if stats:
            stats.record_skip("no_bulk_ticker")
        return False, "no_bulk_ticker"

    m = _ticker_metrics(norm, tick)
    if m["last"] <= 0:
        if stats:
            stats.record_skip("invalid_price")
        return False, "invalid_price"

    if m["quote_volume"] < _min_volume_quote_for_pair(norm):
        if stats:
            stats.record_skip("low_volume")
        return False, "low_volume"

    if m["spread_frac"] > _max_spread_frac():
        if stats:
            stats.record_skip("wide_spread")
        return False, "wide_spread"

    abs_chg = abs(m["pct_change"])
    if abs_chg < _min_volatility_pct():
        if stats:
            stats.record_skip("flat_volatility")
        return False, "flat_volatility"
    if abs_chg > _max_volatility_pct():
        if stats:
            stats.record_skip("extreme_volatility")
        return False, "extreme_volatility"

    return True, ""


def apply_hierarchical_pre_screen(
    pairs: list[str],
) -> tuple[list[str], HierarchicalScreenStats]:
    """
    Filter pair list before deep analysis. Returns (pairs_to_deep_analyze, stats).
    """
    stats = HierarchicalScreenStats(input_pairs=len(pairs))
    if not hierarchical_enabled() or not pairs:
        stats.passed = len(pairs)
        return list(pairs), stats

    t0 = time.monotonic()
    bulk, stats.bulk_cache_hit = load_bulk_ticker_map()
    passed: list[str] = []
    for pair in pairs:
        ok, _reason = stage1_filter_pair(pair, bulk, stats=stats)
        if ok:
            passed.append(pair)
            stats.passed += 1
    stats.stage1_ms = (time.monotonic() - t0) * 1000.0
    stats.emit()
    return passed, stats
