"""Boot API grace and weight-aware budget tests."""

from __future__ import annotations

import time
from unittest.mock import MagicMock

import pytest

from core.data import api_budget
from core.data.api_budget import PRIORITY_LOW, endpoint_weight
from core.ops import boot_api_grace as bag


@pytest.fixture(autouse=True)
def _reset_boot_ts():
    bag._BOOT_TS = 0.0
    api_budget._REQUEST_TIMES.clear()
    api_budget._REQUEST_WEIGHTS.clear()
    yield
    bag._BOOT_TS = 0.0
    api_budget._REQUEST_TIMES.clear()
    api_budget._REQUEST_WEIGHTS.clear()


def test_defer_scan_during_warmup(monkeypatch):
    monkeypatch.setattr("config.BOOT_SCAN_DEFER_DURING_WARMUP", True)
    eng = MagicMock()
    eng._warmup_until = time.time() + 60
    bag.mark_boot_started(engine=eng)
    assert bag.should_defer_market_scan(eng) is True


def test_no_defer_after_warmup(monkeypatch):
    monkeypatch.setattr("config.BOOT_SCAN_DEFER_DURING_WARMUP", True)
    eng = MagicMock()
    eng._warmup_until = time.time() - 1
    bag.mark_boot_started(engine=eng)
    assert bag.should_defer_market_scan(eng) is False


def test_grace_caps_stage2(monkeypatch):
    monkeypatch.setattr("config.BOOT_SCAN_STAGE2_CAP", 6)
    bag.mark_boot_started(ts=time.time())
    assert bag.effective_stage2_cap(30) == 6
    bag._BOOT_TS = time.time() - 9999
    assert bag.effective_stage2_cap(30) == 30


def test_position_plane_throttled_by_interval(monkeypatch):
    monkeypatch.setattr("config.POSITION_PLANE_INTERVAL_S", 45)
    eng = MagicMock()
    eng._last_position_plane_ts = time.time()
    assert bag.should_throttle_position_plane(eng) is True


def test_weight_budget_blocks_heavy_endpoint(monkeypatch):
    monkeypatch.setattr("config.API_BUDGET_WEIGHT_PER_MINUTE", 50)
    monkeypatch.setattr("config.API_BUDGET_PER_MINUTE", 5000)
    assert endpoint_weight("ticker_all") == 40
    api_budget.record_request("ticker_all", PRIORITY_LOW)
    assert api_budget.can_request(PRIORITY_LOW, "ticker_all") is False
    assert api_budget.weight_used_last_minute() == 40
