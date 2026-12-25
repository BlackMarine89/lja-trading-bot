"""Recovery grace, revalidation, fail-safe, and exit priority."""

from __future__ import annotations

import time
from types import SimpleNamespace

import config
from core.recovery.recovery_stabilization import (
    STATE_GRACE_PERIOD,
    STATE_MARKET_VALIDATION,
    STATE_NORMAL,
    apply_failsafe_release,
    evaluate_exit_suppression,
    exit_priority,
    in_recovery_grace,
    recovery_elapsed_s,
    stamp_recovered_position,
    tick_market_revalidation,
    validate_market_snapshot,
)
from execution import Position, PaperExecutionEngine, compute_trailing_stop


def _pos() -> Position:
    return Position(
        id="r1",
        pair="DOGE/IDR",
        direction="long",
        entry_price=100.0,
        qty=10.0,
        real_qty=10.0,
        stop_loss=90.0,
        take_profit=120.0,
        atr=1.0,
        trailing_active=True,
        trailing_stop=99.0,
        peak_profit_pct=0.02,
    )


def test_stamp_resets_recovery_elapsed():
    """Fresh stamp must not inherit stale boot elapsed (e.g. 31069s)."""
    p = _pos()
    setattr(p, "recovered_at", time.time() - 31_000.0)
    stamp_recovered_position(p)
    assert recovery_elapsed_s(p) < 5.0
    assert apply_failsafe_release(p) is False


def test_failsafe_blocked_during_grace(monkeypatch):
    monkeypatch.setattr(config, "MAX_RECOVERY_LOCK_SECONDS", 1.0)
    monkeypatch.setattr(config, "RECOVERY_GRACE_SECONDS", 120.0)
    p = _pos()
    stamp_recovered_position(p)
    setattr(p, "recovery_stabilization_at", time.time() - 500.0)
    assert in_recovery_grace(p) is True
    assert apply_failsafe_release(p) is False


def test_revalidation_without_ticker_timestamp():
    """fetch_ticker-style snap (no ts) must still revalidate after N updates."""
    p = _pos()
    stamp_recovered_position(p)
    snap = {"last": 100.0, "bid": 99.9, "ask": 100.1}
    tick_market_revalidation(p, snap)
    tick_market_revalidation(p, snap)
    assert p.market_revalidated is True


def test_validate_market_no_timestamp():
    chk = validate_market_snapshot({"last": 50.0, "bid": 49.0, "ask": 51.0})
    assert chk["ticker_ok"] is True
    assert chk["orderbook_ok"] is True


def test_failsafe_releases_after_max_lock(monkeypatch):
    monkeypatch.setattr(config, "MAX_RECOVERY_LOCK_SECONDS", 5.0)
    monkeypatch.setattr(config, "RECOVERY_GRACE_SECONDS", 1.0)
    p = _pos()
    stamp_recovered_position(p)
    setattr(p, "recovery_stabilization_at", time.time() - 10.0)
    setattr(p, "recovery_grace_until", time.time() - 5.0)
    assert apply_failsafe_release(p) is True
    assert p.market_revalidated is True
    assert p.recovery_failsafe_active is True
    assert p.recovery_state == STATE_NORMAL


def test_untung_dijual_bertahap_setelah_masa_tenang(monkeypatch):
    monkeypatch.setattr(config, "RECOVERY_GRACE_SECONDS", 0.5)
    p = _pos()
    stamp_recovered_position(p)
    time.sleep(0.6)
    eng = PaperExecutionEngine()
    p.market_revalidated = True
    reason = eng._check_exit(p, 121.0, None)
    assert reason.startswith("TANGGA_PARTIAL_EXIT")


def test_take_profit_blocked_during_grace():
    p = _pos()
    stamp_recovered_position(p)
    eng = PaperExecutionEngine()
    reason = eng._check_exit(p, 121.0, None)
    assert reason == ""


def test_hard_sl_always_allowed():
    p = _pos()
    stamp_recovered_position(p)
    eng = PaperExecutionEngine()
    assert eng._check_exit(p, 89.0, None) == "HARD STOP LOSS"


def test_trailing_suppressed_during_grace():
    p = _pos()
    stamp_recovered_position(p)
    p.trailing_active = True
    p.trailing_stop = 99.0
    p.peak_profit_pct = 0.005  # below PROFIT_LOCK_TRIGGER — grace may suppress
    eng = PaperExecutionEngine()
    assert eng._check_exit(p, 98.5, None) == ""


def test_deep_pqs_high_priority_after_grace(monkeypatch):
    monkeypatch.setattr(config, "RECOVERY_GRACE_SECONDS", 0.1)
    p = _pos()
    stamp_recovered_position(p)
    time.sleep(0.15)
    pqs = SimpleNamespace(pqs=0.05)
    suppress, _ = evaluate_exit_suppression(
        p,
        "POSITION QUALITY EXIT (PQS=0.05)",
        current=100.0,
        pqs_result=pqs,
    )
    assert suppress is False


def test_restart_lifecycle_flow(monkeypatch):
    monkeypatch.setattr(config, "RECOVERY_GRACE_SECONDS", 0.2)
    p = _pos()
    stamp_recovered_position(p)
    assert in_recovery_grace(p)
    assert p.recovery_state == STATE_GRACE_PERIOD
    snap = {"last": 100.0, "bid": 99.0, "ask": 101.0}
    tick_market_revalidation(p, snap)
    tick_market_revalidation(p, snap)
    time.sleep(0.25)
    tick_market_revalidation(p, snap)
    assert p.market_revalidated is True
    eng = PaperExecutionEngine()
    assert eng._check_exit(p, 121.0, None).startswith("TANGGA_PARTIAL_EXIT")


def test_exit_priority_tp_is_medium():
    p = _pos()
    assert exit_priority("TAKE PROFIT", p) == "MEDIUM"


def test_trailing_deferred_during_grace():
    p = _pos()
    stamp_recovered_position(p)
    on, _ = compute_trailing_stop(p, 101.0, 1.0, "SIDEWAYS")
    assert on is False
