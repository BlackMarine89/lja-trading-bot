"""Aggressive discovery / safe selection profile."""

from __future__ import annotations

import config
from core.analysis.asset_classifier import classify_pair
from core.analysis.discovery_profile import (
    discovery_aggressive_enabled,
    effective_watchlist_size,
    pair_passes_safe_discovery,
    scanner_int,
)


def test_watchlist_decoupled_from_target_plus_two(monkeypatch):
    monkeypatch.setattr(config, "AGGRESSIVE_DISCOVERY_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "SCANNER_WATCHLIST_MAX", 80, raising=False)
    monkeypatch.setattr(config, "DISCOVERY_WATCHLIST_HEADROOM", 68, raising=False)
    monkeypatch.setattr(config, "DISCOVERY_WATCHLIST_MIN", 55, raising=False)
    assert effective_watchlist_size(target_open_positions=12) == 80


def test_legacy_watchlist_cap_when_discovery_off(monkeypatch):
    monkeypatch.setattr(config, "AGGRESSIVE_DISCOVERY_ENABLED", False, raising=False)
    monkeypatch.setattr(config, "SCANNER_WATCHLIST_MAX", 50, raising=False)
    assert effective_watchlist_size(target_open_positions=12) == 14


def test_scanner_boost_when_discovery_on(monkeypatch):
    monkeypatch.setattr(config, "AGGRESSIVE_DISCOVERY_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "SCANNER_STAGE1_TOP_N", 80, raising=False)
    monkeypatch.setattr(config, "DISCOVERY_SCANNER_STAGE1_TOP_N", 110, raising=False)
    assert scanner_int("SCANNER_STAGE1_TOP_N", 80) == 110


def test_safe_discovery_blocks_low_volume(monkeypatch):
    monkeypatch.setattr(config, "AGGRESSIVE_DISCOVERY_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "SAFE_DISCOVERY_MIN_VOLUME_QUOTE", 50_000, raising=False)
    ok, reason = pair_passes_safe_discovery(
        "AAPLX/USDT", volume_quote=30_000, spread_frac=0.002
    )
    assert ok is False
    assert reason == "tokenized_equity_low_volume"


def test_safe_discovery_allows_liquid_tight_spread(monkeypatch):
    monkeypatch.setattr(config, "AGGRESSIVE_DISCOVERY_ENABLED", True, raising=False)
    ok, _ = pair_passes_safe_discovery(
        "NEAR/USDT", volume_quote=500_000, spread_frac=0.0015
    )
    assert ok is True


def test_aaplx_classified_tokenized_equity():
    aci = classify_pair("AAPLX/USDT")
    assert aci.asset_class == "tokenized_equity"


def test_expand_watchlist_pads_from_stage1(monkeypatch):
    monkeypatch.setattr(config, "AGGRESSIVE_DISCOVERY_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "DISCOVERY_WATCHLIST_PAD_STAGE1", True, raising=False)
    from core.analysis.discovery_profile import expand_watchlist_for_screening

    wl, meta = expand_watchlist_for_screening(
        ["BTC/USDT", "ETH/USDT"],
        ranked_rows=[{"pair": "SOL/USDT", "market_score": 4.0}],
        deep_rows=[{"pair": "INJ/USDT", "market_score": 3.5}],
        stage1_shortlist=[
            "BTC/USDT",
            "ETH/USDT",
            "SOL/USDT",
            "INJ/USDT",
            "XRP/USDT",
            "ADA/USDT",
        ],
        watch_n=6,
    )
    assert len(wl) == 6
    assert meta["padded"] is True
    assert "XRP/USDT" in wl


def test_pair_refresh_cycles_faster_when_aggressive(monkeypatch):
    monkeypatch.setattr(config, "AGGRESSIVE_DISCOVERY_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "DISCOVERY_PAIR_REFRESH_CYCLES", 18, raising=False)
    from core.analysis.discovery_profile import pair_refresh_cycles

    assert pair_refresh_cycles() == 18
