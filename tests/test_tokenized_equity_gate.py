"""Tokenized US equity (bStock) live gates and classification."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import config
from core.analysis.asset_classifier import TOKENIZED_EQUITY, classify_pair
from core.analysis.discovery_profile import pair_passes_safe_discovery
from core.ops.hierarchical_screen import stage1_filter_pair
from core.risk.equity_spread_filter import effective_max_spread_frac, spread_personality_for_pair
from core.risk.tokenized_equity_gate import (
    count_open_tokenized_equity_positions,
    is_tokenized_equity_pair,
    is_us_equity_rth_open,
    tokenized_equity_entry_blocked,
)


def test_spcxb_classified_tokenized_equity():
    aci = classify_pair("SPCXB/USDT")
    assert aci.asset_class == TOKENIZED_EQUITY
    assert aci.disable_breakout is True
    assert is_tokenized_equity_pair("SPCXB/USDT") is True


def test_shib_not_tokenized_equity():
    aci = classify_pair("SHIB/USDT")
    assert aci.asset_class != TOKENIZED_EQUITY
    assert is_tokenized_equity_pair("SHIB/USDT") is False


def test_live_disabled_blocks_live_only(monkeypatch):
    monkeypatch.setattr(config, "TOKENIZED_EQUITY_LIVE_ENABLED", False, raising=False)
    monkeypatch.setattr(config, "TOKENIZED_EQUITY_US_HOURS_ENABLED", False, raising=False)
    eng = SimpleNamespace(mode="live", open_positions=[])
    blocked, reason = tokenized_equity_entry_blocked(eng, "SPCXB/USDT")
    assert blocked is True
    assert reason == "tokenized_equity_live_disabled"

    eng_paper = SimpleNamespace(mode="paper", open_positions=[])
    blocked_p, _ = tokenized_equity_entry_blocked(eng_paper, "SPCXB/USDT")
    assert blocked_p is False


def test_live_enabled_respects_max_open(monkeypatch):
    monkeypatch.setattr(config, "TOKENIZED_EQUITY_LIVE_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "TOKENIZED_EQUITY_MAX_OPEN", 1, raising=False)
    monkeypatch.setattr(config, "TOKENIZED_EQUITY_US_HOURS_ENABLED", False, raising=False)
    eng = SimpleNamespace(
        mode="live",
        open_positions=[SimpleNamespace(pair="TSLAB/USDT")],
    )
    blocked, reason = tokenized_equity_entry_blocked(eng, "SPCXB/USDT")
    assert blocked is True
    assert "tokenized_equity_max_open" in reason


def test_us_rth_weekday_open(monkeypatch):
    monkeypatch.setattr(config, "TOKENIZED_EQUITY_US_HOURS_ENABLED", True, raising=False)
    tz = ZoneInfo("America/New_York")
    # Wednesday 2026-06-17 10:00 ET
    dt = datetime(2026, 6, 17, 10, 0, tzinfo=tz)
    with patch("core.risk.tokenized_equity_gate.time.time", return_value=dt.timestamp()):
        assert is_us_equity_rth_open() is True


def test_market_hours_snapshot_has_wib_and_et(monkeypatch):
    monkeypatch.setattr(config, "TOKENIZED_EQUITY_US_RTH_START", "09:30", raising=False)
    monkeypatch.setattr(config, "TOKENIZED_EQUITY_US_RTH_END", "16:00", raising=False)
    from core.risk.tokenized_equity_gate import market_hours_snapshot

    tz = ZoneInfo("America/New_York")
    dt = datetime(2026, 6, 17, 10, 0, tzinfo=tz)
    snap = market_hours_snapshot(now=dt.timestamp())
    assert "now_et" in snap
    assert "now_wib" in snap
    assert snap["session_start_et"] == "09:30"
    assert snap["session_end_et"] == "16:00"
    assert snap["session_start_wib"]
    assert snap["rth_open"] is True


def test_market_hours_weekend_closed(monkeypatch):
    from core.risk.tokenized_equity_gate import market_hours_snapshot

    # Sat 2024-01-06 noon ET
    snap = market_hours_snapshot(now=1704555600.0)
    assert snap["is_weekend"] is True
    assert snap["rth_open"] is False

    monkeypatch.setattr(config, "TOKENIZED_EQUITY_US_HOURS_ENABLED", True, raising=False)
    tz = ZoneInfo("America/New_York")
    # Saturday 2026-06-20 10:00 ET
    dt = datetime(2026, 6, 20, 10, 0, tzinfo=tz)
    with patch("core.risk.tokenized_equity_gate.time.time", return_value=dt.timestamp()):
        assert is_us_equity_rth_open() is False


def test_count_open_tokenized_positions():
    eng = SimpleNamespace(
        open_positions=[
            SimpleNamespace(pair="SPCXB/USDT"),
            SimpleNamespace(pair="BTC/USDT"),
        ]
    )
    assert count_open_tokenized_equity_positions(eng) == 1


def test_tokenized_equity_tighter_spread_personality():
    assert spread_personality_for_pair("SPCXB/USDT") == "TOKENIZED_EQUITY"
    lim = effective_max_spread_frac("SPCXB/USDT", equity_quote=2_000)
    assert lim <= 0.0036


def test_discovery_blocks_thin_bstock_volume(monkeypatch):
    monkeypatch.setattr(config, "AGGRESSIVE_DISCOVERY_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "TOKENIZED_EQUITY_MIN_VOLUME_QUOTE", 500_000, raising=False)
    ok, reason = pair_passes_safe_discovery(
        "NVDAB/USDT", volume_quote=100_000, spread_frac=0.001
    )
    assert ok is False
    assert reason == "tokenized_equity_low_volume"


def test_hierarchical_screen_bstock_min_volume(monkeypatch):
    monkeypatch.setattr(config, "TOKENIZED_EQUITY_MIN_VOLUME_QUOTE", 500_000, raising=False)
    bulk = {
        "NVDAB/USDT": {
            "last": 200.0,
            "bid": 199.9,
            "ask": 200.1,
            "quoteVolume": 100_000,
            "percentage": 1.0,
        }
    }
    ok, reason = stage1_filter_pair("NVDAB/USDT", bulk)
    assert ok is False
    assert reason == "low_volume"
