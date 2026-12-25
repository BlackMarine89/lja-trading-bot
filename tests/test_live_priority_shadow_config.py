"""Live-priority shadow tuning — Bybit live defaults."""

from __future__ import annotations

import importlib

import pytest


def _reload_config(monkeypatch, *, exchange: str, mode: str):
    monkeypatch.setenv("EXCHANGE", exchange)
    monkeypatch.setenv("TRADING_MODE", mode)
    import dotenv

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: True)
    import config

    return importlib.reload(config)


def test_bybit_live_enables_live_priority_shadow(monkeypatch):
    cfg = _reload_config(monkeypatch, exchange="bybit", mode="live")
    assert cfg._LIVE_PRIORITY_SHADOW is True
    assert cfg.SHADOW_LAB_BUDGET_S == 0.10
    assert cfg.SHADOW_ORCH_BUDGET_S == 0.50
    assert cfg.SHADOW_LAB_ADAPTIVE_BUDGET_ENABLED is False
    assert cfg.SHADOW_ML_MAX_CYCLE_MS == 50.0
    assert cfg.SHADOW_LAB_LIFECYCLE_EVERY_N == 4
    assert cfg.PAIR_REFRESH_CYCLES == 45
    assert cfg.SCANNER_STAGE2_MAX_DEEP == 20
    assert cfg.SHADOW_SKIP_LIVE_PROVEN_PAIRS is True
    assert cfg.SHADOW_LAB_DEQUEUE_RESERVE_S == 0.05


def test_bybit_paper_keeps_full_shadow(monkeypatch):
    cfg = _reload_config(monkeypatch, exchange="bybit", mode="paper")
    assert cfg._LIVE_PRIORITY_SHADOW is False
    assert cfg.SHADOW_LAB_BUDGET_S == 0.90
    assert cfg.PAIR_REFRESH_CYCLES == 30
