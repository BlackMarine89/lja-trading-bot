"""Tests for consensus engine and live ranking selector."""

from core.intelligence.consensus_engine import (
    ABSOLUTE_PREDICTIVE_VETO_REASONS,
    apply_consensus_to_trace,
    apply_consensus_veto_policy,
    build_specialist_scores,
    compute_consensus_score,
    consensus_proceeds,
    is_absolute_predictive_veto,
)
from core.intelligence.live_ranking_selector import (
    build_entry_candidate,
    filter_live_committable_candidates,
    rank_and_select,
    rank_entry_candidates,
)


def test_absolute_veto_reasons():
    assert is_absolute_predictive_veto("exec_quality_critical")
    assert is_absolute_predictive_veto("spread_near_hard_limit")
    assert not is_absolute_predictive_veto("trap_probability_high")
    assert not is_absolute_predictive_veto("bearish_trend_long_block")


def test_soft_veto_converted_to_penalty():
    pre = {
        "hard_veto": True,
        "hard_veto_reason": "trap_probability_high",
        "trap_penalty": 0.02,
        "allow_entry": False,
    }
    out = apply_consensus_veto_policy(pre)
    assert out["hard_veto"] is False
    assert out["consensus_veto_penalty"] > 0
    assert out["allow_entry"] is True


def test_absolute_veto_not_converted():
    pre = {
        "hard_veto": True,
        "hard_veto_reason": "exec_quality_critical",
    }
    out = apply_consensus_veto_policy(pre)
    assert out["hard_veto"] is True


def test_consensus_score_high_for_strong_trace():
    trace = {
        "structure_score": 0.78,
        "predictive_confidence": 0.72,
        "trap_probability": 0.18,
        "execution_quality": 0.81,
        "historical_confidence": 0.62,
        "memory_adjustment": 0.04,
        "market_permission": True,
        "market_risk_multiplier": 1.0,
        "regime": "TRENDING",
        "structure_penalty": 0.05,
        "veto": {"adaptive_penalty": 0.02},
        "_predictive_pre": {},
    }
    specs = build_specialist_scores(trace, btc_bias="bullish")
    score, breakdown = compute_consensus_score(specs, trace=trace)
    assert score >= 55.0
    assert "regime" in breakdown["specialists"]
    trace = apply_consensus_to_trace(trace, btc_bias="bullish")
    assert trace["consensus_score"] >= 55.0
    assert consensus_proceeds(trace)


def test_ranking_selects_highest_consensus():
    a = {
        "pair": "DOGE/USDT",
        "signal": object(),
        "decision_trace": {},
        "consensus_score": 82.0,
        "final_edge_score": 0.71,
        "final_live_score": 4.5,
        "trade_grade": "STRONG",
    }
    b = {
        "pair": "HBAR/USDT",
        "signal": object(),
        "decision_trace": {},
        "consensus_score": 77.0,
        "final_edge_score": 0.68,
        "final_live_score": 4.2,
        "trade_grade": "MODERATE",
    }
    ranked = rank_entry_candidates([b, a])
    assert ranked[0]["pair"] == "DOGE/USDT"
    selected = rank_and_select([b, a], max_n=1)
    assert len(selected) == 1
    assert selected[0]["pair"] == "DOGE/USDT"


def test_ranking_respects_min_score():
    low = {"pair": "WIF/USDT", "consensus_score": 48.0, "final_edge_score": 0.4}
    high = {"pair": "PEPE/USDT", "consensus_score": 74.0, "final_edge_score": 0.65}
    selected = rank_and_select([low, high], max_n=3)
    assert len(selected) == 1
    assert selected[0]["pair"] == "PEPE/USDT"


class _Sig:
    def __init__(self, strategy_name: str = "", regime: str = ""):
        self.strategy_name = strategy_name
        self.regime = regime


def test_live_rank_filter_skips_early_momentum_when_live_disabled(monkeypatch):
    import config

    monkeypatch.setattr(config, "EARLY_MOMENTUM_LIVE_ENABLED", False)
    em = {
        "pair": "DYDX/USDT",
        "signal": _Sig("EARLY_MOMENTUM", "TRENDING"),
        "decision_trace": {"regime": "TRENDING"},
        "consensus_score": 90.0,
        "final_edge_score": 0.8,
    }
    ok = {
        "pair": "ETH/USDT",
        "signal": _Sig("CONSENSUS_CONT", "TRENDING_VOLATILE"),
        "decision_trace": {"regime": "TRENDING_VOLATILE"},
        "consensus_score": 70.0,
        "final_edge_score": 0.6,
    }
    filtered = filter_live_committable_candidates([em, ok])
    assert len(filtered) == 1
    assert filtered[0]["pair"] == "ETH/USDT"
    selected = rank_and_select([em, ok], max_n=1, min_consensus_score=55.0)
    assert len(selected) == 1
    assert selected[0]["pair"] == "ETH/USDT"


def test_live_rank_filter_keeps_early_momentum_when_live_enabled_non_blocked_regime(monkeypatch):
    import config

    monkeypatch.setattr(config, "EARLY_MOMENTUM_LIVE_ENABLED", True)
    monkeypatch.setattr(config, "EARLY_MOMENTUM_LIVE_BLOCKED_REGIMES", "TRENDING")
    em = {
        "pair": "DYDX/USDT",
        "signal": _Sig("EARLY_MOMENTUM", "SIDEWAYS"),
        "decision_trace": {"regime": "SIDEWAYS"},
        "consensus_score": 90.0,
        "final_edge_score": 0.8,
    }
    filtered = filter_live_committable_candidates([em])
    assert len(filtered) == 1
