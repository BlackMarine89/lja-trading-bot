"""Hybrid pair collision detection."""

import config
from core.exchange.hybrid_pair_collision import (
    clear_collision_cache,
    entry_blocked_by_collision,
    pair_cross_exchange_collision,
)


def test_known_lit_collision(monkeypatch):
    monkeypatch.setattr(config, "HYBRID_PAIR_COLLISION_ENABLED", True)
    monkeypatch.setattr(config, "HYBRID_PAIR_COLLISION_KNOWN", "LIT/USDT")
    clear_collision_cache()

    hit, reason = pair_cross_exchange_collision("LIT/USDT")
    assert hit is True
    assert "known_collision" in reason

    blocked, br = entry_blocked_by_collision("LIT/USDT")
    assert blocked is True
    assert br


def test_no_collision_when_disabled(monkeypatch):
    monkeypatch.setattr(config, "HYBRID_PAIR_COLLISION_ENABLED", False)
    clear_collision_cache()
    hit, _ = pair_cross_exchange_collision("LIT/USDT")
    assert hit is False
