"""
Centralized pair validation — reject malformed symbols before any market fetch.
"""

from __future__ import annotations

import logging
from typing import Optional

import config
from core.analysis.asset_classifier import is_stablecoin_twin_pair, split_pair

log = logging.getLogger(__name__)

_QUOTE_ASSETS = frozenset({"IDR", "USDT", "USDC", "BUSD", "DAI", "FDUSD"})
_FIAT_BASE_BLOCK = frozenset({"IDR", "USD", "EUR"})


def sanitize_pair_symbol(pair: str) -> Optional[str]:
    """
    Normalize and reject invalid pairs (e.g. IDR/IDR, empty base).
    Returns canonical pair or None.
    """
    if not pair or not str(pair).strip():
        return None
    norm = config.normalize_pair(str(pair).strip())
    base, quote = split_pair(norm)
    if not base or not quote:
        return None
    if base in _FIAT_BASE_BLOCK and quote == "IDR":
        log.debug("sanitize_pair: blocked fiat quote pair %s", norm)
        return None
    if base == quote:
        log.warning("sanitize_pair: base==quote rejected %s", norm)
        return None
    if quote not in _QUOTE_ASSETS and quote != "IDR":
        return None
    return norm


def validate_pair_for_trading(pair: str) -> tuple[bool, str]:
    """
    Validate before scanner / fetch_ticker / execution / recovery.

    Returns:
        (ok, reason_code)
    """
    sym = sanitize_pair_symbol(pair)
    if not sym:
        return False, "invalid_pair_symbol"
    disabled = getattr(config, "DISABLED_PAIRS", set()) or set()
    if sym in disabled:
        return False, "disabled_pair"
    if is_stablecoin_twin_pair(sym):
        return False, "stablecoin_twin_pair"
    try:
        from core.exchange.tradable_universe import pair_tradable_on_execution

        if not pair_tradable_on_execution(sym):
            return False, "hybrid_intersection_only"
    except Exception:
        pass
    return True, "ok"


def is_valid_trading_pair(pair: str) -> bool:
    ok, _ = validate_pair_for_trading(pair)
    return ok
