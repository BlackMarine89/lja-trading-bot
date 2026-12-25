"""Hold-quality intel: decay, chop, stale, capital efficiency, rotation (pure)."""

from __future__ import annotations

import time
from dataclasses import dataclass

from core.risk import hold_quality_intel as hqi
from core.risk.position_quality_score import compute_position_quality, pqs_state_from_score


def test_hold_decay_increases_with_age() -> None:
    a, _ = hqi.smooth_hold_decay_penalty(60.0)
    b, _ = hqi.smooth_hold_decay_penalty(400.0)
    c, _ = hqi.smooth_hold_decay_penalty(900.0)
    assert a <= b <= c
    assert c <= 0.25


def test_chop_detection_confidence_range() -> None:
    coin = {"last": 100.0, "high": 100.4, "low": 99.85, "bid": 99.9, "ask": 100.1}
    btc = {"last": 1_000_000.0, "high": 1_002_000.0, "low": 998_000.0, "bid": 1_000_000.0, "ask": 1_000_100.0}
    mode, conf, _reason = hqi.chop_market_assess(coin, btc, "bullish")
    assert mode in ("CHOP", "TREND")
    assert 0.0 <= conf <= 1.0


def test_stale_score_bounded() -> None:
    tick = {"last": 100.0, "high": 100.15, "low": 99.95, "bid": 99.98, "ask": 100.02}
    s, action = hqi.stale_position_score(-0.001, 800.0, tick, 0.002)
    assert 0.0 <= s <= 1.0
    assert action


def test_capital_efficiency_grade() -> None:
    m = hqi.capital_efficiency_metrics(-0.002, 600.0)
    assert m["capital_efficiency_grade"] in ("HIGH", "MID", "LOW")


def test_time_trail_multiplier_monotone() -> None:
    m1, _, _ = hqi.time_trail_distance_multiplier(30.0)
    m2, _, _ = hqi.time_trail_distance_multiplier(800.0)
    assert m2 <= m1 <= 1.0


def test_rotation_conservative_by_default() -> None:
    r = hqi.rotation_eval(
        slots_used=4,
        slots_max=4,
        weakest_pair="DOGE/IDR",
        weakest_pqs=0.28,
        market_mode="CHOP",
        chop_conf=0.6,
    )
    assert r["rotation_allowed"] is False


def test_pqs_state_tightens_for_small_red_long_hold() -> None:
    @dataclass
    class P:
        pair: str = "DOGE/IDR"
        entry_price: float = 100.0
        regime: str = "SIDEWAYS"
        vol_ratio: float = 1.0
        peak_profit_pct: float = 0.001
        recovery_confidence: float = 1.0
        opened_at: float = 0.0

        @property
        def hold_minutes(self) -> float:
            return (time.time() - self.opened_at) / 60.0

    p = P(opened_at=time.time() - 8 * 3600)
    tick = {"last": 99.7, "high": 101.0, "low": 99.0, "bid": 99.6, "ask": 99.8, "volume": 1e9}
    btc = {"last": 1e6, "high": 1.02e6, "low": 0.98e6, "bid": 1e6, "ask": 1.0001e6, "volume": 1e10}
    r = compute_position_quality(
        p,
        99.7,
        btc_ticker=btc,
        coin_ticker=tick,
        btc_bias="bullish",
    )
    assert r.pqs <= r.pqs_pre_intel + 1e-9
    assert r.intel.get("hold_decay_penalty", 0) >= 0.0
    assert r.state == pqs_state_from_score(float(r.pqs))


def test_infer_exit_prefers_tp_in_chop_when_stale() -> None:
    from core.persistence.exit_dashboard_intel import infer_exit_plan_v2

    @dataclass
    class Q:
        partial_tp_done: bool = False
        regime: str = "SIDEWAYS"
        peak_profit_pct: float = 0.0

    q = Q()
    tick = {"last": 100.0, "high": 101.0, "low": 99.0}
    plan = infer_exit_plan_v2(
        q,
        tick,
        direction="long",
        cur=100.0,
        entry=98.0,
        tp=108.0,
        trail_ph="ACTIVE",
        lifecycle="HOLDING",
        market_mode="CHOP",
        stale_score=0.5,
    )
    assert plan == "FIXED_TP"
