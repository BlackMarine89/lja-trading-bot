"""200-trade audit cycle state."""

from __future__ import annotations

from core.analytics.trade_audit_epoch import (
    audit_cycle_progress,
    complete_audit_cycle,
    load_epoch_state,
    slice_epoch_trades,
)


def test_audit_cycle_progress_at_200():
    p = audit_cycle_progress(200, cycle_size=200)
    assert p["audit_due"] is True
    assert p["pct_complete"] == 100.0


def test_slice_and_restart(tmp_path):
    path = tmp_path / "epoch.json"
    trades = [{"id": i} for i in range(250)]
    sliced = slice_epoch_trades(trades, {"trade_skip_count": 0})
    assert len(sliced) == 250

    complete_audit_cycle(
        total_trades_loaded=200,
        epoch_metrics={"n": 200, "wr": 80.0, "pf": 2.1},
        path=path,
    )
    st = load_epoch_state(path)
    assert st["trade_skip_count"] == 200
    assert st["epoch"] == 2
    assert len(slice_epoch_trades(trades, st)) == 50
