"""Live exchange truth reconciliation — startup, shutdown guard, drift, entry lock."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import config
from core.execution import live_exchange_reconciliation as ler


def _engine():
    eng = MagicMock()
    eng.mode = "live"
    eng._exchange_ready = True
    eng.open_positions = []
    eng.fetch_all_balances.return_value = {"DOGE": 100.0, "IDR": 1_000_000.0}
    return eng


def test_startup_restore_from_exchange_when_runtime_empty():
    eng = _engine()
    risk = MagicMock()
    risk.state.open_positions = 0

    ex_assets = {
        "material_count": 2,
        "material_assets": [
            {"pair": "DOGE/IDR", "qty": 100.0},
            {"pair": "ADA/IDR", "qty": 50.0},
        ],
        "balances": {"DOGE": 100.0, "ADA": 50.0, "IDR": 1e6},
        "open_order_count": 0,
    }
    before = {
        "exchange_assets": 2,
        "runtime_positions": 0,
        "persisted_positions": 0,
        "missing_runtime": ["DOGE/IDR", "ADA/IDR"],
        "mismatch": True,
    }
    after = {
        "exchange_assets": 2,
        "runtime_positions": 2,
        "persisted_positions": 2,
        "missing_runtime": [],
        "mismatch": False,
    }

    with patch.object(ler, "fetch_exchange_live_assets", return_value=ex_assets):
        with patch.object(ler, "reconcile_runtime_vs_exchange", side_effect=[before, after]):
            with patch.object(
                ler,
                "rebuild_live_positions_from_exchange",
                return_value={"synthetic_restored": 2, "registry_hydrated": 0},
            ) as mock_rebuild:
                report = ler.startup_live_reconciliation(eng, risk)

    assert report.get("recovered") == 2
    mock_rebuild.assert_called_once()
    assert eng._live_reconcile_complete is True
    assert eng._live_startup_lock is False


def test_shutdown_guard_overrides_empty_runtime_snapshot():
    eng = _engine()
    risk = MagicMock()

    with patch.object(
        ler,
        "fetch_exchange_live_assets",
        return_value={"material_count": 3, "balances": {"BAN": 1.0}},
    ):
        with patch.object(ler, "rebuild_live_positions_from_exchange", return_value={}) as mock_rb:
            ok = ler.shutdown_live_reconciliation_guard(eng, risk, open_positions=[])

    assert ok is True
    mock_rb.assert_called_once()


def test_shutdown_guard_skips_when_runtime_has_positions():
    eng = _engine()
    eng.open_positions = [MagicMock(position_type="live")]
    with patch.object(ler, "fetch_exchange_live_assets", return_value={"material_count": 3}):
        with patch.object(ler, "rebuild_live_positions_from_exchange") as mock_rb:
            ok = ler.shutdown_live_reconciliation_guard(eng, None, open_positions=eng.open_positions)
    assert ok is False
    mock_rb.assert_not_called()


def test_startup_lock_blocks_live_entry():
    eng = _engine()
    eng._live_startup_lock = True
    blocked, reason = ler.live_reconciliation_blocks_entry(eng)
    assert blocked is True
    assert reason == "live_startup_lock"


def test_drift_recovery_sets_block():
    eng = _engine()
    risk = MagicMock()
    with patch.object(
        ler,
        "fetch_exchange_live_assets",
        return_value={"material_count": 1, "material_assets": [{"pair": "XRP/IDR"}]},
    ):
        with patch.object(
            ler,
            "reconcile_runtime_vs_exchange",
            side_effect=[
                {
                    "mismatch": True,
                    "runtime_positions": 0,
                    "exchange_assets": 1,
                    "missing_runtime": ["XRP/IDR"],
                    "persisted_positions": 0,
                },
                {
                    "mismatch": False,
                    "runtime_positions": 1,
                    "exchange_assets": 1,
                    "missing_runtime": [],
                    "persisted_positions": 1,
                },
            ],
        ):
            with patch.object(
                ler,
                "rebuild_live_positions_from_exchange",
                return_value={"synthetic_restored": 1},
            ):
                report = ler.validate_live_position_integrity(eng, risk, recover=True)

    assert report.get("recovered") == 1
    assert float(getattr(eng, "_live_drift_block_until", 0)) > 0


def test_commit_live_entry_blocked_during_startup_lock():
    from core.execution.live_commit import commit_live_entry

    eng = _engine()
    eng._live_startup_lock = True
    trace = {"live_allow": True, "final_live_score": 5.0, "final_live_score_threshold": 4.0}
    sig = MagicMock(entry=1000.0)
    pos = commit_live_entry(
        pair="BTC/IDR",
        decision_trace=trace,
        open_fn=MagicMock(),
        signal=sig,
        qty=0.001,
        engine=eng,
    )
    assert pos is None


def test_periodic_skips_off_cycle():
    eng = _engine()
    with patch.object(ler, "validate_live_position_integrity") as mock_v:
        assert ler.maybe_periodic_live_exchange_reconcile(eng, None, cycle=3) is None
        mock_v.assert_not_called()


def test_periodic_runs_on_cycle_boundary():
    eng = _engine()
    with patch.object(ler, "validate_live_position_integrity", return_value={"ok": True}) as mock_v:
        out = ler.maybe_periodic_live_exchange_reconcile(eng, None, cycle=25)
    mock_v.assert_called_once()
    assert out == {"ok": True}
