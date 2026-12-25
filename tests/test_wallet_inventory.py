"""Wallet inventory audit + orphan reconstruction (no live exchange I/O)."""

from __future__ import annotations

from unittest.mock import MagicMock

import config
import pytest


def _pair(base: str) -> str:
    q = str(getattr(config, "QUOTE_ASSET", "USDT") or "USDT").upper()
    return f"{base}/{q}"


@pytest.fixture
def mock_ticker(monkeypatch):
    def _fake(pair: str):
        return {"last": 100_000.0, "bid": 99_000.0}

    import data

    monkeypatch.setattr(data, "fetch_ticker", _fake)


def test_wallet_inventory_detects_untracked(mock_ticker):
    from core.recovery.position_recovery import wallet_inventory_audit

    pair = _pair("SUI")
    eng = MagicMock()
    eng.open_positions = []
    prices = {pair: 50.0 if config.QUOTE_ASSET == "USDT" else 50_000.0}
    bal = {"SUI": 5.0}
    inv = wallet_inventory_audit(eng, bal, prices, persisted_rows=[])
    pairs = [x["pair"] for x in inv["untracked_assets"]]
    assert pair in pairs


def test_registry_divergence_when_json_has_pair_but_engine_not(mock_ticker):
    from core.recovery.position_recovery import wallet_inventory_audit

    pair = _pair("SUI")
    eng = MagicMock()
    eng.open_positions = []
    prices = {pair: 40.0 if config.QUOTE_ASSET == "USDT" else 40_000.0}
    bal = {"SUI": 2.0}
    persisted = [
        {
            "id": "x1",
            "pair": pair,
            "qty": 2.0,
            "entry_price": 38.0 if config.QUOTE_ASSET == "USDT" else 38_000.0,
            "mode": "live",
        }
    ]
    inv = wallet_inventory_audit(eng, bal, prices, persisted_rows=persisted)
    assert len(inv["registry_divergences"]) >= 1


def test_orphan_dust_filtered(mock_ticker, monkeypatch):
    monkeypatch.setattr(config, "MIN_ORPHAN_NOTIONAL_QUOTE", 500_000.0, raising=False)
    monkeypatch.setattr(config, "MIN_POSITION_VALUE_QUOTE", 500_000.0, raising=False)

    from core.recovery.position_recovery import wallet_inventory_audit

    pair = _pair("SUI")
    eng = MagicMock()
    eng.open_positions = []
    prices = {pair: 1.0}
    bal = {"SUI": 1.0}
    inv = wallet_inventory_audit(eng, bal, prices, persisted_rows=[])
    assert inv["untracked_assets"] == []


def test_resolve_entry_prefers_backup_row(mock_ticker):
    from core.recovery.position_recovery import _resolve_orphan_entry

    pair = _pair("SUI")
    entry = 42.0 if config.QUOTE_ASSET == "USDT" else 42_000.0
    mark = 50.0 if config.QUOTE_ASSET == "USDT" else 50_000.0
    backup = [
        {
            "pair": pair,
            "qty": 3.0,
            "entry_price": entry,
            "snapshot_version": 2,
            "position_source": "managed_bot",
        }
    ]
    ep, conf, tag = _resolve_orphan_entry(pair, 3.0, mark, backup)
    assert ep == entry
    assert tag == "live_positions_backup"
    assert conf >= 0.75


def test_reconstruct_registers_position(monkeypatch, mock_ticker):
    monkeypatch.setattr(
        "core.recovery.position_recovery._orphan_excluded_assets",
        lambda: set(),
    )
    monkeypatch.setattr(config, "ADOPT_MANUAL_WALLET_HOLDINGS", True, raising=False)
    monkeypatch.setattr(config, "MIN_ORPHAN_NOTIONAL_QUOTE", 1.0, raising=False)
    monkeypatch.setattr(config, "MIN_POSITION_VALUE_QUOTE", 1.0, raising=False)

    from core.recovery.position_recovery import reconstruct_positions_from_exchange_wallet

    class _Eng:
        open_positions: list = []
        _exchange = None
        _exchange_ready = False

    eng = _Eng()
    risk = MagicMock()
    risk.state = MagicMock()
    risk.state.open_positions = 0
    prices: dict = {}
    bal = {"SUI": 2.0}
    monkeypatch.setattr("core.risk.risk.effective_max_open_positions", lambda: 10)
    monkeypatch.setattr(
        "core.execution.position_manager.is_dust",
        lambda q, p: False,
    )
    monkeypatch.setattr(
        "core.recovery.position_recovery.wallet_adopt_allowed",
        lambda *a, **k: (True, ""),
    )

    rows = reconstruct_positions_from_exchange_wallet(
        eng,
        risk,
        bal,
        prices,
        backup_rows=[],
        recovery_source="wallet_inventory_audit",
    )
    assert len(rows) == 1
    assert len(eng.open_positions) == 1
    assert risk.state.open_positions == 1


def test_reconstruct_preserves_opened_at_from_backup(monkeypatch, mock_ticker):
    import time

    monkeypatch.setattr(
        "core.recovery.position_recovery._orphan_excluded_assets",
        lambda: set(),
    )
    monkeypatch.setattr(config, "ADOPT_MANUAL_WALLET_HOLDINGS", True, raising=False)
    monkeypatch.setattr(config, "MIN_ORPHAN_NOTIONAL_QUOTE", 1.0, raising=False)
    monkeypatch.setattr(config, "MIN_POSITION_VALUE_QUOTE", 1.0, raising=False)

    from core.recovery.position_recovery import reconstruct_positions_from_exchange_wallet

    class _Eng:
        open_positions: list = []
        _exchange = None
        _exchange_ready = False

    eng = _Eng()
    risk = MagicMock()
    risk.state = MagicMock()
    risk.state.open_positions = 0
    pair = _pair("SUI")
    prices: dict = {}
    bal = {"SUI": 2.0}
    opened_old = time.time() - 7200
    backup = [
        {
            "id": "pos_sui_old",
            "pair": pair,
            "qty": 2.0,
            "entry_price": 40.0,
            "opened_at": opened_old,
            "mode": "live",
        }
    ]
    monkeypatch.setattr("core.risk.risk.effective_max_open_positions", lambda: 10)
    monkeypatch.setattr(
        "core.execution.position_manager.is_dust",
        lambda q, p: False,
    )
    monkeypatch.setattr(
        "core.recovery.position_recovery.wallet_adopt_allowed",
        lambda *a, **k: (True, ""),
    )

    rows = reconstruct_positions_from_exchange_wallet(
        eng,
        risk,
        bal,
        prices,
        backup_rows=backup,
        recovery_source="wallet_inventory_audit",
    )
    assert len(rows) == 1
    assert rows[0]["opened_at"] == opened_old
    assert eng.open_positions[0].opened_at == opened_old
    assert eng.open_positions[0].id == "pos_sui_old"


def test_reconstruct_adopts_with_sell_only_open_orders(monkeypatch, mock_ticker):
    monkeypatch.setattr(
        "core.recovery.position_recovery._orphan_excluded_assets",
        lambda: set(),
    )
    monkeypatch.setattr(config, "ADOPT_MANUAL_WALLET_HOLDINGS", True, raising=False)
    monkeypatch.setattr(config, "MIN_ORPHAN_NOTIONAL_QUOTE", 1.0, raising=False)
    monkeypatch.setattr(config, "MIN_POSITION_VALUE_QUOTE", 1.0, raising=False)

    from core.recovery.position_recovery import reconstruct_positions_from_exchange_wallet

    class _Ex:
        def fetch_open_orders(self, _symbol):
            return [{"side": "sell", "type": "limit", "status": "open"}]

    class _Eng:
        open_positions: list = []
        _exchange = _Ex()
        _exchange_ready = True

    eng = _Eng()
    risk = MagicMock()
    risk.state = MagicMock()
    risk.state.open_positions = 0
    pair = _pair("ONDO")
    prices = {pair: 0.35}
    bal = {"ONDO": 100.0}
    monkeypatch.setattr("core.risk.risk.effective_max_open_positions", lambda: 20)
    monkeypatch.setattr(
        "core.execution.position_manager.is_dust",
        lambda q, p: False,
    )
    monkeypatch.setattr(
        "core.recovery.position_recovery.wallet_adopt_allowed",
        lambda *a, **k: (True, "ok"),
    )

    rows = reconstruct_positions_from_exchange_wallet(
        eng,
        risk,
        bal,
        prices,
        backup_rows=[],
        recovery_source="wallet_inventory_audit",
    )
    assert len(rows) == 1
    assert len(eng.open_positions) == 1


def test_reconstruct_skips_pending_buy_open_orders(monkeypatch, mock_ticker):
    monkeypatch.setattr(
        "core.recovery.position_recovery._orphan_excluded_assets",
        lambda: set(),
    )
    monkeypatch.setattr(config, "ADOPT_MANUAL_WALLET_HOLDINGS", True, raising=False)
    monkeypatch.setattr(config, "MIN_ORPHAN_NOTIONAL_QUOTE", 1.0, raising=False)
    monkeypatch.setattr(config, "MIN_POSITION_VALUE_QUOTE", 1.0, raising=False)

    from core.recovery.position_recovery import reconstruct_positions_from_exchange_wallet

    class _Ex:
        def fetch_open_orders(self, _symbol):
            return [{"side": "buy", "type": "limit", "status": "open"}]

    class _Eng:
        open_positions: list = []
        _exchange = _Ex()
        _exchange_ready = True

    eng = _Eng()
    risk = MagicMock()
    risk.state = MagicMock()
    risk.state.open_positions = 0
    pair = _pair("ONDO")
    prices = {pair: 0.35}
    bal = {"ONDO": 100.0}
    monkeypatch.setattr(
        "core.recovery.position_recovery.wallet_adopt_allowed",
        lambda *a, **k: (True, "ok"),
    )
    monkeypatch.setattr(
        "exchange_executor.canonical_execution_pair",
        lambda p: p,
    )

    rows = reconstruct_positions_from_exchange_wallet(
        eng,
        risk,
        bal,
        prices,
        backup_rows=[],
        recovery_source="wallet_inventory_audit",
    )
    assert rows == []
    assert eng.open_positions == []


def test_checksum_roundtrip(tmp_path, monkeypatch):
    import core.persistence.live_positions_persistence as lp

    p = str(tmp_path / "live_positions.json")
    rows = [
        {
            "id": "t1",
            "pair": _pair("BTC"),
            "entry_price": 1.0,
            "qty": 1.0,
            "mode": "live",
        }
    ]
    ok = lp.atomic_write_live_positions(rows, path=p)
    assert ok
    assert lp.verify_live_positions_checksum(p)
    loaded, tag = lp.load_live_positions_json_with_fallback(p)
    assert tag == "primary_ok"
    assert len(loaded) == 1
