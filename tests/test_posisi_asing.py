"""Long perpetual yang tidak dikenal bot tidak diadopsi, tetapi wajib diperingatkan (jarang: sekali per jam per pair)."""
import logging
import types

import pytest

import execution as ex
from core.exchange import bybit_linear_short as bls


@pytest.fixture(autouse=True)
def _jangan_tulis_data_bot(monkeypatch, tmp_path):
    """Adopsi menulis live_positions.json & status rekonsiliasi; tes tidak boleh menimpa berkas bot yang sedang jalan."""
    from core.exchange import bybit_rekonsiliasi
    from core.persistence import live_positions_persistence
    monkeypatch.setattr(bybit_rekonsiliasi, "BERKAS", tmp_path / "rekonsiliasi_status.json")
    monkeypatch.setattr(live_positions_persistence, "persist_open_positions_from_engine", lambda *a, **k: True)


def _kelas():
    return next(v for v in vars(ex).values() if isinstance(v, type) and "_adopsi_short_bursa" in vars(v))


def test_long_asing_diperingatkan_sekali_dan_tidak_diadopsi(monkeypatch, caplog):
    monkeypatch.setattr(ex, "_LONG_ASING_TS", {})
    monkeypatch.setattr(bls.BybitLinearShort, "semua_posisi", lambda self, paksa=False: {"UNI/USDT": {"side": "buy", "qty": 19.9, "avg": 7.2}})
    stub = types.SimpleNamespace(_adopsi_short_ts=0, _exchange=None, open_positions=[])
    with caplog.at_level(logging.WARNING):
        assert _kelas()._adopsi_short_bursa(stub) == 0
        stub._adopsi_short_ts = 0
        assert _kelas()._adopsi_short_bursa(stub) == 0
    assert sum("POSISI_ASING" in r.message for r in caplog.records) == 1
    assert stub.open_positions == []
