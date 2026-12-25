"""Adaptive CONSENSUS pair ranking — boost good pairs, deprioritize weak."""

from __future__ import annotations

import config
from core.intelligence.consensus_adaptive_gate import (
    adaptive_consensus_limits,
    adaptive_pair_boost,
    apply_adaptive_ranking,
    celah_rank_boost,
    effective_explore_boost,
    pair_adaptive_tier,
)


def test_adaptive_limits_normal_when_wr_ok(monkeypatch):
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_GATE_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_STRESS_GOVERNANCE_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_TOP_N_PER_CYCLE", 4, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_MIN_SCORE", 55.0, raising=False)
    monkeypatch.setattr(
        "core.intelligence.consensus_adaptive_gate.rolling_consensus_wr",
        lambda **_: {"n": 20, "wins": 12, "losses": 8, "breakeven": 0, "wr": 0.60, "window": 25},
    )
    lim = adaptive_consensus_limits()
    assert lim["active"] is True
    assert lim["top_n"] >= 4
    assert lim["min_score"] == 55.0
    assert lim["min_score_boost"] == 0.0


def test_stress_governance_throttles_when_wr_collapses(monkeypatch):
    from core.intelligence.consensus_adaptive_gate import (
        compute_consensus_top_n,
        consensus_fallback_stress_allowed,
        consensus_stress_state,
        effective_consensus_min_score,
        effective_consensus_top_n,
    )

    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_GATE_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_STRESS_GOVERNANCE_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_STRESS_MIN_SAMPLE", 15, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_TOP_N_PER_CYCLE", 4, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_TOP_N_FLOOR", 2, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_TOP_N_ADAPTIVE_ENABLED", False, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_MIN_SCORE", 55.0, raising=False)
    monkeypatch.setattr(
        "core.intelligence.consensus_adaptive_gate.rolling_consensus_wr",
        lambda **_: {"n": 25, "wins": 3, "losses": 17, "breakeven": 5, "wr": 0.15, "window": 25},
    )
    stress = consensus_stress_state()
    assert stress["level"] == "severe"
    assert effective_consensus_min_score() == 67.0
    assert effective_consensus_top_n() == 2  # base 4 - reduce 2
    ok, reason = consensus_fallback_stress_allowed()
    assert ok is False
    assert "severe" in reason


def test_elevated_stress_respects_top_n_floor(monkeypatch):
    from core.intelligence.consensus_adaptive_gate import compute_consensus_top_n

    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_GATE_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_STRESS_GOVERNANCE_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_STRESS_MIN_SAMPLE", 15, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_TOP_N_PER_CYCLE", 3, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_TOP_N_FLOOR", 2, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_TOP_N_ADAPTIVE_ENABLED", False, raising=False)
    monkeypatch.setattr(
        "core.intelligence.consensus_adaptive_gate.rolling_consensus_wr",
        lambda **_: {"n": 20, "wins": 7, "losses": 13, "breakeven": 0, "wr": 0.35, "window": 25},
    )
    n, detail = compute_consensus_top_n()
    assert detail["stress_level"] == "elevated"
    assert n == 2  # 3 - 1 reduce, floored at 2 (was 1 without floor)


def test_adaptive_boost_when_healthy(monkeypatch):
    from core.intelligence.consensus_adaptive_gate import compute_consensus_top_n

    class _Risk:
        class state:
            consecutive_losses = 0.0

    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_GATE_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_STRESS_GOVERNANCE_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_TOP_N_PER_CYCLE", 4, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_TOP_N_MAX", 5, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_TOP_N_FLOOR", 2, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_TOP_N_ADAPTIVE_ENABLED", True, raising=False)
    monkeypatch.setattr(
        "core.intelligence.consensus_adaptive_gate.rolling_consensus_wr",
        lambda **_: {"n": 20, "wins": 12, "losses": 8, "breakeven": 0, "wr": 0.60, "window": 25},
    )
    monkeypatch.setattr(
        "core.intelligence.consensus_adaptive_gate._portfolio_deploy_fraction",
        lambda *_a, **_k: 0.20,
    )
    n, detail = compute_consensus_top_n(risk=_Risk(), engine=object())
    assert detail["stress_level"] == "normal"
    assert detail["boost"] >= 2
    assert n == 5  # base 4 + boost, capped at max 5


def test_pair_boost_good_vs_weak(monkeypatch):
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_GATE_ENABLED", True, raising=False)
    stats = {
        "NEARUSDT": {"n": 8, "wins": 6, "losses": 2, "wr": 0.75, "pnl": 12.0},
        "LINKUSDT": {"n": 6, "wins": 1, "losses": 5, "wr": 0.17, "pnl": -8.0},
    }
    assert adaptive_pair_boost("NEARUSDT", stats) > 0
    assert adaptive_pair_boost("LINKUSDT", stats) < 0
    assert pair_adaptive_tier("NEARUSDT", stats) == "good"
    assert pair_adaptive_tier("LINKUSDT", stats) == "weak"
    assert pair_adaptive_tier("NEWUSDT", stats) == "explore"


def test_explore_boost_shrinks_when_wr_low(monkeypatch):
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_GATE_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_EXPLORE_BOOST", 1.0, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_WR_EXPLORE_FLOOR", 0.40, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_WR_EXPLORE_STRESSED", 0.2, raising=False)
    monkeypatch.setattr(
        "core.intelligence.consensus_adaptive_gate.rolling_consensus_wr",
        lambda **_: {"wr": 0.30, "n": 20},
    )
    assert effective_explore_boost() == 0.2


def test_celah_boost_from_trace(monkeypatch):
    monkeypatch.setattr(config, "STRESS_CELAH_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_CELAH_RANK_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_CELAH_BOOST_STRONG", 4.0, raising=False)
    cand = {"decision_trace": {"celah": {"tier": "STRONG", "is_celah": True}}}
    assert celah_rank_boost("NEAR/USDT", cand) == 4.0


def test_apply_adaptive_ranking_prefers_good_pair(monkeypatch):
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_GATE_ENABLED", True, raising=False)
    monkeypatch.setattr(
        "core.intelligence.consensus_adaptive_gate.pair_trade_stats",
        lambda **_: {
            "NEARUSDT": {"n": 8, "wins": 6, "losses": 2, "wr": 0.75, "pnl": 12.0},
            "LINKUSDT": {"n": 6, "wins": 1, "losses": 5, "wr": 0.17, "pnl": -8.0},
        },
    )
    candidates = [
        {"pair": "LINKUSDT", "consensus_score": 62.0},
        {"pair": "NEARUSDT", "consensus_score": 58.0},
    ]
    ranked = apply_adaptive_ranking(candidates)
    near = next(c for c in ranked if c["pair"] == "NEARUSDT")
    link = next(c for c in ranked if c["pair"] == "LINKUSDT")
    assert near["adaptive_rank_score"] > link["adaptive_rank_score"]


def test_celah_boost_can_flip_ranking(monkeypatch):
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_GATE_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_EXPLORE_BOOST", 0.0, raising=False)
    monkeypatch.setattr(config, "STRESS_CELAH_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_ADAPTIVE_CELAH_BOOST_STRONG", 5.0, raising=False)
    monkeypatch.setattr(
        "core.intelligence.consensus_adaptive_gate.pair_trade_stats",
        lambda **_: {},
    )
    candidates = [
        {
            "pair": "LOW/USDT",
            "consensus_score": 62.0,
            "decision_trace": {"celah": {"tier": "NONE"}},
        },
        {
            "pair": "HIGH/USDT",
            "consensus_score": 58.0,
            "decision_trace": {"celah": {"tier": "STRONG", "is_celah": True}},
        },
    ]
    ranked = apply_adaptive_ranking(candidates)
    high = next(c for c in ranked if c["pair"] == "HIGH/USDT")
    low = next(c for c in ranked if c["pair"] == "LOW/USDT")
    assert high["adaptive_rank_score"] > low["adaptive_rank_score"]
