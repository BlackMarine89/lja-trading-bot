"""Stabilization tests: trailing math, exit helpers, trade reason normalization."""

from __future__ import annotations

import time

from core.execution.exit_layers import get_profit_floor
from core.persistence import trade_history_json as thj
import config
from execution import (
    Position,
    _aggressive_exit_reason,
    _maybe_raise_stop_loss_after_peak,
    _signed_profit_pct,
    _update_unrealized_peak,
    check_profit_lock_exit,
    compute_trailing_stop,
    resolve_monitor_price,
)


def test_signed_profit_long() -> None:
    p = _mk_pos()
    assert abs(_signed_profit_pct(p, 101.0) - 0.01) < 1e-9


def test_signed_profit_short_skips_trailing_math() -> None:
    p = _mk_pos()
    p.direction = "short"
    on, trail = compute_trailing_stop(p, 99.0, 1.0, "SIDEWAYS")
    assert on is False


def test_trailing_requires_current_profit_not_only_stale_peak() -> None:
    p = _mk_pos()
    p.peak_profit_pct = 0.02  # stale high peak (2%)
    on, _ = compute_trailing_stop(p, 99.5, 1.0, "SIDEWAYS")  # -0.5% current
    assert on is False
    assert p.trailing_active is False


def test_trailing_activates_when_current_meets_gate() -> None:
    p = _mk_pos()
    fee_be = float(config.FEE_BREAKEVEN_TAKER)
    buf = float(config.TRAIL_ACTIVATION_BUFFER_SIDEWAYS)
    act = fee_be + buf
    margin = 0.002
    px = 100.0 * (1.0 + act + margin)
    p.peak_profit_pct = act + margin
    on, ts = compute_trailing_stop(p, px, 2.0, "SIDEWAYS")
    assert on is True
    assert p.trailing_active is True
    assert ts > 0


def test_aggressive_exit_reason() -> None:
    assert _aggressive_exit_reason("TAKE PROFIT") is True
    assert _aggressive_exit_reason("DEADLOCK TIME EXIT") is True
    assert _aggressive_exit_reason("random hold") is False


def test_normalize_deadlock_maps_time_exit() -> None:
    assert thj.normalize_exit_reason("DEADLOCK TIME EXIT") == "TIME_EXIT"


def test_normalize_manual_override() -> None:
    assert thj.normalize_exit_reason("MANUAL_OVERRIDE (external sell)") == "MANUAL_OVERRIDE"


def test_normalize_profit_lock_not_manual_exit() -> None:
    assert thj.normalize_exit_reason("PROFIT LOCK (micro peak=0.43%)") == "PROFIT_LOCK"
    assert thj.normalize_exit_reason("PROFIT LOCK (early peak=0.90%)") == "CONSENSUS_EXIT"


def _mk_pos() -> Position:
    return Position(
        id="t1",
        pair="ETH/IDR",
        direction="long",
        entry_price=100.0,
        qty=1.0,
        real_qty=1.0,
        stop_loss=90.0,
        hard_stop_loss=90.0,
        take_profit=110.0,
        atr=1.0,
        opened_at=time.time() - 3600,
    )


def test_profit_lock_exits_on_giveback_from_peak() -> None:
    p = _mk_pos()
    p.peak_profit_pct = 0.08
    # peak 8%, retrace 0.6% → floor 7.4%; current 7.3% should exit
    px = 100.0 * 1.073
    assert check_profit_lock_exit(p, px) != ""


def test_profit_lock_holds_when_above_floor() -> None:
    p = _mk_pos()
    p.peak_profit_pct = 0.08
    px = 100.0 * 1.079
    assert check_profit_lock_exit(p, px) == ""


def test_peak_floor_raises_trail_on_usdt_style_price() -> None:
    p = Position(
        id="u1",
        pair="OPN/USDT",
        direction="long",
        entry_price=0.2507,
        qty=10.0,
        real_qty=10.0,
        stop_loss=0.2465,
        take_profit=0.2654,
        atr=0.0347,
        opened_at=time.time() - 3600,
    )
    p.peak_profit_pct = 0.0818
    fee_be = float(config.FEE_BREAKEVEN_TAKER)
    buf = float(config.TRAIL_ACTIVATION_BUFFER_TRENDING_VOLATILE)
    px = 0.2507 * (1.0 + fee_be + buf + 0.01)
    on, trail = compute_trailing_stop(p, px, 0.0347, "TRENDING_VOLATILE")
    assert on is True
    # peak lock ~ peak - 0.4% retrace → trail near +7.4% not breakeven only
    assert trail >= 0.2507 * 1.07


def test_zero_price_never_triggers_stop_loss() -> None:
    from execution import PaperExecutionEngine

    eng = PaperExecutionEngine()
    p = _mk_pos()
    assert eng._check_exit_core(p, 0.0, None) == ""


def test_peak_raises_stop_loss_to_breakeven_plus_fees(monkeypatch) -> None:
    monkeypatch.setattr("execution.config.PROFIT_WATCH_TRIGGER_PCT", 0.005)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_SL_LOCK_ENABLED", True)
    p = _mk_pos()
    p.hard_stop_loss = 90.0
    p.stop_loss = 90.0
    _update_unrealized_peak(p, 100.55)  # +0.55% peak
    lock = float(getattr(config, "BREAKEVEN_RATCHET_LOCK_PCT", config.FEE_ROUND_TRIP_TAKER))
    assert get_profit_floor(p) >= 100.0 * (1.0 + lock) - 1e-9


def test_profit_to_sl_blocked_after_peak_via_raised_stop(monkeypatch) -> None:
    from execution import PaperExecutionEngine

    monkeypatch.setattr("execution.config.PROFIT_WATCH_TRIGGER_PCT", 0.008)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_SL_LOCK_ENABLED", True)
    eng = PaperExecutionEngine()
    p = _mk_pos()
    p.strategy_name = "CONSENSUS_CONT"
    p.hard_stop_loss = 90.0
    p.stop_loss = 90.0
    peak_px = 100.0 * 1.009
    _update_unrealized_peak(p, peak_px)
    fee = float(config.FEE_ROUND_TRIP_TAKER)
    assert get_profit_floor(p) >= 100.0 * (1.0 + fee) - 1e-9
    retrace_px = 100.0 * 1.012
    reason = eng._check_exit_core(p, retrace_px, None)
    assert reason not in ("HARD STOP LOSS", "PROFIT FLOOR STOP", "STOP LOSS")


def test_realtime_floor_skipped_during_recovery_grace(monkeypatch) -> None:
    import time

    from execution import sync_published_profit_floor_to_stop

    monkeypatch.setattr("execution.config.REALTIME_EXIT_PUBLISH_PROFIT_FLOOR", True)
    monkeypatch.setattr("execution.config.REALTIME_FLOOR_SYNC_STOP_ENABLED", True)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_TRIGGER_PCT", 0.01)
    p = _mk_pos()
    p.recovered = True
    p.recovery_grace_until = time.time() + 120
    p.hard_stop_loss = 96.5
    p.stop_loss = 96.5
    p.peak_profit_pct = 0.012
    out = sync_published_profit_floor_to_stop(p, current_price=100.2)
    assert out == 96.5
    assert get_profit_floor(p) == 0.0
    assert p.hard_stop_loss == 96.5


def test_realtime_floor_skipped_below_profit_watch_trigger(monkeypatch) -> None:
    from execution import sync_published_profit_floor_to_stop

    monkeypatch.setattr("execution.config.REALTIME_EXIT_PUBLISH_PROFIT_FLOOR", True)
    monkeypatch.setattr("execution.config.REALTIME_FLOOR_SYNC_STOP_ENABLED", True)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_TRIGGER_PCT", 0.01)
    p = _mk_pos()
    p.hard_stop_loss = 96.5
    p.stop_loss = 96.5
    p.peak_profit_pct = 0.006  # +0.6% — below 1% trigger
    out = sync_published_profit_floor_to_stop(p, current_price=100.4)
    assert out == 96.5
    assert get_profit_floor(p) == 0.0


def test_realtime_floor_skipped_when_recovered_price_below_stale_floor(monkeypatch) -> None:
    from execution import sync_published_profit_floor_to_stop

    monkeypatch.setattr("execution.config.REALTIME_EXIT_PUBLISH_PROFIT_FLOOR", True)
    monkeypatch.setattr("execution.config.REALTIME_FLOOR_SYNC_STOP_ENABLED", True)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_TRIGGER_PCT", 0.01)
    p = _mk_pos()
    p.recovered = True
    p.hard_stop_loss = 96.5
    p.stop_loss = 96.5
    p.peak_profit_pct = 0.012  # stale +1.2% peak from before restart
    out = sync_published_profit_floor_to_stop(p, current_price=99.5)  # now -0.5%
    assert out == 96.5
    assert get_profit_floor(p) == 0.0


def test_profit_watch_sl_lock_skipped_during_recovery_grace(monkeypatch) -> None:
    import time

    from execution import _apply_profit_watch_sl_lock

    monkeypatch.setattr("execution.config.PROFIT_WATCH_SL_LOCK_ENABLED", True)
    p = _mk_pos()
    p.recovered = True
    p.recovery_grace_until = time.time() + 120
    p.profit_watch_active = True
    p.hard_stop_loss = 96.5
    p.stop_loss = 96.5
    p.peak_profit_pct = 0.012
    _apply_profit_watch_sl_lock(p)
    assert get_profit_floor(p) == 0.0
    assert p.hard_stop_loss == 96.5


def test_raise_stop_after_peak_skipped_during_recovery_grace(monkeypatch) -> None:
    import time

    from execution import _maybe_raise_stop_loss_after_peak

    monkeypatch.setattr("execution.config.LIVE_EARLY_SL_RATCHET_ENABLED", True)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_TRIGGER_PCT", 0.01)
    p = _mk_pos()
    p.recovered = True
    p.recovery_grace_until = time.time() + 120
    p.hard_stop_loss = 96.5
    p.stop_loss = 96.5
    p.peak_profit_pct = 0.015
    _maybe_raise_stop_loss_after_peak(p)
    assert get_profit_floor(p) == 0.0
    assert p.hard_stop_loss == 96.5


def test_realtime_floor_sync_raises_stop_above_wide_sl(monkeypatch) -> None:
    from execution import PaperExecutionEngine, sync_published_profit_floor_to_stop

    monkeypatch.setattr("execution.config.REALTIME_EXIT_PUBLISH_PROFIT_FLOOR", True)
    monkeypatch.setattr("execution.config.REALTIME_FLOOR_SYNC_STOP_ENABLED", True)
    monkeypatch.setattr("execution.config.PROFIT_WATCH_MIN_LOCK_PCT", 0.004)
    p = _mk_pos()
    p.hard_stop_loss = 96.5
    p.stop_loss = 96.5
    p.peak_profit_pct = 0.012  # +1.2% peak
    floor_stop = sync_published_profit_floor_to_stop(p)
    assert get_profit_floor(p) > 100.0
    assert floor_stop == get_profit_floor(p)
    eng = PaperExecutionEngine()
    p.profit_watch_active = True
    p.opened_at = time.time() - 86400     # melewati masa tahan minimum
    reason = eng._check_exit_core(p, 100.6, None)  # di bawah lantai, masih untung
    assert reason == "PROFIT FLOOR STOP"


def test_ws_tick_updates_peak_when_fresher_than_cycle_price(monkeypatch) -> None:
    monkeypatch.setattr(
        "core.exchange.realtime_exit_signal.get_last_price",
        lambda _pair: 101.5,
    )
    p = _mk_pos()
    _update_unrealized_peak(p, 100.2)  # cycle ticker only +0.2%
    assert p.peak_profit_pct >= 0.014


def test_early_lock_does_not_force_breakeven_exit_on_retrace() -> None:
    from execution import check_consensus_early_lock_exit

    p = _mk_pos()
    p.strategy_name = "CONSENSUS_CONT"
    p.peak_profit_pct = 0.009
    px = 100.0 * 0.999
    assert check_consensus_early_lock_exit(p, px) == ""
