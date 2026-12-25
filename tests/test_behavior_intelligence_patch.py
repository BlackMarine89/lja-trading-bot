"""Behavior intelligence patch — additive telemetry without weakening gates."""

from __future__ import annotations

import os

from core.analysis.adaptive_liquidity import compute_adaptive_min_bid_liquidity_quote
from core.analysis.orderbook_analyzer import OrderbookMetrics
from core.behavior.behavioral_regime import classify_behavioral_regime
from core.behavior.market_behavior_memory import derived_metrics, record_cycle_tick
from core.behavior.pair_personality import classify_pair_personality
from core.ml import missed_opportunity_tracker as mot
from core.ml import online_learning_feedback as olf
from core.risk.adaptive_compression import (
    drawdown_compression_caps,
    log_compression_engine_status,
    reset_compression_fallback_flag_for_tests,
)


def test_compression_caps_none_risk():
    reset_compression_fallback_flag_for_tests()
    caps = drawdown_compression_caps(None)
    assert isinstance(caps, dict)
    assert "dd_frac" in caps
    assert float(caps["dd_frac"]) == 0.0
    log_compression_engine_status(None)


def test_market_behavior_memory_derived(tmp_path, monkeypatch):
    import core.behavior.market_behavior_memory as mm

    monkeypatch.setattr(mm, "memory_path", lambda: os.path.join(tmp_path, "b.json"))
    monkeypatch.setattr(mm, "maybe_persist_behavior_memory", lambda *a, **k: None)
    mm._MEMORY.clear()
    for _ in range(6):
        record_cycle_tick(
            "DOGE/IDR",
            imbalance=0.9,
            spread_pct=0.45,
            trap_probability=0.5,
            exec_quality=0.4,
            sell_wall=False,
            buy_support=True,
            regime="TRENDING",
            atr_pct=0.03,
            volatility_state="HIGH",
        )
    d = derived_metrics("DOGE/IDR")
    assert d.get("trap_acceleration") in ("UP", "DOWN", "FLAT", "UNKNOWN")
    assert "persistent_ask_pressure" in d


def test_pair_personality_returns_tuple():
    p, c = classify_pair_personality("BTC/IDR")
    assert isinstance(p, str) and 0 <= float(c) <= 1


def test_behavioral_regime_string():
    r = classify_behavioral_regime("ANY/IDR", predictive_pre={"trap_probability": 0.6})
    assert isinstance(r, str) and r


def test_missed_opportunity_tracker_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(mot, "_PATH", os.path.join(tmp_path, "m.jsonl"))
    mot._PENDING.clear()
    mot.record_skip(
        {
            "pair": "X/IDR",
            "reason": "test",
            "price_at_skip": 100.0,
        }
    )
    mot.observe_price("X/IDR", 101.5, 1.0)
    mot.finalize_due(10_000.0)


def test_adaptive_liquidity_bounds():
    m = OrderbookMetrics(
        pair="ADA/IDR",
        valid=True,
        spread_pct=0.18,
        best_bid=15000.0,
        best_ask=15020.0,
        best_bid_volume=10.0,
        best_ask_volume=12.0,
        imbalance_ratio=1.04,
    )
    req, fac = compute_adaptive_min_bid_liquidity_quote(
        "ADA/IDR",
        m,
        predictive_pre={"trap_probability": 0.28},
        equity_quote=2_000_000.0,
        personality_tag="SAFE_MAJOR",
    )
    assert 120_000 <= req <= 900_000
    assert "spread_factor" in fac


def test_online_learning_bounds():
    assert abs(olf.trap_soft_threshold_adjustment()) <= 0.02
    assert 0.9 < olf.continuation_penalty_multiplier() < 1.1


def test_online_learning_apply_caps(monkeypatch, tmp_path):
    monkeypatch.setattr(olf, "STATE_PATH", os.path.join(tmp_path, "ol.json"))
    import config as cfg

    monkeypatch.setattr(cfg, "ONLINE_LEARNING_APPLY_ADJUSTMENTS", True)
    olf.maybe_update_from_shadow_metrics(evaluated_decisions=80, ml_better_count=65)
    st = olf._read_state()
    assert "trap_soft_adj" in st
