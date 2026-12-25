"""
Aggressive discovery / safe selection split.

Discovery: scan wider universe, deeper rotation, larger watchlist.
Selection: entry pipeline, consensus, edge, and live score gates unchanged.
"""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)


def discovery_aggressive_enabled() -> bool:
    return bool(getattr(config, "AGGRESSIVE_DISCOVERY_ENABLED", True))


def safe_selection_strict_entry() -> bool:
    return bool(getattr(config, "SAFE_SELECTION_STRICT_ENTRY", True))


def scanner_int(key: str, default: int) -> int:
    """Return discovery-boosted scanner int when aggressive discovery is on."""
    if not discovery_aggressive_enabled():
        return int(getattr(config, key, default) or default)
    override_key = f"DISCOVERY_{key}"
    boosted = getattr(config, override_key, None)
    if boosted is not None:
        return int(boosted or default)
    return int(getattr(config, key, default) or default)


def scanner_float(key: str, default: float) -> float:
    if not discovery_aggressive_enabled():
        return float(getattr(config, key, default) or default)
    override_key = f"DISCOVERY_{key}"
    boosted = getattr(config, override_key, None)
    if boosted is not None:
        return float(boosted or default)
    return float(getattr(config, key, default) or default)


def effective_watchlist_size(*, target_open_positions: int) -> int:
    """
    Watchlist breadth for pair screening — decoupled from tiny ``target + 2`` cap.

    Entry safety is unchanged; only how many names get evaluated per cycle.
    """
    cfg_max = scanner_int("SCANNER_WATCHLIST_MAX", 50)
    tgt = max(1, int(target_open_positions or 0))
    if not discovery_aggressive_enabled():
        return max(3, min(cfg_max, tgt + 2))

    headroom = int(getattr(config, "DISCOVERY_WATCHLIST_HEADROOM", 45) or 45)
    floor_n = int(getattr(config, "DISCOVERY_WATCHLIST_MIN", 35) or 35)
    try:
        from core.ops.wib_trading_session import discovery_size_mult

        headroom = int(round(headroom * discovery_size_mult()))
    except Exception:
        pass
    return max(floor_n, min(cfg_max, tgt + headroom))


def safe_discovery_min_volume() -> float:
    return float(getattr(config, "SAFE_DISCOVERY_MIN_VOLUME_QUOTE", 50_000) or 50_000)


def safe_discovery_max_spread_frac() -> float:
    return float(getattr(config, "SAFE_DISCOVERY_MAX_SPREAD_PCT", 0.004) or 0.004)


def pair_passes_safe_discovery(
    pair: str,
    *,
    volume_quote: float,
    spread_frac: float,
) -> tuple[bool, str]:
    """
    Minimum bar for stage-1 discovery (not entry).

    Blocks dead names and wide spreads; does not replace predictive/edge gates.
    """
    if not discovery_aggressive_enabled():
        return True, ""
    try:
        from core.analysis.asset_classifier import TOKENIZED_EQUITY, classify_pair

        if classify_pair(pair).asset_class == TOKENIZED_EQUITY:
            min_vol = float(
                getattr(config, "TOKENIZED_EQUITY_MIN_VOLUME_QUOTE", 500_000) or 500_000
            )
            if float(volume_quote or 0) < min_vol:
                return False, "tokenized_equity_low_volume"
    except Exception:
        pass
    min_vol = safe_discovery_min_volume()
    if float(volume_quote or 0) < min_vol:
        return False, "safe_discovery_low_volume"
    max_sp = safe_discovery_max_spread_frac()
    if float(spread_frac or 0) > max_sp:
        return False, "safe_discovery_wide_spread"
    try:
        from core.analysis.asset_classifier import is_stablecoin_twin_pair

        if is_stablecoin_twin_pair(pair):
            return False, "safe_discovery_stablecoin_twin"
    except Exception:
        pass
    return True, ""


def estimate_scan_api_calls_per_refresh() -> dict[str, int]:
    """Rough Bybit REST calls for one full market scan (budget is 3000/min default)."""
    stage2 = scanner_int("SCANNER_STAGE2_MAX_DEEP", 20)
    return {
        "bulk_ticker": 1,
        "deep_ohlcv_orderbook": stage2 * 3,
        "total_estimate": 1 + stage2 * 3,
    }


def pair_refresh_cycles() -> int:
    """How often the main loop rebuilds the dynamic watchlist."""
    if discovery_aggressive_enabled():
        boosted = int(getattr(config, "DISCOVERY_PAIR_REFRESH_CYCLES", 20) or 20)
        return max(5, boosted)
    return int(getattr(config, "PAIR_REFRESH_CYCLES", 25) or 25)


def expand_watchlist_for_screening(
    watchlist: list[str],
    *,
    ranked_rows: list[dict[str, Any]],
    deep_rows: list[dict[str, Any]],
    stage1_shortlist: list[str],
    protected: set[str] | list[str] | None = None,
    watch_n: int,
) -> tuple[list[str], dict[str, Any]]:
    """
    Pad watchlist toward ``watch_n`` using stage-1 liquid names and deep-analyzed rows.

    Entry gates stay strict; this only broadens per-cycle pair evaluation in live.
    """
    meta: dict[str, Any] = {
        "padded": False,
        "before": len(watchlist or []),
        "after": len(watchlist or []),
        "target": int(watch_n),
        "from_deep": 0,
        "from_stage1": 0,
    }
    if not discovery_aggressive_enabled():
        return list(watchlist or []), meta
    if not bool(getattr(config, "DISCOVERY_WATCHLIST_PAD_STAGE1", True)):
        return list(watchlist or []), meta

    target = max(1, int(watch_n or 0))
    prot = {str(p or "").strip() for p in (protected or []) if p}
    out: list[str] = []
    seen: set[str] = set()

    def _add(pair: str) -> None:
        if not pair or pair in seen or len(out) >= target:
            return
        seen.add(pair)
        out.append(pair)

    for p in watchlist or []:
        _add(str(p))
    for p in sorted(prot):
        _add(p)

    scored_rows = sorted(
        [r for r in (ranked_rows or []) + (deep_rows or []) if isinstance(r, dict)],
        key=lambda r: float(r.get("market_score") or 0.0),
        reverse=True,
    )
    before_deep = len(out)
    for row in scored_rows:
        _add(str(row.get("pair") or ""))
    meta["from_deep"] = len(out) - before_deep

    before_stage1 = len(out)
    for pair in stage1_shortlist or []:
        _add(str(pair))
    meta["from_stage1"] = len(out) - before_stage1

    meta["padded"] = len(out) > meta["before"]
    meta["after"] = len(out)
    if meta["padded"]:
        log.info(
            "[DISCOVERY_PAD] watchlist %s→%s target=%s deep=+%s stage1=+%s",
            meta["before"],
            meta["after"],
            target,
            meta["from_deep"],
            meta["from_stage1"],
        )
    return out[:target], meta


def log_discovery_profile(*, target_open_positions: int = 0) -> dict[str, Any]:
    """Emit one boot/cycle summary for observability."""
    profile = {
        "aggressive_discovery": discovery_aggressive_enabled(),
        "safe_selection_strict": safe_selection_strict_entry(),
        "watchlist_n": effective_watchlist_size(target_open_positions=target_open_positions),
        "stage1_top_n": scanner_int("SCANNER_STAGE1_TOP_N", 80),
        "stage2_max_deep": scanner_int("SCANNER_STAGE2_MAX_DEEP", 20),
        "batch_size": scanner_int("SCANNER_BATCH_SIZE", 200),
        "momentum_carveout": scanner_int("SCANNER_MOMENTUM_CARVEOUT_N", 15),
        "safe_min_volume": safe_discovery_min_volume(),
        "safe_max_spread_pct": safe_discovery_max_spread_frac() * 100.0,
        "api_budget_per_min": int(getattr(config, "API_BUDGET_PER_MINUTE", 3000) or 3000),
        "scan_api_estimate": estimate_scan_api_calls_per_refresh(),
    }
    if discovery_aggressive_enabled():
        log.info(
            "[DISCOVERY_PROFILE] aggressive=1 watchlist=%s stage1=%s stage2=%s "
            "batch=%s momentum=%s safe_vol>=%.0f safe_spread<=%.2f%% "
            "scan_api~%s budget=%s/min",
            profile["watchlist_n"],
            profile["stage1_top_n"],
            profile["stage2_max_deep"],
            profile["batch_size"],
            profile["momentum_carveout"],
            profile["safe_min_volume"],
            profile["safe_max_spread_pct"],
            profile["scan_api_estimate"]["total_estimate"],
            profile["api_budget_per_min"],
        )
    return profile
