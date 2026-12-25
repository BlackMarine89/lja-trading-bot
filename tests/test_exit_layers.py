"""Layered exit architecture tests."""

from __future__ import annotations

import time

from core.execution.exit_layers import (
    HARD_STOP_LOSS,
    PROFIT_FLOOR_STOP,
    classify_stop_touch,
    migrate_legacy_stop_fields,
    normalize_exit_reason,
    set_hard_stop_loss,
)
from execution import Position, _apply_profit_watch_sl_lock, PaperExecutionEngine


def _pos(**kw) -> Position:
    base = dict(
        id="t1",
        pair="ETH/USDT",
        direction="long",
        entry_price=100.0,
        qty=1.0,
        real_qty=1.0,
        stop_loss=98.0,
        take_profit=104.0,
        atr=1.0,
        hard_stop_loss=98.0,
    )
    base.update(kw)
    return Position(**base)


def test_migrate_legacy_sl_above_entry_splits_layers():
    p = _pos(stop_loss=100.5, hard_stop_loss=0.0, profit_floor=0.0)
    migrate_legacy_stop_fields(p)
    assert p.profit_floor == 100.5
    assert p.hard_stop_loss < 100.0
    assert p.stop_loss == p.hard_stop_loss


def test_profit_watch_lock_does_not_raise_hard_stop():
    p = _pos(profit_watch_active=True, peak_profit_pct=0.012)
    _apply_profit_watch_sl_lock(p)
    assert p.profit_floor > 100.0
    assert p.hard_stop_loss == 98.0
    assert p.stop_loss == 98.0


def test_check_exit_profit_floor_vs_hard_stop():
    eng = PaperExecutionEngine()
    p = _pos(hard_stop_loss=98.0, profit_floor=101.0, stop_loss=98.0, peak_profit_pct=0.02,
             profit_watch_active=True, opened_at=time.time() - 86400)
    reason = eng._check_exit_core(p, 100.8, None)
    assert reason == "PROFIT FLOOR STOP"

    p2 = _pos(hard_stop_loss=98.0, profit_floor=0.0, stop_loss=98.0)
    reason2 = eng._check_exit_core(p2, 97.5, None)
    assert reason2 == "HARD STOP LOSS"


def test_normalize_exit_reasons():
    assert normalize_exit_reason("STOP LOSS") == HARD_STOP_LOSS
    assert normalize_exit_reason("HARD STOP LOSS") == HARD_STOP_LOSS
    assert normalize_exit_reason("PROFIT FLOOR STOP") == PROFIT_FLOOR_STOP
    assert normalize_exit_reason("PROFIT WATCH (retrace peak=1.2%)") == "PROFIT_WATCH"
    assert normalize_exit_reason("PROFIT LOCK (early peak=0.90%)") == "CONSENSUS_EXIT"


def test_classify_stop_touch():
    p = _pos(hard_stop_loss=98.0, profit_floor=100.2, stop_loss=98.0)
    assert classify_stop_touch(p, 100.1) == PROFIT_FLOOR_STOP
    assert classify_stop_touch(p, 97.9) == HARD_STOP_LOSS
