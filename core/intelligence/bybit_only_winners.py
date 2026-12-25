"""
Curated Bybit-only winner pairs — separate screening track (hybrid mode).

When OHLCV_SOURCE=binance and EXCHANGE=bybit, the bulk scanner only covers
Binance∩Bybit (~242 pairs). These pairs exist only on Bybit but showed strong
bot win rate; they are deep-screened via protected/radar pin with Bybit OHLCV.

Other Bybit-only listings are intentionally excluded from screening.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_WINNERS_JSON = os.path.join(_REPO_ROOT, "data", "ops", "bybit_only_winner_pairs.json")

# Pinned Bybit-only pairs — always on radar even if JSON/screen refresh drops them.
PINNED_BYBIT_ONLY_PAIRS = (
    "HYPE/USDT",
    "VVV/USDT",
    "MNT/USDT",
)
_DEFAULT_WINNER_PAIRS = PINNED_BYBIT_ONLY_PAIRS + (
    "LIT/USDT",
    "AERO/USDT",
    "H/USDT",
    "CC/USDT",
    "EDGE/USDT",
    "SQD/USDT",
)


def _merge_pinned_pairs(pairs: list[str]) -> list[str]:
    """Keep pinned Bybit-only winners at the front of the screening/radar list."""
    out: list[str] = []
    seen: set[str] = set()
    for pair in list(PINNED_BYBIT_ONLY_PAIRS) + list(pairs):
        norm = _normalize(pair)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        out.append(norm)
    return out


def _normalize(pair: str) -> str:
    try:
        return config.normalize_pair(pair)
    except Exception:
        return str(pair or "").strip().upper()


def winner_screen_enabled() -> bool:
    ex = str(getattr(config, "EXCHANGE", "bybit") or "bybit").strip().lower()
    if ex != "bybit":
        return False
    return bool(getattr(config, "BYBIT_ONLY_WINNER_SCREEN_ENABLED", True))


def _pairs_from_env() -> list[str]:
    raw = str(
        getattr(config, "BYBIT_ONLY_WINNER_PAIRS_RAW", "")
        or os.getenv("BYBIT_ONLY_WINNER_PAIRS", "")
        or ""
    ).strip()
    if not raw:
        return []
    return [_normalize(p) for p in raw.split(",") if p.strip()]


def _pairs_from_json() -> list[str]:
    path = str(getattr(config, "BYBIT_ONLY_WINNER_PAIRS_JSON", "") or _WINNERS_JSON).strip()
    if not path or not os.path.isfile(path):
        return []
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        rows = data.get("pairs", data) if isinstance(data, dict) else data
        if not isinstance(rows, list):
            return []
        return [_normalize(p) for p in rows if p]
    except Exception as exc:
        log.warning("[BYBIT_ONLY_WINNERS] failed to load %s: %s", path, exc)
        return []


def list_bybit_only_winner_pairs() -> list[str]:
    """
    Curated Bybit-only winners for the separate screening track.

    Order: env override > JSON file > built-in defaults.
    """
    if not winner_screen_enabled():
        return []
    source = _pairs_from_env()
    if not source:
        source = _pairs_from_json()
    if not source:
        source = [_normalize(p) for p in _DEFAULT_WINNER_PAIRS]
    return _merge_pinned_pairs(source)


def is_bybit_only_winner_pair(pair: str) -> bool:
    norm = _normalize(pair)
    return bool(norm) and norm in set(list_bybit_only_winner_pairs())


def pair_uses_bybit_market_data(pair: str) -> bool:
    """True when OHLCV/ticker screening should use Bybit REST for this pair."""
    if not winner_screen_enabled():
        return False
    try:
        from core.exchange.tradable_universe import hybrid_market_data_enabled

        if not hybrid_market_data_enabled():
            return False
    except Exception:
        return False
    return is_bybit_only_winner_pair(pair)


def winners_snapshot() -> dict[str, Any]:
    pairs = list_bybit_only_winner_pairs()
    return {
        "enabled": winner_screen_enabled(),
        "pairs": pairs,
        "count": len(pairs),
        "json_path": _WINNERS_JSON,
    }
