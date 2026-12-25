"""Adaptive per-pair entry profile tests."""

from __future__ import annotations

import config
from core.intelligence.adaptive_pair_entry_profile import (
    effective_consensus_min_for_pair,
    get_pair_entry_profile,
    sector_thresholds_for_pair,
)


def _stats():
    return {
        "NEAR/USDT": {"n": 8, "wr": 0.62, "wins": 5, "losses": 3, "pnl": 4.2},
        "LINK/USDT": {"n": 6, "wr": 0.28, "wins": 2, "losses": 5, "pnl": -6.1},
        "ADA/USDT": {"n": 5, "wr": 0.45, "wins": 2, "losses": 2, "pnl": -0.5},
        "NEW/USDT": {"n": 1, "wr": 0.5, "wins": 0, "losses": 0, "pnl": 0},
    }


def test_winner_easier_than_loser(monkeypatch):
    monkeypatch.setattr(config, "ADAPTIVE_PAIR_ENTRY_ENABLED", True)
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_GATE_ENABLED", True)
    monkeypatch.setattr(config, "CONSENSUS_MIN_SCORE", 55.0)
    monkeypatch.setattr(config, "CONSENSUS_RESTRICTED_MIN_SCORE_BOOST", 25.0)
    monkeypatch.setattr(config, "CONSENSUS_REGIME_GATE_ENABLED", True)
    monkeypatch.setattr(config, "CONSENSUS_PREFERRED_REGIMES", "")
    monkeypatch.setattr(
        config, "CONSENSUS_RESTRICT_FALLBACK_REGIMES", "TRENDING,TRENDING_VOLATILE,SIDEWAYS"
    )
    stats = _stats()
    w_min, w_prof = effective_consensus_min_for_pair("NEAR/USDT", "TRENDING_VOLATILE", stats=stats)
    l_min, l_prof = effective_consensus_min_for_pair("LINK/USDT", "TRENDING_VOLATILE", stats=stats)
    assert w_min < l_min
    assert w_prof["tier"] == "good"
    assert l_prof["tier"] == "weak"


def test_neutral_interpolated_between(monkeypatch):
    monkeypatch.setattr(config, "ADAPTIVE_PAIR_ENTRY_ENABLED", True)
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_GATE_ENABLED", True)
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_PAIR_GOOD_WR", 0.55)
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_PAIR_BAD_WR", 0.35)
    stats = _stats()
    prof = get_pair_entry_profile("ADA/USDT", stats)
    w_prof = get_pair_entry_profile("NEAR/USDT", stats)
    l_prof = get_pair_entry_profile("LINK/USDT", stats)
    assert prof["tier"] == "neutral"
    assert l_prof["consensus_min_delta"] > prof["consensus_min_delta"] > w_prof["consensus_min_delta"]


def test_sector_thresholds_adaptive(monkeypatch):
    monkeypatch.setattr(config, "ADAPTIVE_PAIR_ENTRY_ENABLED", True)
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_GATE_ENABLED", True)
    monkeypatch.setattr(config, "SECTOR_COMMANDER_EARLY_FILTER_SCORE", 35)
    stats = _stats()
    w = sector_thresholds_for_pair("NEAR/USDT", stats)
    l = sector_thresholds_for_pair("LINK/USDT", stats)
    assert w["early_filter_floor"] < l["early_filter_floor"]
    assert w["exceptional_quality"] < l["exceptional_quality"]


def test_winner_gets_execution_gate_relief(monkeypatch):
    monkeypatch.setattr(config, "ADAPTIVE_PAIR_ENTRY_ENABLED", True)
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_GATE_ENABLED", True)
    monkeypatch.setattr(config, "WIB_SESSION_CLOCK_ENABLED", False)
    stats = _stats()
    from core.intelligence.adaptive_pair_entry_profile import (
        combined_execution_gate_thresholds,
        pair_execution_gate_adjustments,
    )

    w_adj = pair_execution_gate_adjustments("NEAR/USDT", stats)
    l_adj = pair_execution_gate_adjustments("LINK/USDT", stats)
    assert w_adj["min_exec_conf_delta"] < 0
    assert l_adj["min_exec_conf_delta"] > 0
    base_conf = 0.48
    w_conf, w_eq, _w_micro, _ = combined_execution_gate_thresholds(
        "NEAR/USDT",
        base_min_conf=base_conf,
        base_min_exec_q=0.48,
        base_micro_exec=0.35,
        stats=stats,
    )
    l_conf, _l_eq, _l_micro, _ = combined_execution_gate_thresholds(
        "LINK/USDT",
        base_min_conf=base_conf,
        base_min_exec_q=0.48,
        base_micro_exec=0.35,
        stats=stats,
    )
    assert w_conf < base_conf
    assert l_conf > base_conf
