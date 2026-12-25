"""Wallet exposure sync — exchange as source of truth (no live I/O)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest


@pytest.fixture
def mock_ticker(monkeypatch):
    def _fake(pair: str):
        prices = {
            "HYPE/IDR": 800_000.0,
            "BNB/IDR": 9_000_000.0,
            "ADA/IDR": 6_000.0,
            "USDT/IDR": 16_000.0,
            "SUI/IDR": 50_000.0,
        }
        return {"last": prices.get(pair, 100_000.0), "bid": prices.get(pair, 99_000.0)}

    import data

    monkeypatch.setattr(data, "fetch_ticker", _fake)


def _eng_with_one_tracked():
    from execution import Position

    eng = MagicMock()
    eng._exchange_ready = True
    eng.open_positions = [
        Position(
            id="p_usdt",
            pair="USDT/IDR",
            direction="long",
            entry_price=15_000.0,
            qty=100.0,
            real_qty=100.0,
            stop_loss=14_000.0,
            take_profit=16_000.0,
            initial_take_profit=16_000.0,
            atr=100.0,
            opened_at=1.0,
            registered=True,
            position_type="live",
            strategy_name="TEST",
            position_source="managed_bot",
        )
    ]
    eng.fetch_all_balances = MagicMock(
        return_value={
            "HYPE": 0.19,
            "BNB": 0.01,
            "ADA": 50.0,
            "USDT": 100.0,
        }
    )
    return eng


@pytest.fixture
def live_wallet_config(monkeypatch):
    import config

    monkeypatch.setattr(config, "TRADING_MODE", "live", raising=False)
    monkeypatch.setattr(config, "EXCHANGE_RECOVERY_LIVE_ENABLED", True, raising=False)
    monkeypatch.setenv("EXCHANGE_RECOVERY_LIVE_ENABLED", "1")
    monkeypatch.setattr(config, "WALLET_RECOVERY_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "ADOPT_MANUAL_WALLET_HOLDINGS", True, raising=False)
    monkeypatch.setattr(config, "MIN_ORPHAN_NOTIONAL_QUOTE", 1.0, raising=False)
    monkeypatch.setattr(config, "MIN_POSITION_VALUE_QUOTE", 1.0, raising=False)
    monkeypatch.setattr(config, "LIGHT_RECONCILE_WALLET_ADOPT", True, raising=False)
    monkeypatch.setattr(
        "core.recovery.position_recovery._orphan_excluded_assets",
        lambda: {"IDR"},
    )


def test_sync_adopts_untracked_wallet_assets(
    monkeypatch, mock_ticker, live_wallet_config
):
    from core.recovery.position_recovery import (
        count_live_open_positions,
        sync_wallet_exposure_to_engine,
    )

    eng = _eng_with_one_tracked()
    risk = MagicMock()
    risk.state = MagicMock()
    risk.state.open_positions = 1

    monkeypatch.setattr(
        "core.execution.position_manager.is_dust",
        lambda q, p: False,
    )
    monkeypatch.setattr(
        "core.persistence.live_positions_persistence.persist_open_positions_from_engine",
        lambda *a, **k: True,
    )

    summary = sync_wallet_exposure_to_engine(
        eng,
        risk,
        persist=False,
        recovery_source="wallet_reconstruction",
    )
    assert summary["synthetic_restored"] >= 3
    assert count_live_open_positions(eng) >= 4


def test_no_duplicate_on_second_sync(monkeypatch, mock_ticker, live_wallet_config):
    from core.recovery.position_recovery import (
        count_live_open_positions,
        sync_wallet_exposure_to_engine,
    )

    eng = _eng_with_one_tracked()
    risk = MagicMock()
    risk.state = MagicMock()
    risk.state.open_positions = 1

    monkeypatch.setattr(
        "core.execution.position_manager.is_dust",
        lambda q, p: False,
    )
    monkeypatch.setattr(
        "core.persistence.live_positions_persistence.persist_open_positions_from_engine",
        lambda *a, **k: True,
    )

    sync_wallet_exposure_to_engine(eng, risk, persist=False)
    n_after_first = count_live_open_positions(eng)
    summary2 = sync_wallet_exposure_to_engine(eng, risk, persist=False)
    assert summary2["synthetic_restored"] == 0
    assert count_live_open_positions(eng) == n_after_first


def test_effective_exposure_uses_max_engine_risk(monkeypatch):
    from core.risk.exposure_governance import effective_exposure_count

    eng = MagicMock()
    eng.open_positions = [MagicMock(is_paper=False, position_type="live")] * 4
    risk = MagicMock()
    risk.state = MagicMock()
    risk.state.open_positions = 1
    assert effective_exposure_count(risk=risk, engine=eng) == 4


def test_compression_exposure_log(monkeypatch, mock_ticker, caplog):
    import logging

    from core.risk.adaptive_compression import log_compression_engine_status

    caplog.set_level(logging.INFO)
    eng = _eng_with_one_tracked()
    risk = MagicMock()
    risk.state = MagicMock()
    risk.state.open_positions = 1
    monkeypatch.setattr(
        "core.risk.adaptive_compression.peak_to_trough_drawdown_fraction",
        lambda r: 0.0,
    )
    monkeypatch.setattr(
        "core.risk.adaptive_compression.drawdown_compression_caps",
        lambda r: {"max_positions_cap": 4},
    )
    log_compression_engine_status(risk, engine=eng)
    assert any("[COMPRESSION_EXPOSURE]" in r.message for r in caplog.records)


def test_dust_assets_not_reconstructed(monkeypatch, mock_ticker, live_wallet_config):
    import config
    import core.recovery.position_recovery as pr

    monkeypatch.setattr(pr, "_tradeable_pair_set", lambda: {"SUI/USDT", "SUI/IDR"})     # tanpa daftar pasar dari bursa

    monkeypatch.setattr(config, "LIVE_WALLET_MATERIAL_MIN_USDT", 500.0, raising=False)
    monkeypatch.setattr(config, "MIN_ORPHAN_NOTIONAL_QUOTE", 500_000.0, raising=False)
    monkeypatch.setattr(config, "MIN_POSITION_VALUE_QUOTE", 500_000.0, raising=False)

    from core.recovery.position_recovery import sync_wallet_exposure_to_engine

    eng = MagicMock()
    eng._exchange_ready = True
    eng.open_positions = []
    eng.fetch_all_balances = MagicMock(return_value={"SUI": 0.001})
    risk = MagicMock()
    risk.state = MagicMock()
    risk.state.open_positions = 0

    summary = sync_wallet_exposure_to_engine(eng, risk, persist=False)
    assert summary["synthetic_restored"] == 0
    assert summary["ignored_dust"] >= 1
