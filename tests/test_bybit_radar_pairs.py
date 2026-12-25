"""Tests for Bybit-only winner radar (separate screening track)."""

from __future__ import annotations

import config
from core.intelligence import bybit_radar_pairs as radar


def test_default_radar_uses_winner_list(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "BYBIT_RADAR_ENABLED", True)
    monkeypatch.setattr(config, "BYBIT_RADAR_LEGACY_LIST", False)
    monkeypatch.setattr(config, "BYBIT_ONLY_WINNER_SCREEN_ENABLED", True)
    monkeypatch.setattr(config, "BYBIT_ONLY_WINNER_PAIRS_RAW", "HYPE/USDT,VVV/USDT")
    pairs = radar.list_radar_pairs()
    assert "HYPE/USDT" in pairs
    assert "VVV/USDT" in pairs
    assert "PEPE/USDT" not in pairs


def test_legacy_radar_from_env(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "BYBIT_RADAR_ENABLED", True)
    monkeypatch.setattr(config, "BYBIT_RADAR_LEGACY_LIST", True)
    monkeypatch.setattr(config, "BYBIT_RADAR_PAIRS_RAW", "HYPE/USDT, MNT/USDT, FOO/USDT")
    pairs = radar.list_radar_pairs()
    assert pairs[:2] == ["HYPE/USDT", "MNT/USDT"]
    assert "FOO/USDT" in pairs


def test_pin_radar_keeps_hype_when_watchlist_full(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "BYBIT_RADAR_ENABLED", True)
    monkeypatch.setattr(config, "BYBIT_ONLY_WINNER_SCREEN_ENABLED", True)
    monkeypatch.setattr(
        config,
        "BYBIT_ONLY_WINNER_PAIRS_RAW",
        "HYPE/USDT,VVV/USDT,MNT/USDT",
    )
    full = [f"ALT{i}/USDT" for i in range(20)]
    out = radar.pin_radar_on_watchlist(full, watch_n=10)
    assert out[:3] == ["HYPE/USDT", "VVV/USDT", "MNT/USDT"]
    assert "HYPE/USDT" in out
    assert "VVV/USDT" in out
    assert "MNT/USDT" in out


def test_radar_disabled_off_exchange(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "binance")
    monkeypatch.setattr(config, "BYBIT_RADAR_ENABLED", True)
    assert radar.list_radar_pairs() == []


def test_merge_radar_into_protected(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "BYBIT_RADAR_ENABLED", True)
    monkeypatch.setattr(config, "BYBIT_ONLY_WINNER_SCREEN_ENABLED", True)
    monkeypatch.setattr(config, "BYBIT_ONLY_WINNER_PAIRS_RAW", "HYPE/USDT")
    merged = radar.merge_radar_into_protected(["BTC/USDT"])
    assert "BTC/USDT" in merged
    assert "HYPE/USDT" in merged


def test_merge_radar_for_monitor_eval(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "BYBIT_RADAR_ENABLED", True)
    monkeypatch.setattr(config, "BYBIT_ONLY_WINNER_SCREEN_ENABLED", True)
    monkeypatch.setattr(config, "ADAPTIVE_FOCUS_RADAR_ALWAYS_EVAL", True)
    monkeypatch.setattr(
        config,
        "BYBIT_ONLY_WINNER_PAIRS_RAW",
        "HYPE/USDT,MNT/USDT",
    )
    out = radar.merge_radar_for_monitor_eval(["SOL/USDT"])
    assert out[0] == "SOL/USDT"
    assert "MNT/USDT" in out
    assert "HYPE/USDT" in out


def test_merge_radar_for_monitor_eval_disabled(monkeypatch):
    monkeypatch.setattr(config, "ADAPTIVE_FOCUS_RADAR_ALWAYS_EVAL", False)
    out = radar.merge_radar_for_monitor_eval(["SOL/USDT"])
    assert out == ["SOL/USDT"]
