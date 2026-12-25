"""
Bybit-only winner pairs — always-on separate screening track (hybrid mode).

Replaces the generic radar list (which mixed overlap pairs like PEPE/SUI that
are already covered by the Binance bulk screener). Only curated Bybit-only
winners from the attribution audit are pinned for deep analysis.
"""

from __future__ import annotations

import logging
import os
from typing import Any

import config

log = logging.getLogger(__name__)


def radar_enabled() -> bool:
    ex = str(getattr(config, "EXCHANGE", "bybit") or "bybit").strip().lower()
    if ex != "bybit":
        return False
    return bool(getattr(config, "BYBIT_RADAR_ENABLED", True))


def _normalize(pair: str) -> str:
    try:
        return config.normalize_pair(pair)
    except Exception:
        return str(pair or "").strip().upper()


def list_radar_pairs() -> list[str]:
    """
    Pairs pinned for separate deep screening (protected set).

    Default: curated Bybit-only winners only — not the full Bybit universe.
    Optional legacy override via BYBIT_RADAR_PAIRS (discouraged for hybrid).
    """
    if not radar_enabled():
        return []
    legacy_raw = str(
        getattr(config, "BYBIT_RADAR_PAIRS_RAW", "")
        or os.getenv("BYBIT_RADAR_PAIRS", "")
        or ""
    ).strip()
    if legacy_raw and bool(getattr(config, "BYBIT_RADAR_LEGACY_LIST", False)):
        source = [_normalize(p) for p in legacy_raw.split(",") if p.strip()]
    else:
        try:
            from core.intelligence.bybit_only_winners import list_bybit_only_winner_pairs

            source = list_bybit_only_winner_pairs()
        except Exception as exc:
            log.warning("[BYBIT_RADAR] winner list unavailable: %s", exc)
            source = []
    out: list[str] = []
    seen: set[str] = set()
    for pair in source:
        if not pair or pair in seen:
            continue
        seen.add(pair)
        out.append(pair)
    return out


def merge_radar_into_protected(protected: list[str] | None) -> list[str]:
    """Append winner pairs to scanner protected set (open book + fallback preserved)."""
    base = list(protected or [])
    radar = list_radar_pairs()
    if not radar:
        return base
    seen = {_normalize(p) for p in base if p}
    for pair in radar:
        if pair not in seen:
            base.append(pair)
            seen.add(pair)
    return base


def pin_radar_on_watchlist(watchlist: list[str], watch_n: int) -> list[str]:
    """
    Pin winner pairs at the front of the watchlist.

    Radar slots are never trimmed — if watch_n is smaller than radar count, the
    effective cap expands so all winner names stay screened.
    """
    radar = list_radar_pairs()
    if not radar:
        return list(watchlist or [])
    radar_set = set(radar)
    tail: list[str] = []
    seen: set[str] = set()
    for pair in watchlist or []:
        norm = _normalize(pair)
        if not norm or norm in seen or norm in radar_set:
            continue
        seen.add(norm)
        tail.append(norm)
    merged: list[str] = []
    seen.clear()
    for pair in radar + tail:
        if not pair or pair in seen:
            continue
        seen.add(pair)
        merged.append(pair)
    cap = max(int(watch_n or 0), len(radar), 1)
    if len(merged) > cap:
        tail_budget = max(0, cap - len(radar))
        merged = radar + tail[:tail_budget]
    return merged


def merge_radar_for_monitor_eval(held_pairs: list[str] | None) -> list[str]:
    """
    Portfolio-monitor mode normally evaluates only open positions.

    When ADAPTIVE_FOCUS_RADAR_ALWAYS_EVAL is on, merge pinned Bybit-only winners
    (MNT/USDT, HYPE/USDT, …) so they still get entry signals when slots open.
    """
    base = list(held_pairs or [])
    if not bool(getattr(config, "ADAPTIVE_FOCUS_RADAR_ALWAYS_EVAL", True)):
        return base
    radar = list_radar_pairs()
    if not radar:
        return base
    radar_set = set(radar)
    out: list[str] = []
    seen: set[str] = set()
    for pair in base + radar:
        norm = _normalize(pair)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        out.append(norm)
    return out


def extend_subscription_pairs(pairs: list[str]) -> list[str]:
    """Merge winners into WS / pre-monitor subscription lists."""
    radar = list_radar_pairs()
    if not radar:
        return list(pairs or [])
    out = list(pairs or [])
    seen = {_normalize(p) for p in out if p}
    for pair in radar:
        if pair not in seen:
            out.append(pair)
            seen.add(pair)
    return out


def radar_snapshot() -> dict[str, Any]:
    pairs = list_radar_pairs()
    snap: dict[str, Any] = {
        "enabled": radar_enabled(),
        "pairs": pairs,
        "count": len(pairs),
        "mode": "bybit_only_winners",
    }
    try:
        from core.intelligence.bybit_only_winners import winners_snapshot

        snap["winners"] = winners_snapshot()
    except Exception:
        pass
    return snap
