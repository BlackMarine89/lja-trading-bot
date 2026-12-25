"""Position plane + orphan adoption hardening."""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import config
from core.execution.wallet_entry_guard import (
    live_entry_orphan_prevention_blocked,
    summarize_untracked_wallet_exposure,
)
from core.recovery.position_recovery import (
    collect_material_wallet_pairs,
    force_adopt_untracked_wallet_positions,
    purge_wallet_ghost_positions,
)


def test_zero_orphan_allows_entry_until_adopt_streak_exhausted(monkeypatch) -> None:
    monkeypatch.setattr(config, "WALLET_ZERO_ORPHAN_ENTRY_BLOCK", True, raising=False)
    monkeypatch.setattr(config, "WALLET_ZERO_ORPHAN_MAX_ADOPT_ATTEMPTS", 3, raising=False)
    engine = SimpleNamespace(mode="live", open_positions=[], _dashboard_equity=1000.0)
    engine._untracked_adopt_fail_streak = 1
    with patch(
        "core.execution.wallet_entry_guard.summarize_untracked_wallet_exposure",
        return_value={
            "untracked_count": 2,
            "untracked_pairs": [{"pair": "PENDLE/USDT"}],
            "untracked_notional_quote": 20.0,
        },
    ):
        blocked, reason = live_entry_orphan_prevention_blocked(engine, "BTC/USDT", price=60000.0)
    assert blocked is False
    assert getattr(engine, "_urgent_wallet_sync") is True

    engine._untracked_adopt_fail_streak = 3
    with patch(
        "core.execution.wallet_entry_guard.summarize_untracked_wallet_exposure",
        return_value={
            "untracked_count": 2,
            "untracked_pairs": [{"pair": "PENDLE/USDT"}],
            "untracked_notional_quote": 20.0,
        },
    ):
        blocked, reason = live_entry_orphan_prevention_blocked(engine, "BTC/USDT", price=60000.0)
    assert blocked is True
    assert "zero_orphan_policy" in reason
    assert "adopt_attempts=3" in reason


def test_summarize_untracked_uses_fresh_inventory_cache(monkeypatch) -> None:
    monkeypatch.setattr(config, "WALLET_INVENTORY_CACHE_MAX_AGE_S", 90, raising=False)
    engine = MagicMock()
    engine.open_positions = []
    engine._last_wallet_inventory = {
        "untracked_assets": [
            {
                "pair": "KERNEL/USDT",
                "asset": "KERNEL",
                "exchange_qty": 100.0,
                "notional_quote": 10.0,
            }
        ]
    }
    engine._last_wallet_inventory_ts = time.time()
    snap = summarize_untracked_wallet_exposure(engine)
    assert snap["untracked_count"] == 1
    assert snap["source"] == "wallet_inventory_cache"
    engine.fetch_all_balances.assert_not_called()


def test_collect_material_wallet_pairs_merges_untracked() -> None:
    engine = SimpleNamespace(
        open_positions=[
            SimpleNamespace(pair="ETH/USDT", position_type="live", is_paper=False),
        ],
        _last_wallet_inventory={
            "untracked_assets": [{"pair": "PENDLE/USDT", "notional_quote": 10.0}]
        },
        _ownership_flip_adopt_pairs=set(),
    )
    pairs = collect_material_wallet_pairs(engine)
    assert "ETH/USDT" in pairs
    assert "PENDLE/USDT" in pairs


def test_ghost_purge_requires_double_zero_confirm(monkeypatch) -> None:
    monkeypatch.setattr(config, "WALLET_GHOST_PURGE_ZERO_CONFIRM_READS", 2, raising=False)
    pos = SimpleNamespace(
        pair="TEST/USDT",
        position_type="live",
        pending=False,
        real_qty=10.0,
        qty=10.0,
        id="t1",
        entry_price=1.0,
    )
    engine = SimpleNamespace(open_positions=[pos])
    exb = {"TEST": 0.0}
    prices = {"TEST/USDT": 1.0}

    with patch(
        "core.ml.exit_finalization.pair_recently_closed",
        return_value=False,
    ), patch(
        "core.recovery.position_recovery.remove_position_on_close",
        lambda **k: None,
    ):
        n1 = purge_wallet_ghost_positions(engine, None, exb, prices, persist=False)
        assert n1 == 0
        assert len(engine.open_positions) == 1
        n2 = purge_wallet_ghost_positions(engine, None, exb, prices, persist=False)
        assert n2 == 1
        assert len(engine.open_positions) == 0


def test_ghost_purge_skips_empty_balance_snapshot(monkeypatch) -> None:
    monkeypatch.setattr(config, "WALLET_GHOST_PURGE_ZERO_CONFIRM_READS", 2, raising=False)
    pos = SimpleNamespace(
        pair="TEST/USDT",
        position_type="live",
        pending=False,
        real_qty=10.0,
        qty=10.0,
        id="t1",
        entry_price=1.0,
    )
    engine = SimpleNamespace(open_positions=[pos])
    n = purge_wallet_ghost_positions(engine, None, {}, {"TEST/USDT": 1.0}, persist=False)
    assert n == 0
    assert len(engine.open_positions) == 1


def test_clear_recent_pair_close_on_ownership_flip(monkeypatch) -> None:
    from core.recovery.position_recovery import _clear_recent_pair_close

    engine = SimpleNamespace(_recent_pair_closes={"ADA/USDT": time.monotonic()})
    _clear_recent_pair_close(engine, "ADA/USDT")
    assert "ADA/USDT" not in engine._recent_pair_closes
    monkeypatch.setattr(config, "TRADING_MODE", "live", raising=False)
    engine = SimpleNamespace(
        mode="live",
        open_positions=[],
        _exchange_ready=True,
        _last_wallet_inventory={"untracked_assets": [{"pair": "OPEN/USDT"}]},
    )
    risk = SimpleNamespace(state=SimpleNamespace(open_positions=0))
    with patch(
        "core.recovery.position_recovery.sync_wallet_exposure_to_engine",
        return_value={"engine_open_after": 0, "synthetic_restored": 0},
    ):
        force_adopt_untracked_wallet_positions(engine, risk, cycle=5, persist=False)
    assert engine._untracked_adopt_fail_streak == 1
