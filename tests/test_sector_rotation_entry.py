"""Tests for Sector Rotation Phase 2 entry integration."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

import config
from core.sector_rotation_entry import (
    allocation_weight_for_rank,
    apply_sector_entry_context,
    apply_sector_ranking_boost,
    confidence_bias_for_rank,
    sector_crowd_blocks_entry,
)


def test_confidence_bias_tiers():
    assert confidence_bias_for_rank(1) == 0.10
    assert confidence_bias_for_rank(3) == 0.10
    assert confidence_bias_for_rank(5) == 0.0
    assert confidence_bias_for_rank(8) == -0.10


def test_allocation_weight_tiers():
    assert allocation_weight_for_rank(1) > allocation_weight_for_rank(2)
    assert allocation_weight_for_rank(3) >= allocation_weight_for_rank(6)
    assert allocation_weight_for_rank(9) < allocation_weight_for_rank(6)


def test_apply_sector_entry_context_enforcement(monkeypatch):
    monkeypatch.setattr(config, "SECTOR_ROTATION_ENABLED", True)
    monkeypatch.setattr(config, "SECTOR_ROTATION_ENFORCEMENT", True)
    eng = MagicMock()
    eng.mode = "live"
    eng.open_positions = []
    eng._sector_rotation = {
        "ranked_sectors": ["AI", "DEFI", "L1"],
        "strength_by_sector": {"AI": 0.87, "DEFI": 0.77, "L1": 0.51},
    }
    trace = {"execution_confidence": 0.71}
    signal = MagicMock()
    ctx = apply_sector_entry_context(
        pair="FET/USDT",
        engine=eng,
        decision_trace=trace,
        signal=signal,
        cycle=1,
    )
    assert ctx["sector"] == "AI"
    assert ctx["sector_rank"] == 1
    assert trace["execution_confidence"] == pytest.approx(0.81)
    assert signal.sector_allocation_weight > 1.0


def test_sector_crowd_blocks_at_cap(monkeypatch):
    monkeypatch.setattr(config, "SECTOR_ROTATION_ENFORCEMENT", True)
    monkeypatch.setattr(config, "MAX_POSITIONS_PER_SECTOR", 2)
    eng = MagicMock()
    p1 = MagicMock(pair="FET/USDT", qty=1.0, entry_price=1.0, current_price=1.0)
    p2 = MagicMock(pair="TAO/USDT", qty=1.0, entry_price=1.0, current_price=1.0)
    eng.open_positions = [p1, p2]

    with __import__("unittest.mock", fromlist=["patch"]).patch(
        "execution._unwrap_position", side_effect=lambda x: x
    ):
        blocked, reason = sector_crowd_blocks_entry(eng, "WLD/USDT")
    assert blocked is True
    assert "SECTOR_CROWD" in reason


def test_ranking_boost_no_reject(monkeypatch):
    monkeypatch.setattr(config, "SECTOR_ROTATION_ENABLED", True)
    monkeypatch.setattr(config, "SECTOR_ROTATION_ENFORCEMENT", True)
    eng = MagicMock()
    eng._sector_rotation = {
        "ranked_sectors": ["AI", "MEME"],
        "strength_by_sector": {"AI": 0.9, "MEME": 0.2},
    }
    c = {"pair": "FET/USDT", "consensus_score": 60.0, "adaptive_rank_score": 60.0}
    out = apply_sector_ranking_boost(c, eng)
    assert out["adaptive_rank_score"] > 60.0
