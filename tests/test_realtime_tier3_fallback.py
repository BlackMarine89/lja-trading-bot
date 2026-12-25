"""Tier-3 REST fallback when public WS is down."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import config
from core.exchange.realtime_tier3_fallback import (
    effective_cache_ttl_ticker,
    effective_monitor_sleep_sec,
    public_ws_realtime_available,
    run_tier3_pre_monitor_refresh,
    set_cycle_priority_pairs,
    should_bypass_ticker_cache,
    tier3_fallback_active,
)
from core.data.api_budget import PRIORITY_HIGH


def test_tier3_inactive_when_ws_healthy(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit", raising=False)
    monkeypatch.setattr(config, "TIER3_FALLBACK_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "BYBIT_PUBLIC_WS_ENABLED", True, raising=False)
    mgr = MagicMock()
    mgr.is_running.return_value = True
    mgr.is_connected.return_value = True
    mgr.liveness_age_s.return_value = 1.0
    monkeypatch.setattr(
        "core.exchange.bybit_public_ws_manager.get_public_manager",
        lambda: mgr,
    )
    assert public_ws_realtime_available() is True
    assert tier3_fallback_active() is False
    assert effective_cache_ttl_ticker() == float(config.CACHE_TTL_TICKER_SEC)


def test_tier3_active_when_ws_disconnected(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit", raising=False)
    monkeypatch.setattr(config, "TIER3_FALLBACK_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "TIER3_FALLBACK_CACHE_TTL_TICKER_SEC", 1, raising=False)
    monkeypatch.setattr(config, "BYBIT_PUBLIC_WS_ENABLED", True, raising=False)
    mgr = MagicMock()
    mgr.is_running.return_value = True
    mgr.is_connected.return_value = False
    monkeypatch.setattr(
        "core.exchange.bybit_public_ws_manager.get_public_manager",
        lambda: mgr,
    )
    assert tier3_fallback_active() is True
    assert effective_cache_ttl_ticker() == 1.0


def test_should_bypass_ticker_cache_when_tier3(monkeypatch):
    monkeypatch.setattr(config, "TIER3_FALLBACK_ENABLED", True, raising=False)
    monkeypatch.setattr(
        "core.exchange.realtime_tier3_fallback.public_ws_realtime_available",
        lambda: False,
    )
    set_cycle_priority_pairs(["ETH/USDT"])
    assert should_bypass_ticker_cache("BTC/USDT", priority=PRIORITY_HIGH) is True
    assert should_bypass_ticker_cache("ETH/USDT", priority=99) is True
    assert should_bypass_ticker_cache("DOGE/USDT", priority=99) is False


def test_effective_monitor_sleep_tier3(monkeypatch):
    monkeypatch.setattr(config, "TIER3_FALLBACK_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "TIER3_FALLBACK_MONITOR_SLEEP_SEC", 0.5, raising=False)
    import core.exchange.realtime_tier3_fallback as mod

    monkeypatch.setattr(mod, "tier3_fallback_active", lambda: True)
    assert effective_monitor_sleep_sec(1.0, held_count=3) == 0.5
    assert effective_monitor_sleep_sec(1.0, held_count=0) == 1.0


def test_run_tier3_pre_monitor_refresh_skipped_when_ws_ok(monkeypatch):
    import core.exchange.realtime_tier3_fallback as mod

    monkeypatch.setattr(mod, "tier3_fallback_active", lambda: False)
    out = run_tier3_pre_monitor_refresh(engine=None, watchlist=["BTC/USDT"], cycle=1)
    assert out["active"] is False


def test_binance_tier3_inactive_when_public_ws_healthy(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "binance", raising=False)
    monkeypatch.setattr(config, "TIER3_FALLBACK_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "BINANCE_PUBLIC_WS_ENABLED", True, raising=False)
    mgr = MagicMock()
    mgr.is_running.return_value = True
    mgr.is_connected.return_value = True
    mgr.liveness_age_s.return_value = 0.5
    monkeypatch.setattr(
        "core.exchange.binance_public_ws_manager.get_public_manager",
        lambda: mgr,
    )
    assert public_ws_realtime_available() is True
    assert tier3_fallback_active() is False


def test_binance_tier3_active_when_public_ws_down(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "binance", raising=False)
    monkeypatch.setattr(config, "TIER3_FALLBACK_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "BINANCE_PUBLIC_WS_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "TIER3_FALLBACK_CACHE_TTL_TICKER_SEC", 1, raising=False)
    mgr = MagicMock()
    mgr.is_running.return_value = True
    mgr.is_connected.return_value = False
    monkeypatch.setattr(
        "core.exchange.binance_public_ws_manager.get_public_manager",
        lambda: mgr,
    )
    assert tier3_fallback_active() is True
    assert effective_cache_ttl_ticker() == 1.0
