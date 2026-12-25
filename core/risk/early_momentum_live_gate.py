"""
EARLY_MOMENTUM live entry gate — shadow-only by default (forensic audit Jun 2026).

When disabled, signals still generate for shadow exploration; live commits are blocked.
"""

from __future__ import annotations

import logging

import config

log = logging.getLogger(__name__)

_STRATEGY = "EARLY_MOMENTUM"
_DEFAULT_BLOCKED = frozenset({"TRENDING"})
_UNBLOCK_ALL_SENTINELS = frozenset({"NONE", "OFF", "0", "-", "DISABLED", "ALL"})


def _blocked_regimes() -> frozenset[str]:
    raw = str(
        getattr(config, "EARLY_MOMENTUM_LIVE_BLOCKED_REGIMES", "TRENDING") or ""
    ).upper().strip()
    if raw in _UNBLOCK_ALL_SENTINELS:
        return frozenset()
    if not raw:
        return _DEFAULT_BLOCKED
    return frozenset(r.strip() for r in raw.split(",") if r.strip())


def early_momentum_live_enabled() -> bool:
    return bool(getattr(config, "EARLY_MOMENTUM_LIVE_ENABLED", False))


def is_early_momentum_live_blocked(strategy: str, regime: str) -> tuple[bool, str]:
    """
    True when EARLY_MOMENTUM must not commit live for this strategy/regime.

    Returns (blocked, reason_code).
    """
    if str(strategy or "").upper() != _STRATEGY:
        return False, ""

    r = str(regime or "UNKNOWN").upper()

    if not early_momentum_live_enabled():
        return True, "early_momentum_live_disabled"

    if r in _blocked_regimes():
        return True, f"early_momentum_blocked_regime:{r}"

    return False, ""
