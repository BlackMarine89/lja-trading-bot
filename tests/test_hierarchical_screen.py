"""Hierarchical screening stage-1 filters."""

from __future__ import annotations

import config
from core.ops.hierarchical_screen import (
    apply_hierarchical_pre_screen,
    stage1_filter_pair,
)


def _bulk():
    return {
        "SOL/USDT": {
            "last": 150.0,
            "bid": 149.9,
            "ask": 150.1,
            "quoteVolume": 50_000_000,
            "percentage": 2.5,
        },
        "DEAD/USDT": {
            "last": 0.01,
            "bid": 0.009,
            "ask": 0.011,
            "quoteVolume": 100,
            "percentage": 0.01,
        },
    }


def test_stage1_passes_liquid_pair():
    ok, reason = stage1_filter_pair("SOL/USDT", _bulk())
    assert ok is True
    assert reason == ""


def test_stage1_rejects_low_volume():
    ok, reason = stage1_filter_pair("DEAD/USDT", _bulk())
    assert ok is False
    assert reason == "low_volume"


def test_stage1_passes_ccxt_bulk_volume_field():
    """Bulk cache from _ticker_from_ccxt stores quote vol in 'volume'."""
    bulk = {
        "BTC/USDT": {
            "last": 67000.0,
            "bid": 66999.0,
            "ask": 67001.0,
            "volume": 25_000_000,
            "percentage": 1.2,
        },
    }
    ok, reason = stage1_filter_pair("BTC/USDT", bulk)
    assert ok is True
    assert reason == ""


def test_apply_pre_screen_filters(monkeypatch):
    monkeypatch.setattr(config, "HIERARCHICAL_SCREEN_ENABLED", True)

    def _fake_load():
        return _bulk(), True

    monkeypatch.setattr(
        "core.ops.hierarchical_screen.load_bulk_ticker_map",
        _fake_load,
    )
    passed, stats = apply_hierarchical_pre_screen(["SOL/USDT", "DEAD/USDT"])
    assert passed == ["SOL/USDT"]
    assert stats.skipped == 1
