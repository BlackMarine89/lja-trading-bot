"""Bullish-flip reserve slots when live book is full."""

from __future__ import annotations

from types import SimpleNamespace

import config
from core.intelligence.live_ranking_selector import entry_slots_for_cycle, rank_and_select
from core.risk.adaptive_compression import should_block_standard_entry_for_compression
from core.risk.exposure_governance import (
    operational_entry_ceiling,
    using_bullish_reserve_band,
)
from core.risk.risk import RiskManager


class _Engine:
    def __init__(self, n: int, btc_bias: str = "neutral"):
        self.open_positions = [object()] * n
        self.current_btc_bias = btc_bias
        self.mode = "live"


def test_bullish_reserve_raises_ceiling_when_full(monkeypatch):
    monkeypatch.setattr(config, "TARGET_OPEN_POSITIONS", 8, raising=False)
    monkeypatch.setattr(config, "BULLISH_RESERVE_SLOTS", 2, raising=False)
    monkeypatch.setattr(config, "BULLISH_RESERVE_SLOTS_ENABLED", True, raising=False)
    rm = RiskManager()
    rm.state.open_positions = 8
    rm.state.consecutive_losses = 0
    ceiling_neutral, base, reserve_neutral = operational_entry_ceiling(risk=rm, btc_bias="neutral")
    ceiling_bull, base_bull, reserve_bull = operational_entry_ceiling(risk=rm, btc_bias="bullish")
    assert base == 8
    assert base_bull == 8
    assert reserve_neutral == 0
    assert reserve_bull == 2
    assert ceiling_neutral == 8
    assert ceiling_bull == 10


def test_compression_allows_bullish_reserve_band(monkeypatch):
    monkeypatch.setattr(config, "TARGET_OPEN_POSITIONS", 8, raising=False)
    monkeypatch.setattr(config, "BULLISH_RESERVE_SLOTS", 2, raising=False)
    rm = RiskManager()
    blocked, _ = should_block_standard_entry_for_compression(rm, 8, btc_bias="bearish")
    assert blocked is True
    blocked_bull, _ = should_block_standard_entry_for_compression(rm, 8, btc_bias="bullish")
    assert blocked_bull is False
    assert using_bullish_reserve_band(eff=8, risk=rm, btc_bias="bullish") is True


def test_entry_slots_zero_when_full_and_not_bullish(monkeypatch):
    monkeypatch.setattr(config, "TARGET_OPEN_POSITIONS", 8, raising=False)
    monkeypatch.setattr(config, "BULLISH_RESERVE_SLOTS", 2, raising=False)
    rm = RiskManager()
    rm.state.open_positions = 8
    eng = _Engine(8, "bearish")
    assert entry_slots_for_cycle(rm, eng, btc_bias="bearish") == 0


def test_entry_slots_open_when_full_and_bullish(monkeypatch):
    monkeypatch.setattr(config, "TARGET_OPEN_POSITIONS", 8, raising=False)
    monkeypatch.setattr(config, "BULLISH_RESERVE_SLOTS", 2, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_TOP_N_PER_CYCLE", 3, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_GATE_ENABLED", False, raising=False)
    rm = RiskManager()
    rm.state.open_positions = 8
    rm.state.consecutive_losses = 0
    eng = _Engine(8, "bullish")
    slots = entry_slots_for_cycle(rm, eng, btc_bias="bullish")
    assert slots == 2


def test_rank_and_select_custom_min_score():
    low = {"pair": "A/USDT", "consensus_score": 56.0}
    high = {"pair": "B/USDT", "consensus_score": 59.0}
    picked = rank_and_select([low, high], max_n=2, min_consensus_score=58.0)
    assert len(picked) == 1
    assert picked[0]["pair"] == "B/USDT"
