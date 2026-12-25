"""ASYM_GUARD entry/exit and portfolio guards."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import config
import pytest

from core.risk import pair_loss_attention as pla
from core.strategy import asym_guard as ag


class _Sig:
    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


class _Pos:
    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)
        self.opened_at = kw.get("opened_at", time.time())
        self.direction = kw.get("direction", "long")
        self.position_type = "paper"


@pytest.fixture
def asym_enabled(tmp_path, monkeypatch):
    state = tmp_path / "asym_guard_state.json"
    monkeypatch.setattr(ag, "_STATE_PATH", state)
    monkeypatch.setattr(ag, "_DAILY_SUMMARY_PATH", tmp_path / "asym_analytics.jsonl")
    monkeypatch.setattr(config, "ASYM_GUARD_ENABLED", True)
    monkeypatch.setattr(config, "ASYM_GUARD_PHASE", "A")
    monkeypatch.setattr(config, "ASYM_GUARD_ALLOWED_SOURCES", "CONSENSUS_CONT")
    monkeypatch.setattr(config, "ASYM_GUARD_MIN_PLANNED_RR", 2.0)
    monkeypatch.setattr(config, "TIMEFRAME_PRIMARY", "1h")
    monkeypatch.setattr(config, "MIN_HOLD_BEFORE_EXIT_S", 0)
    yield


def test_phase_a_blocks_trend(asym_enabled):
    sig = _Sig(
        pair="BTC/USDT",
        strategy_name="TREND",
        regime="TRENDING",
        entry=100.0,
        stop_loss=98.0,
        take_profit=106.0,
        atr=1.0,
    )
    ok, reason = ag.entry_allowed(None, sig)
    assert not ok
    assert "asym_source_blocked" in reason


def test_phase_a_allows_consensus_with_rr(asym_enabled):
    sig = _Sig(
        pair="BTC/USDT",
        strategy_name="CONSENSUS_CONT",
        regime="TRENDING",
        entry=100.0,
        stop_loss=98.5,
        take_profit=105.0,
        atr=0.8,
    )
    ok, reason = ag.entry_allowed(None, sig)
    assert ok, reason


def test_apply_entry_stops_tightens_sl(asym_enabled):
    sig = _Sig(pair="BTC/USDT", entry=100.0, stop_loss=85.0, take_profit=110.0, atr=0.5, regime="TRENDING")
    meta = ag.apply_entry_stops(sig)
    assert sig.stop_loss > 85.0
    assert meta["initial_sl"] == sig.stop_loss
    assert meta["planned_rr"] >= 2.0


def test_apply_entry_stops_wider_sl_in_sideways(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "ASYM_GUARD_SIDEWAYS_STOP_ATR_MULT", 2.0)
    monkeypatch.setattr(config, "ASYM_GUARD_SIDEWAYS_MAX_STOP_PCT", 0.020)
    trend = _Sig(pair="BTC/USDT", entry=100.0, stop_loss=90.0, take_profit=110.0, atr=0.5, regime="TRENDING")
    side = _Sig(pair="BTC/USDT", entry=100.0, stop_loss=90.0, take_profit=110.0, atr=0.5, regime="SIDEWAYS")
    mt = ag.apply_entry_stops(trend)
    ms = ag.apply_entry_stops(side)
    assert ms["stop_dist_pct"] > mt["stop_dist_pct"]
    assert side.stop_loss < trend.stop_loss


def test_sideways_longer_hold_before_time_stop(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "TIMEFRAME_PRIMARY", "5m")
    monkeypatch.setattr(config, "ASYM_GUARD_MAX_HOLD_CANDLES", 36)
    monkeypatch.setattr(config, "ASYM_GUARD_SIDEWAYS_MAX_HOLD_CANDLES", 48)
    monkeypatch.setattr(config, "ASYM_GUARD_TIME_STOP_PEAK_PCT", 0.003)
    monkeypatch.setattr(config, "ASYM_GUARD_TIME_STOP_CONTEXT_ENABLED", False)
    now = time.time()
    pos_sw = _Pos(
        pair="FLOKI/USDT",
        entry_price=100.0,
        regime="SIDEWAYS",
        opened_at=now - 47 * 5 * 60,
        peak_profit_pct=0.001,
        hard_stop_loss=98.0,
        asym_initial_sl=98.0,
        exit_stack="ASYM_GUARD",
    )
    ag.tag_position(pos_sw, _Sig(pair="FLOKI/USDT", strategy_name="CONSENSUS_CONT"), {"initial_sl": 98.0})
    assert ag.check_exit(pos_sw, 100.1) == ""
    pos_sw.opened_at = now - 49 * 5 * 60
    assert ag.check_exit(pos_sw, 100.1) == ag._EXIT_TIME


def test_time_stop_skips_underwater_position(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "TIMEFRAME_PRIMARY", "5m")
    monkeypatch.setattr(config, "ASYM_GUARD_MAX_HOLD_CANDLES", 36)
    monkeypatch.setattr(config, "ASYM_GUARD_TIME_STOP_PEAK_PCT", 0.003)
    monkeypatch.setattr(config, "ASYM_GUARD_TIME_STOP_CONTEXT_ENABLED", False)
    monkeypatch.setattr(config, "ASYM_GUARD_TIME_STOP_SKIP_UNDERWATER", True)
    now = time.time()
    pos = _Pos(
        pair="ETH/USDT",
        entry_price=100.0,
        regime="TRENDING",
        opened_at=now - 40 * 5 * 60,
        peak_profit_pct=0.001,
        hard_stop_loss=98.0,
        asym_initial_sl=98.0,
        exit_stack="ASYM_GUARD",
    )
    ag.tag_position(pos, _Sig(pair="ETH/USDT", strategy_name="CONSENSUS_CONT"), {"initial_sl": 98.0})
    assert ag.check_exit(pos, 99.0) == ""
    monkeypatch.setattr(config, "ASYM_GUARD_TIME_STOP_SKIP_UNDERWATER", False)
    assert ag.check_exit(pos, 99.0) == ag._EXIT_TIME


def test_trend_stall_exit_fires_on_flat_mfe(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "TIMEFRAME_PRIMARY", "1h")
    monkeypatch.setattr(config, "ASYM_GUARD_TREND_STALL_EXIT_ENABLED", True)
    monkeypatch.setattr(config, "ASYM_GUARD_TREND_STALL_MIN_CANDLES", 6)
    monkeypatch.setattr(config, "ASYM_GUARD_TREND_STALL_MAX_MFE_PCT", 0.003)
    now = time.time()
    pos = _Pos(
        pair="CHZ/USDT",
        entry_price=100.0,
        regime="TRENDING",
        signal_source="TREND",
        opened_at=now - 7 * 3600,
        peak_profit_pct=0.001,
        hard_stop_loss=98.0,
        asym_initial_sl=98.0,
        exit_stack="ASYM_GUARD",
    )
    ag.tag_position(pos, _Sig(pair="CHZ/USDT", strategy_name="TREND"), {"initial_sl": 98.0})
    assert ag.check_exit(pos, 99.5) == ag._EXIT_TREND_STALL


def test_trend_stall_exit_skips_consensus_cont(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "TIMEFRAME_PRIMARY", "1h")
    monkeypatch.setattr(config, "ASYM_GUARD_TREND_STALL_EXIT_ENABLED", True)
    monkeypatch.setattr(config, "ASYM_GUARD_TREND_STALL_MIN_CANDLES", 6)
    now = time.time()
    pos = _Pos(
        pair="DOGE/USDT",
        entry_price=100.0,
        regime="TRENDING",
        signal_source="CONSENSUS_CONT",
        opened_at=now - 7 * 3600,
        peak_profit_pct=0.001,
        hard_stop_loss=98.0,
        asym_initial_sl=98.0,
        exit_stack="ASYM_GUARD",
    )
    ag.tag_position(pos, _Sig(pair="DOGE/USDT", strategy_name="CONSENSUS_CONT"), {"initial_sl": 98.0})
    assert ag.check_exit(pos, 99.5) == ""


def test_catastrophe_registry_consensus_cont(asym_enabled, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PAIR_LOSS_ATTENTION_ENABLED", True)
    reg = tmp_path / "pair_loss_attention_registry.json"
    monkeypatch.setattr(pla, "_REGISTRY_PATH", reg)
    pla.clear_attention_cache()
    pos = _Pos(
        pair="EIGEN/USDT",
        entry_price=100.0,
        exit_stack="ASYM_GUARD",
        signal_source="CONSENSUS_CONT",
        asym_source_strategy="CONSENSUS_CONT",
        exit_reason="CATASTROPHE_STOP",
    )
    ok = ag.register_catastrophe_attention_from_close(pos, -14.57, caller="test")
    assert ok is True
    raw = json.loads(reg.read_text(encoding="utf-8"))
    assert raw["pairs"]["EIGEN"]["catastrophe_count"] == 1
    assert raw["pairs"]["EIGEN"]["last_signal_source"] == "CONSENSUS_CONT"


def test_trend_size_mult_applied_on_entry_allowed(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "ASYM_GUARD_ALLOWED_SOURCES", "TREND,CONSENSUS_CONT")
    monkeypatch.setattr(config, "ASYM_GUARD_TREND_SIZE_MULT", 0.70)
    sig = _Sig(
        pair="BTC/USDT",
        strategy_name="TREND",
        regime="TRENDING",
        entry=100.0,
        stop_loss=98.0,
        take_profit=106.0,
        atr=1.0,
        risk_compression_mult=1.0,
        feature_payload={"vol_ratio": 1.5},
    )
    ok, _ = ag.entry_allowed(None, sig)
    assert ok is True
    assert sig.risk_compression_mult == pytest.approx(0.70)


def test_consensus_cont_size_mult_unchanged(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "ASYM_GUARD_TREND_SIZE_MULT", 0.70)
    sig = _Sig(
        pair="BTC/USDT",
        strategy_name="CONSENSUS_CONT",
        regime="TRENDING",
        entry=100.0,
        stop_loss=98.0,
        take_profit=106.0,
        atr=1.0,
        risk_compression_mult=1.0,
    )
    ok, _ = ag.entry_allowed(None, sig)
    assert ok is True
    assert sig.risk_compression_mult == pytest.approx(1.0)


def test_trend_volume_confirm_fail(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "ASYM_GUARD_ALLOWED_SOURCES", "TREND")
    sig = _Sig(
        pair="BTC/USDT",
        strategy_name="TREND",
        regime="TRENDING",
        entry=100.0,
        stop_loss=98.0,
        take_profit=106.0,
        atr=1.0,
        feature_payload={"vol_ratio": 1.0},
    )
    ok, reason = ag.entry_allowed(None, sig)
    assert not ok
    assert reason.startswith("TREND_VOLUME_CONFIRM_FAIL")


def test_trend_concurrent_cap(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "ASYM_GUARD_ALLOWED_SOURCES", "TREND")
    monkeypatch.setattr(config, "ASYM_GUARD_TREND_MAX_CONCURRENT", 2)

    class _Eng:
        open_positions = [
            _Pos(pair="A/USDT", exit_stack="ASYM_GUARD", signal_source="TREND"),
            _Pos(pair="B/USDT", exit_stack="ASYM_GUARD", signal_source="TREND"),
        ]

    sig = _Sig(
        pair="C/USDT",
        strategy_name="TREND",
        regime="TRENDING",
        entry=100.0,
        stop_loss=98.0,
        take_profit=106.0,
        atr=1.0,
        feature_payload={"vol_ratio": 1.5},
    )
    ok, reason = ag.entry_allowed(_Eng(), sig)
    assert not ok
    assert reason.startswith("TREND_CONCURRENT_CAP")


def test_consensus_cont_skips_trend_volume_gate(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "ASYM_GUARD_TREND_MAX_CONCURRENT", 0)
    sig = _Sig(
        pair="BTC/USDT",
        strategy_name="CONSENSUS_CONT",
        regime="TRENDING",
        entry=100.0,
        stop_loss=98.5,
        take_profit=105.0,
        atr=0.8,
    )
    ok, reason = ag.entry_allowed(None, sig)
    assert ok, reason


def test_trail_floor_exits_instead_of_be(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "ASYM_GUARD_TRAIL_MIN_PROFIT_PCT", 0.005)
    pos = _Pos(
        pair="BTC/USDT",
        entry_price=100.0,
        exit_stack="ASYM_GUARD",
        asym_trail_armed=True,
        asym_be_armed=True,
        asym_trail_floor=100.5,
        hard_stop_loss=100.09,
        stop_loss=100.09,
    )
    assert ag.check_exit(pos, 100.4) == ag._EXIT_TRAIL


def test_entry_quality_abort_before_catastrophe(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "TIMEFRAME_PRIMARY", "1h")
    monkeypatch.setattr(config, "ASYM_GUARD_ENTRY_QUALITY_GATE_ENABLED", True)
    monkeypatch.setattr(config, "ASYM_GUARD_ENTRY_QUALITY_MIN_CANDLES", 3)
    monkeypatch.setattr(config, "ASYM_GUARD_ENTRY_QUALITY_MAX_CANDLES", 6)
    now = time.time()
    pos = _Pos(
        pair="ETH/USDT",
        entry_price=100.0,
        regime="TRENDING",
        signal_source="CONSENSUS_CONT",
        opened_at=now - 4 * 3600,
        peak_profit_pct=0.001,
        asym_catastrophe_sl=97.6,
        hard_stop_loss=98.0,
        asym_initial_sl=98.0,
        exit_stack="ASYM_GUARD",
    )
    ag.tag_position(pos, _Sig(pair="ETH/USDT", strategy_name="CONSENSUS_CONT"), {"initial_sl": 98.0})
    assert ag.check_exit(pos, 99.5) == ag._EXIT_ENTRY_QUALITY


def test_entry_quality_abort_disabled_by_default(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "TIMEFRAME_PRIMARY", "1h")
    monkeypatch.setattr(config, "ASYM_GUARD_ENTRY_QUALITY_GATE_ENABLED", False)
    now = time.time()
    pos = _Pos(
        pair="ETH/USDT",
        entry_price=100.0,
        regime="TRENDING",
        signal_source="CONSENSUS_CONT",
        opened_at=now - 4 * 3600,
        peak_profit_pct=0.001,
        asym_catastrophe_sl=97.6,
        hard_stop_loss=98.0,
        asym_initial_sl=98.0,
        exit_stack="ASYM_GUARD",
    )
    ag.tag_position(pos, _Sig(pair="ETH/USDT", strategy_name="CONSENSUS_CONT"), {"initial_sl": 98.0})
    assert ag.check_exit(pos, 99.5) != ag._EXIT_ENTRY_QUALITY


def test_entry_preflight_blocks_weak_final_score(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "ASYM_GUARD_ENTRY_PREFLIGHT_ENABLED", True)
    monkeypatch.setattr(config, "ASYM_GUARD_ENTRY_MIN_FINAL_SCORE", 0.58)
    sig = _Sig(
        pair="BTC/USDT",
        strategy_name="CONSENSUS_CONT",
        regime="TRENDING",
        entry=100.0,
        stop_loss=98.0,
        take_profit=106.0,
        atr=1.0,
        final_score=0.50,
    )
    ok, reason = ag.entry_allowed(None, sig)
    assert not ok
    assert "asym_entry_final_score" in reason


def test_entry_preflight_allows_strong_signal(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "ASYM_GUARD_ENTRY_PREFLIGHT_ENABLED", True)
    monkeypatch.setattr(config, "ASYM_GUARD_ENTRY_MIN_FINAL_SCORE", 0.58)
    sig = _Sig(
        pair="BTC/USDT",
        strategy_name="CONSENSUS_CONT",
        regime="TRENDING",
        entry=100.0,
        stop_loss=98.0,
        take_profit=106.0,
        atr=1.0,
        final_score=0.65,
        ml_confidence=0.60,
    )
    ok, reason = ag.entry_allowed(None, sig)
    assert ok, reason


def test_major_pair_extends_time_stop_hold(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "TIMEFRAME_PRIMARY", "5m")
    monkeypatch.setattr(config, "ASYM_GUARD_MAX_HOLD_CANDLES", 36)
    monkeypatch.setattr(config, "ASYM_GUARD_TIME_STOP_PEAK_PCT", 0.003)
    monkeypatch.setattr(config, "ASYM_GUARD_TIME_STOP_WEEKEND_ENABLED", False)
    monkeypatch.setattr(config, "ASYM_GUARD_TIME_STOP_LOW_VOL_ENABLED", False)
    monkeypatch.setattr(config, "MAJOR_CRYPTO_BASES", ("BTC", "ETH"))
    monkeypatch.setattr(config, "ASYM_GUARD_MAJOR_TIME_STOP_HOLD_MULT", 1.5)
    monkeypatch.setattr(config, "ASYM_GUARD_TIME_STOP_MAX_HOLD_CANDLES", 80)
    now = time.time()
    pos = _Pos(
        pair="BTC/USDT",
        entry_price=100000.0,
        atr=300.0,
        regime="TRENDING",
        opened_at=now - 37 * 5 * 60,
        peak_profit_pct=0.0005,
        hard_stop_loss=99000.0,
        asym_initial_sl=99000.0,
        exit_stack="ASYM_GUARD",
    )
    hold, peak, detail = ag.time_stop_params(pos)
    assert hold == 54
    assert peak == pytest.approx(0.0015)
    assert "major" in detail["adjustments"]
    assert ag.check_exit(pos, 100010.0) == ""


def test_weekend_extends_time_stop_hold(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "TIMEFRAME_PRIMARY", "5m")
    monkeypatch.setattr(config, "ASYM_GUARD_MAX_HOLD_CANDLES", 36)
    monkeypatch.setattr(config, "ASYM_GUARD_TIME_STOP_MAJOR_ENABLED", False)
    monkeypatch.setattr(config, "ASYM_GUARD_TIME_STOP_LOW_VOL_ENABLED", False)
    monkeypatch.setattr(config, "ASYM_GUARD_WEEKEND_TIME_STOP_HOLD_MULT", 1.5)
    monkeypatch.setattr(config, "ASYM_GUARD_TIME_STOP_MAX_HOLD_CANDLES", 80)
    monkeypatch.setattr(ag, "_is_weekend_wib", lambda: True)
    pos = _Pos(pair="DOGE/USDT", entry_price=1.0, atr=0.004, regime="TRENDING", exit_stack="ASYM_GUARD")
    hold, _peak, detail = ag.time_stop_params(pos)
    assert hold == 54
    assert "weekend" in detail["adjustments"]


def test_low_vol_extends_time_stop_hold(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "TIMEFRAME_PRIMARY", "5m")
    monkeypatch.setattr(config, "ASYM_GUARD_MAX_HOLD_CANDLES", 36)
    monkeypatch.setattr(config, "ASYM_GUARD_TIME_STOP_MAJOR_ENABLED", False)
    monkeypatch.setattr(config, "ASYM_GUARD_TIME_STOP_WEEKEND_ENABLED", False)
    monkeypatch.setattr(config, "ASYM_GUARD_LOW_VOL_ATR_PCT_THRESHOLD", 0.45)
    monkeypatch.setattr(config, "ASYM_GUARD_LOW_VOL_TIME_STOP_HOLD_MULT", 1.35)
    monkeypatch.setattr(config, "ASYM_GUARD_TIME_STOP_MAX_HOLD_CANDLES", 80)
    pos = _Pos(pair="DOGE/USDT", entry_price=100.0, atr=0.3, regime="TRENDING", exit_stack="ASYM_GUARD")
    hold, peak, detail = ag.time_stop_params(pos)
    assert hold == 48
    assert peak == pytest.approx(0.0012)
    assert "low_vol" in detail["adjustments"]


def test_btc_weekend_low_vol_combined_capped(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "TIMEFRAME_PRIMARY", "5m")
    monkeypatch.setattr(config, "ASYM_GUARD_MAX_HOLD_CANDLES", 36)
    monkeypatch.setattr(config, "MAJOR_CRYPTO_BASES", ("BTC",))
    monkeypatch.setattr(config, "ASYM_GUARD_TIME_STOP_MAX_HOLD_CANDLES", 72)
    monkeypatch.setattr(ag, "_is_weekend_wib", lambda: True)
    pos = _Pos(pair="BTC/USDT", entry_price=100000.0, atr=250.0, regime="TRENDING", exit_stack="ASYM_GUARD")
    hold, peak, detail = ag.time_stop_params(pos)
    assert hold == 72
    assert set(detail["adjustments"]) == {"major", "weekend", "low_vol"}
    assert peak == pytest.approx(0.0012)


def test_be_and_trail_exit(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "ASYM_GUARD_BE_TRIGGER_PCT", 0.005)
    monkeypatch.setattr(config, "ASYM_GUARD_TRAIL_TRIGGER_PCT", 0.01)
    sig = _Sig(pair="BTC/USDT", strategy_name="CONSENSUS_CONT", entry=100.0, atr=0.5)
    meta = ag.apply_entry_stops(sig)
    pos = _Pos(
        pair="BTC/USDT",
        entry_price=100.0,
        atr=0.5,
        hard_stop_loss=meta["initial_sl"],
        stop_loss=meta["initial_sl"],
        qty=1.0,
    )
    ag.tag_position(pos, sig, meta)
    ag.update_monitor(pos, 100.6)
    assert pos.asym_be_armed
    ag.update_monitor(pos, 101.2)
    assert pos.asym_trail_armed
    reason = ag.check_exit(pos, meta["initial_sl"] - 0.01)
    assert reason in (ag._EXIT_INITIAL, ag._EXIT_CATASTROPHE, ag._EXIT_TRAIL)


def test_pair_daily_cap_blocks_reentry(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "LIVE_PAIR_BLACKLIST_ENABLED", False)
    from core.execution.live_pair_blacklist import clear_blacklist_cache

    clear_blacklist_cache()
    st = ag._load_state()
    st.pair_daily_pnl["WIF/USDT"] = -55.0
    st.pair_blacklist_until["WIF/USDT"] = time.time() + 3600
    ag._save_state(st)
    sig = _Sig(
        pair="WIF/USDT",
        strategy_name="CONSENSUS_CONT",
        regime="TRENDING",
        entry=1.0,
        stop_loss=0.99,
        take_profit=1.05,
        atr=0.01,
    )
    ok, reason = ag.entry_allowed(None, sig)
    assert not ok
    assert "asym_pair_daily_cap" in reason


def test_regime_overflow_allows_high_score_volatile(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "ASYM_GUARD_REGIME_OVERFLOW_TRADES", 3)
    monkeypatch.setattr(config, "ASYM_GUARD_REGIME_OVERFLOW_MIN_SCORE", 70.0)
    sig = _Sig(
        pair="UNI/USDT",
        strategy_name="CONSENSUS_CONT",
        regime="TRENDING_VOLATILE",
        entry=10.0,
        stop_loss=9.85,
        take_profit=10.5,
        atr=0.08,
        final_score=75.0,
    )
    ok, reason = ag.entry_allowed(None, sig)
    assert ok, reason
    assert getattr(sig, "_asym_overflow_pending", "") == "regime"
    assert sig.risk_compression_mult == pytest.approx(0.6)


def test_regime_overflow_blocks_low_score(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "ASYM_GUARD_REGIME_OVERFLOW_TRADES", 3)
    monkeypatch.setattr(config, "ASYM_GUARD_REGIME_OVERFLOW_MIN_SCORE", 70.0)
    sig = _Sig(
        pair="UNI/USDT",
        strategy_name="CONSENSUS_CONT",
        regime="TRENDING_VOLATILE",
        entry=10.0,
        stop_loss=9.85,
        take_profit=10.5,
        atr=0.08,
        final_score=50.0,
    )
    ok, reason = ag.entry_allowed(None, sig)
    assert not ok
    assert "asym_regime_blocked" in reason


def test_max_trades_zero_disables_daily_cap(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "ASYM_GUARD_MAX_TRADES_PER_DAY", 0)
    st = ag._load_state()
    st.entries_today = 200
    ag._save_state(st)
    sig = _Sig(
        pair="BTC/USDT",
        strategy_name="CONSENSUS_CONT",
        regime="TRENDING",
        entry=100.0,
        stop_loss=98.5,
        take_profit=105.0,
        atr=0.8,
        final_score=50.0,
    )
    ok, reason = ag.entry_allowed(None, sig)
    assert ok, reason
    assert reason != "asym_max_trades_per_day"


def test_max_trades_soft_overflow_allows_reserve(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "ASYM_GUARD_MAX_TRADES_PER_DAY", 2)
    monkeypatch.setattr(config, "ASYM_GUARD_SOFT_OVERFLOW_TRADES", 2)
    monkeypatch.setattr(config, "ASYM_GUARD_SOFT_OVERFLOW_MIN_SCORE", 68.0)
    st = ag._load_state()
    st.entries_today = 2
    ag._save_state(st)
    sig = _Sig(
        pair="BTC/USDT",
        strategy_name="CONSENSUS_CONT",
        regime="TRENDING",
        entry=100.0,
        stop_loss=98.5,
        take_profit=105.0,
        atr=0.8,
        final_score=72.0,
    )
    ok, reason = ag.entry_allowed(None, sig)
    assert ok, reason
    assert getattr(sig, "_asym_overflow_pending", "") == "max_trades"


def test_on_entry_committed_tracks_overflow_counters(asym_enabled, monkeypatch):
    monkeypatch.setattr(config, "ASYM_GUARD_MAX_TRADES_PER_DAY", 1)
    monkeypatch.setattr(config, "ASYM_GUARD_SOFT_OVERFLOW_TRADES", 2)
    monkeypatch.setattr(config, "ASYM_GUARD_SOFT_OVERFLOW_MIN_SCORE", 60.0)
    st = ag._load_state()
    st.entries_today = 1
    ag._save_state(st)
    sig = _Sig(
        pair="BTC/USDT",
        strategy_name="CONSENSUS_CONT",
        regime="TRENDING",
        entry=100.0,
        stop_loss=98.5,
        take_profit=105.0,
        atr=0.8,
        final_score=80.0,
    )
    ok, _ = ag.entry_allowed(None, sig)
    assert ok
    ag.on_entry_committed(None, sig)
    st2 = ag._load_state()
    assert st2.entries_today == 2
    assert st2.soft_overflow_used_today == 1
