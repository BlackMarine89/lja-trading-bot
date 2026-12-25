"""Pembeli baru: modal simulasi pilihannya dihormati, dan harga kosong tidak menutup posisi."""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import config
from core.persistence import capital_accounting, paper_wallet_state as pws


@pytest.fixture
def dompet(tmp_path, monkeypatch):
    monkeypatch.setattr(pws, "_STATE_PATH", str(tmp_path / "wallet.json"))
    monkeypatch.setattr(config, "PAPER_STARTING_BALANCE_QUOTE", 1500.0)
    monkeypatch.setattr(config, "TRADING_MODE", "paper")


def test_modal_awal_tetap_setelah_disimpan_ulang(dompet, monkeypatch):
    assert pws.restore_paper_engine_balance(SimpleNamespace(open_positions=[])) == 1500
    monkeypatch.setattr(config, "PAPER_STARTING_BALANCE_QUOTE", 300.0)
    pws.save_paper_wallet_state(cash_quote=1400, realized_pnl=-100)
    assert pws.modal_awal_paper() == 1500


def test_main_tidak_memaksa_modal_10000():
    src = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    assert not re.search(r"_starting\s*=\s*10_?000", src)


@pytest.mark.parametrize("bursa", ["bybit", "binance"])
def test_laba_awal_nol(dompet, monkeypatch, tmp_path, bursa):
    monkeypatch.setattr(config, "EXCHANGE", bursa)
    acct = capital_accounting.load_capital_accounting(str(tmp_path / "tidak_ada.json"))
    assert capital_accounting.calculate_trading_pnl(1500, acct)["trading_pnl"] == 0


@pytest.mark.parametrize("arah", ["long", "short"])
@pytest.mark.parametrize("harga", [0.0, -1.0, None])
def test_harga_kosong_tidak_menutup_posisi(arah, harga):
    from execution import PaperExecutionEngine

    pos = SimpleNamespace(pair="BTC/USDT", direction=arah, entry_price=100.0, hard_stop_loss=95.0, stop_loss=95.0, take_profit=90.0)
    assert PaperExecutionEngine()._check_exit_core(pos, harga, None) == ""
