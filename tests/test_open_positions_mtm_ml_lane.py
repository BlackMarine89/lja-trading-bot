"""Dashboard MTM rows expose ML lane metadata for open-positions UI."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from core.persistence.open_positions_mtm import compute_unrealized_open_positions


def _pos(**kwargs):
    base = dict(
        pair="BTC/USDT",
        qty=0.01,
        entry_price=100000.0,
        direction="long",
        opened_at=1_700_000_000.0,
        stop_loss=95000.0,
        take_profit=110000.0,
        trailing_active=False,
        trailing_stop=0.0,
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


def test_mtm_row_flags_full_ml_lane():
    engine = SimpleNamespace(
        open_positions=[_pos(experiment_arm="FULL_ML", strategy_name="FULL_ML")],
        current_btc_bias="neutral",
    )
    tick = {"last": 101000.0, "high": 101500.0, "low": 100500.0}

    with patch("data.fetch_ticker", return_value=tick):
        rows, _ = compute_unrealized_open_positions(engine)

    assert len(rows) == 1
    row = rows[0]
    assert row["ml_lane"] is True
    assert row["experiment_arm"] == "FULL_ML"
    assert row["strategy_name"] == "FULL_ML"


def test_mtm_row_standard_lane_not_ml():
    engine = SimpleNamespace(
        open_positions=[_pos(strategy_name="TREND_FOLLOW", experiment_arm="")],
        current_btc_bias="neutral",
    )
    tick = {"last": 101000.0, "high": 101500.0, "low": 100500.0}

    with patch("data.fetch_ticker", return_value=tick):
        rows, _ = compute_unrealized_open_positions(engine)

    assert len(rows) == 1
    assert rows[0]["ml_lane"] is False
    assert rows[0]["strategy_name"] == "TREND_FOLLOW"
