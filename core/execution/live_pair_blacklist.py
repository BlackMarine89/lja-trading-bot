"""
Live pair blacklist — hard skip for new entries (exits/recovery unaffected).
"""

from __future__ import annotations

import logging
from functools import lru_cache

import config

log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _blacklisted_pairs() -> frozenset[str]:
    raw = str(getattr(config, "LIVE_PAIR_BLACKLIST", "") or "").strip()
    if not raw:
        return frozenset()
    out: set[str] = set()
    for part in raw.replace(";", ",").split(","):
        token = part.strip().upper()
        if not token:
            continue
        if "/" in token:
            out.add(config.normalize_pair(token))
        else:
            out.add(config.normalize_pair(f"{token}/USDT"))
    return frozenset(out)


def is_pair_entry_blacklisted(pair: str) -> tuple[bool, str]:
    """Return (blocked, normalized_pair) when pair is on the entry blacklist (all modes)."""
    if not pair:
        return False, ""
    if not bool(getattr(config, "LIVE_PAIR_BLACKLIST_ENABLED", True)):
        return False, ""
    try:
        norm = config.normalize_pair(str(pair))
    except Exception:
        norm = str(pair or "").strip().upper()
    blocked = norm in _blacklisted_pairs()
    if blocked:
        log.warning(
            "[PAIR_BLACKLIST] pair=%s action=SKIP_ENTRY reason=temporary_audit_blacklist",
            norm,
        )
    return blocked, norm


def is_live_pair_blacklisted(pair: str) -> tuple[bool, str]:
    """Alias for entry blacklist — applies to live and paper entry gates."""
    return is_pair_entry_blacklisted(pair)


def clear_blacklist_cache() -> None:
    _blacklisted_pairs.cache_clear()
