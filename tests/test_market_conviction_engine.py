"""Tests for Market Conviction Engine."""

from __future__ import annotations

import pytest

from core.intelligence.market_conviction_engine import (
    classify_conviction_state,
    compute_input_scores,
    compute_market_conviction_score,
    evaluate_market_conviction,
    cap_entry_slots_by_conviction,
    conviction_consensus_floor_boost,
    conviction_position_size_mult,
    entries_blocked_by_conviction,
)


class _FakeEngine:
    def __init__(self) -> None:
        self._market_sentiment = {
            "breadth_ratio": 0.72,
            "candidate_count": 18,
            "avg_relative_volume": 0.65,
            "pct_rv_gt_1_5": 42.0,
            "momentum_quality_index": 0.58,
            "risk_index": 35.0,
        }
        self._sector_commander = {
            "sectors": {
                "AI": {"sector_health_score": 68, "components": {"participation": 0.7, "breadth": 55}},
                "DEFI": {"sector_health_score": 52, "components": {"participation": 0.5, "breadth": 48}},
            }
        }


def test_classify_bands():
    assert classify_conviction_state(10) == "HOSTILE"
    assert classify_conviction_state(30) == "DEFENSIVE"
    assert classify_conviction_state(50) == "NEUTRAL"
    assert classify_conviction_state(70) == "FAVORABLE"
    assert classify_conviction_state(90) == "HIGH_CONVICTION"


def test_favorable_macro_scores_high(monkeypatch):
    monkeypatch.setattr(
        "core.intelligence.market_conviction_engine._hard_stop_environment_score",
        lambda: 80.0,
    )
    monkeypatch.setattr(
        "core.intelligence.market_conviction_engine._risk_environment_score",
        lambda engine, risk, sentiment: 75.0,
    )
    engine = _FakeEngine()
    inputs = compute_input_scores(engine=engine, risk=None, btc_bias="bullish")
    score = compute_market_conviction_score(inputs)
    assert score >= 55.0
    assert classify_conviction_state(score) in ("NEUTRAL", "FAVORABLE", "HIGH_CONVICTION")


def test_hostile_blocks_entries(monkeypatch):
    monkeypatch.setattr("config.MARKET_CONVICTION_ENABLED", True)

    class _HostileEngine:
        pass

    engine = _HostileEngine()
    engine._market_conviction = {
        "enabled": True,
        "market_conviction_score": 12.0,
        "market_state": "HOSTILE",
        "entries_blocked": True,
        "entries_block_reason": "market_conviction_hostile:12",
        "consensus_floor_boost": 0.0,
        "position_size_mult": 0.25,
        "max_entries_per_cycle": 0,
    }
    blocked, reason = entries_blocked_by_conviction(engine)
    assert blocked is True
    assert "hostile" in reason.lower()
    assert cap_entry_slots_by_conviction(3, engine) == 0


def test_defensive_caps_and_boost(monkeypatch):
    monkeypatch.setattr("config.MARKET_CONVICTION_ENABLED", True)
    monkeypatch.setattr("config.MARKET_CONVICTION_DEFENSIVE_CONSENSUS_BOOST", 20.0)

    class _DefEngine:
        pass

    engine = _DefEngine()
    engine._market_conviction = {
        "enabled": True,
        "market_state": "DEFENSIVE",
        "entries_blocked": False,
        "max_entries_per_cycle": 1,
        "consensus_floor_boost": 20.0,
        "position_size_mult": 0.50,
    }
    assert cap_entry_slots_by_conviction(3, engine) == 1
    assert conviction_consensus_floor_boost(engine) == 20.0
    assert conviction_position_size_mult(engine) == 0.50


def test_evaluate_persists_on_engine(monkeypatch, tmp_path):
    monkeypatch.setattr("config.MARKET_CONVICTION_ENABLED", True)
    monkeypatch.setattr(
        "core.intelligence.market_conviction_engine._STATE_PATH",
        tmp_path / "market_conviction_state.json",
    )
    monkeypatch.setattr(
        "core.intelligence.market_conviction_engine._hard_stop_environment_score",
        lambda: 70.0,
    )
    monkeypatch.setattr(
        "core.intelligence.market_conviction_engine._risk_environment_score",
        lambda engine, risk, sentiment: 60.0,
    )
    engine = _FakeEngine()
    payload = evaluate_market_conviction(engine, btc_bias="neutral", cycle=1, persist=True)
    assert "market_conviction_score" in payload
    assert payload["market_state"] in (
        "HOSTILE",
        "DEFENSIVE",
        "NEUTRAL",
        "FAVORABLE",
        "HIGH_CONVICTION",
    )
    assert getattr(engine, "_market_conviction") == payload
