"""Live pair blacklist — hard entry skip."""

from __future__ import annotations

import config
from core.execution.live_pair_blacklist import (
    clear_blacklist_cache,
    is_live_pair_blacklisted,
)


def test_blacklisted_base_symbol(monkeypatch):
    monkeypatch.setattr(config, "LIVE_PAIR_BLACKLIST_ENABLED", True)
    monkeypatch.setattr(config, "LIVE_PAIR_BLACKLIST", "AVL,ASTER,ROAM,NEAR,PARTI")
    clear_blacklist_cache()
    blocked, norm = is_live_pair_blacklisted("ASTER/USDT")
    assert blocked is True
    assert norm == "ASTER/USDT"


def test_non_blacklisted_pair(monkeypatch):
    monkeypatch.setattr(config, "LIVE_PAIR_BLACKLIST_ENABLED", True)
    monkeypatch.setattr(config, "LIVE_PAIR_BLACKLIST", "AVL,ASTER,ROAM,NEAR,PARTI")
    clear_blacklist_cache()
    blocked, _ = is_live_pair_blacklisted("BTC/USDT")
    assert blocked is False


def test_disabled_blacklist(monkeypatch):
    monkeypatch.setattr(config, "LIVE_PAIR_BLACKLIST_ENABLED", False)
    monkeypatch.setattr(config, "LIVE_PAIR_BLACKLIST", "ASTER")
    clear_blacklist_cache()
    blocked, _ = is_live_pair_blacklisted("ASTER/USDT")
    assert blocked is False
