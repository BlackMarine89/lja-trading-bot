"""Keputusan keluar yang benar-benar dipakai bot (`_check_exit`), termasuk masa tenang setelah restart.

Masa tenang menahan exit biasa supaya data lama tidak menutup posisi. Yang TIDAK boleh ditahan: stop, stop darurat,
perintah tutup dari pengguna, dan kunci untung.
"""
from __future__ import annotations

import time

import pytest

from core.strategy import pembatal_tesis
from execution import PaperExecutionEngine, Position


@pytest.fixture(autouse=True)
def _tanpa_jaringan(monkeypatch):
    monkeypatch.setattr(pembatal_tesis, "periksa", lambda *a, **k: "")


@pytest.fixture
def mesin():
    return PaperExecutionEngine.__new__(PaperExecutionEngine)


def _posisi(arah, *, stop=True, pulih=True):
    s = 1 if arah == "long" else -1
    p = Position(id="t", pair="BTC/USDT", direction=arah, entry_price=100.0, qty=1.0, real_qty=1.0,
                 stop_loss=100.0 - 5 * s if stop else 0.0, take_profit=100.0 + 10 * s, atr=1.0)
    p.opened_at = time.time() - 7200
    if pulih:
        p.recovered = True
        p.safe_mode = True
        p.recovery_grace_until = time.time() + 300
    return p


def _harga(arah, untung_pct):
    return 100.0 + untung_pct if arah == "long" else 100.0 - untung_pct


def _cek(mesin, p, untung_pct):
    p.peak_profit_pct = max(float(p.peak_profit_pct or 0), untung_pct / 100)
    return mesin._check_exit(p, _harga(p.direction, untung_pct))


ARAH = pytest.mark.parametrize("arah", ["long", "short"])
PULIH = pytest.mark.parametrize("pulih", [False, True])


@ARAH
@PULIH
def test_stop_loss_selalu_menutup(mesin, arah, pulih):
    assert _cek(mesin, _posisi(arah, pulih=pulih), -5.1) == "HARD STOP LOSS"


@ARAH
@PULIH
def test_posisi_tanpa_stop_punya_batas_rugi(mesin, arah, pulih):
    p = _posisi(arah, stop=False, pulih=pulih)
    assert _cek(mesin, p, -14.0) == ""
    assert _cek(mesin, p, -15.1) == "STOP_DARURAT_TANPA_SL"


@ARAH
@PULIH
def test_perintah_tutup_pengguna_tidak_hilang(mesin, arah, pulih):
    mesin._owner_close = {"BTC/USDT"}
    assert _cek(mesin, _posisi(arah, pulih=pulih), 0.2) == "OWNER_CLOSE"


@ARAH
@PULIH
def test_untung_yang_berbalik_dikunci(mesin, arah, pulih):
    p = _posisi(arah, pulih=pulih)
    _cek(mesin, p, 6.0)
    assert _cek(mesin, p, 1.0) in ("PROFIT LOCK TRAILING", "PROFIT FLOOR STOP")


@ARAH
def test_penjualan_bertahap_yang_ditahan_diulang_setelah_masa_tenang(mesin, arah):
    p = _posisi(arah)
    assert _cek(mesin, p, 4.0) == ""
    assert p.tangga == 0
    p.recovery_grace_until = time.time() - 1
    p.market_revalidated = True
    assert _cek(mesin, p, 4.0).startswith("TANGGA_PARTIAL_EXIT")
    assert p.tangga == 1


@ARAH
def test_galat_kode_tidak_menghapus_batas_rugi(mesin, arah, monkeypatch):
    import execution
    monkeypatch.setattr(execution, "tangga_keluar", lambda *a: 1 / 0)
    assert _cek(mesin, _posisi(arah), -5.1) == "HARD STOP LOSS"
    assert _cek(mesin, _posisi(arah, stop=False), -15.1) == "STOP_DARURAT_TANPA_SL"


@ARAH
@pytest.mark.parametrize("harga", [0, None])
@pytest.mark.parametrize("galat", [False, True])
@pytest.mark.parametrize("stop", [True, False])
def test_harga_kosong_tidak_menutup(mesin, arah, harga, stop, galat, monkeypatch):
    if galat:
        import execution
        monkeypatch.setattr(execution, "tangga_keluar", lambda *a: 1 / 0)
    assert mesin._check_exit(_posisi(arah, stop=stop), harga) == ""
