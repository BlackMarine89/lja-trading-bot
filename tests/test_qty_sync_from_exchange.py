"""Exchange qty sync for tracked live positions."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import config
from core.execution.live_exchange_reconciliation import (
    sync_tracked_position_qty_from_exchange,
    sync_tracked_qty_from_flat_balances,
)


def test_sync_updates_small_qty_drift():
    pos = SimpleNamespace(
        pair="HBAR/USDT",
        qty=82.5,
        real_qty=82.5,
        position_type="live",
    )
    eng = MagicMock()
    eng.open_positions = [pos]
    material = [{"pair": "HBAR/USDT", "qty": 82.4175}]

    with patch(
        "core.persistence.live_positions_persistence.persist_open_positions_from_engine"
    ) as mock_persist:
        n = sync_tracked_position_qty_from_exchange(
            eng, material, persist=True
        )

    assert n == 1
    assert pos.qty == 82.4175
    assert pos.real_qty == 82.4175
    mock_persist.assert_called_once()


def test_sync_skips_large_relative_drift():
    pos = SimpleNamespace(
        pair="HBAR/USDT",
        qty=50.0,
        real_qty=50.0,
        position_type="live",
    )
    eng = MagicMock()
    eng.open_positions = [pos]
    n = sync_tracked_position_qty_from_exchange(
        eng, [{"pair": "HBAR/USDT", "qty": 82.4175}], persist=False
    )
    assert n == 0
    assert pos.qty == 50.0


def test_flat_balance_sync_pulls_down_ltc_style_drift():
    pos = SimpleNamespace(
        pair="LTC/USDT",
        qty=0.46521,
        real_qty=0.46521,
        position_type="live",
    )
    eng = MagicMock()
    eng.open_positions = [pos]
    n = sync_tracked_qty_from_flat_balances(
        eng, {"LTC": 0.46474678}, persist=False
    )
    assert n == 1
    assert pos.qty == 0.46474678
    assert pos.real_qty == 0.46474678
