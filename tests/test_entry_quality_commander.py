"""Tests for Entry Quality Commander."""

from __future__ import annotations

import pytest

from core.intelligence.entry_quality_commander import (
    apply_entry_quality_ranking,
    classify_entry_quality,
    compute_entry_quality,
    quality_multiplier_for_class,
    ranking_sort_key,
)


class _FakeEngine:
    _market_sentiment = {"breadth_ratio": 0.65}


def _candidate(consensus: float = 75.0, pair: str = "SOL/USDT") -> dict:
    return {
        "pair": pair,
        "consensus_score": consensus,
        "btc_bias": "bullish",
        "decision_trace": {
            "structure_score": 0.72,
            "direction_bias": "bullish",
            "predictive_confidence": 0.68,
        },
        "post_pred": {
            "volume_quality": 0.7,
            "execution_quality_prediction": 0.85,
            "predictive_confidence": 0.68,
        },
        "pre_pred": {},
        "ob_met": type("Ob", (), {"valid": True, "spread_pct": 0.04, "imbalance_ratio": 1.1})(),
    }


def test_quality_classification():
    assert classify_entry_quality(30) == "POOR"
    assert classify_entry_quality(50) == "AVERAGE"
    assert classify_entry_quality(70) == "GOOD"
    assert classify_entry_quality(90) == "ELITE"


def test_quality_multipliers():
    assert quality_multiplier_for_class("POOR") == 0.50
    assert quality_multiplier_for_class("AVERAGE") == 0.80
    assert quality_multiplier_for_class("GOOD") == 1.10
    assert quality_multiplier_for_class("ELITE") == 1.30


def test_final_rank_score_is_consensus_times_multiplier():
    c = _candidate(consensus=80.0)
    q = compute_entry_quality(c, engine=_FakeEngine())
    expected = round(80.0 * q["quality_multiplier"], 3)
    assert q["final_rank_score"] == expected
    assert q["entry_quality_score"] >= 0
    assert q["entry_quality_class"] in ("POOR", "AVERAGE", "GOOD", "ELITE")
    assert len(q["entry_quality_components"]) == 8


def test_elite_ranks_above_poor_at_same_consensus():
    engine = _FakeEngine()
    elite_c = _candidate(consensus=70.0, pair="BTC/USDT")
    poor_c = _candidate(consensus=70.0, pair="MEME/USDT")

    elite_q = compute_entry_quality(elite_c, engine=engine)
    poor_q = compute_entry_quality(poor_c, engine=engine)

    # Force extremes for deterministic ranking test
    elite_q["quality_multiplier"] = 1.30
    elite_q["final_rank_score"] = 70.0 * 1.30
    poor_q["quality_multiplier"] = 0.50
    poor_q["final_rank_score"] = 70.0 * 0.50

    assert ranking_sort_key({**elite_c, **elite_q}) > ranking_sort_key({**poor_c, **poor_q})


def test_apply_does_not_drop_candidates(monkeypatch, tmp_path):
    monkeypatch.setattr("config.ENTRY_QUALITY_COMMANDER_ENABLED", True)
    monkeypatch.setattr(
        "core.intelligence.entry_quality_commander._STATE_PATH",
        tmp_path / "entry_quality_state.json",
    )
    cands = [_candidate(65), _candidate(72, pair="ETH/USDT")]
    out = apply_entry_quality_ranking(cands, engine=_FakeEngine(), persist=True)
    assert len(out) == 2
    assert all("final_rank_score" in c for c in out)
    assert all(c.get("decision_trace", {}).get("entry_quality") for c in out)
