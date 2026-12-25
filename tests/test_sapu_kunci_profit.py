"""
Tes simulasi kunci-profit.

Yang dijaga di sini adalah sifat-sifat yang kalau rusak menghasilkan
rekomendasi yang terlihat masuk akal tapi salah arah — dan rekomendasi
itu nantinya dipakai menyetel stop uang sungguhan.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parent.parent / "scripts" / "sapu_kunci_profit.py"
_spec = importlib.util.spec_from_file_location("sapu_kunci_profit", _SRC)
S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(S)          # type: ignore[union-attr]

HZ = 86400


def _c(ts, hi, lo, close=None):
    return {"ts": ts, "high": hi, "low": lo, "open": lo,
            "close": close if close is not None else hi}


# ── inti: kunci benar-benar menahan give-back ────────────────────────
def test_kunci_menahan_pembalikan():
    """
    Naik ke +4%, lalu jatuh. Tanpa kunci -> kena stop -3%.
    Dengan pemicu +4% & frac 0.5 -> keluar di +2%.
    Ini persis pola 28 Sep: naik lalu diserahkan kembali.
    """
    lilin = [_c(100, 104.5, 100), _c(1000, 101, 95, close=96)]
    tanpa, st1 = S.jalankan(lilin, 100, 100.0, HZ, 3.0, None, 0.5)
    dengan, st2 = S.jalankan(lilin, 100, 100.0, HZ, 3.0, 4.0, 0.5)
    assert tanpa == pytest.approx(-3.0), f"tanpa kunci harus kena stop, dapat {tanpa}"
    assert dengan == pytest.approx(2.0), f"kunci harus keluar di +2%, dapat {dengan}"
    assert dengan > tanpa


def test_kunci_impas_saat_frac_nol():
    lilin = [_c(100, 104.5, 100), _c(1000, 101, 95, close=96)]
    r, _ = S.jalankan(lilin, 100, 100.0, HZ, 3.0, 4.0, 0.0)
    assert r == pytest.approx(0.0)


def test_pemicu_tak_tersentuh_sama_dengan_tanpa_kunci():
    """Kalau harga tak pernah mencapai pemicu, hasilnya harus identik."""
    lilin = [_c(100, 101, 99), _c(1000, 101, 95, close=96)]
    a, _ = S.jalankan(lilin, 100, 100.0, HZ, 3.0, None, 0.5)
    b, _ = S.jalankan(lilin, 100, 100.0, HZ, 3.0, 8.0, 0.5)
    assert a == b


# ── biaya kunci: ia MEMOTONG pemenang ────────────────────────────────
def test_kunci_memotong_pemenang_di_tren_kuat():
    """
    Jujur soal harganya: di tren yang terus naik, kunci mengeluarkan
    posisi lebih awal. Kalau tes ini gagal, simulasinya terlalu optimistis
    dan akan merekomendasikan kunci terlalu agresif.
    """
    lilin = [_c(100, 105, 100), _c(1000, 104, 101.5), _c(2000, 120, 118, close=119)]
    tanpa, _ = S.jalankan(lilin, 100, 100.0, HZ, 3.0, None, 0.5)
    dengan, _ = S.jalankan(lilin, 100, 100.0, HZ, 3.0, 4.0, 0.5)
    assert tanpa > dengan, (
        "Di tren kuat, tanpa-kunci harus mengalahkan kunci. Simulasi yang "
        "tidak menunjukkan biaya ini akan menyesatkan."
    )


# ── kejujuran granularitas ───────────────────────────────────────────
def test_pemicu_dan_stop_satu_lilin_ambigu():
    """Urutan tak diketahui -> dibuang, bukan ditebak."""
    lilin = [_c(100, 105, 96)]
    r, st = S.jalankan(lilin, 100, 100.0, HZ, 3.0, 4.0, 0.5)
    assert st == "ambigu" and r is None


def test_stop_biasa_tanpa_pemicu_tidak_ambigu():
    lilin = [_c(100, 101, 96)]
    r, st = S.jalankan(lilin, 100, 100.0, HZ, 3.0, None, 0.5)
    assert st == "stop" and r == pytest.approx(-3.0)


# ── batas & ketahanan ────────────────────────────────────────────────
def test_lilin_sesudah_horizon_diabaikan():
    lilin = [_c(100, 101, 99, close=100.5), _c(100 + HZ + 9999, 500, 490)]
    r, _ = S.jalankan(lilin, 100, 100.0, HZ, 3.0, None, 0.5)
    assert r == pytest.approx(0.5, abs=0.01)


def test_tanpa_lilin_none():
    assert S.jalankan([], 100, 100.0, HZ, 3.0, 4.0, 0.5) == (None, None)


def test_ref_nol_none():
    assert S.jalankan([_c(100, 1, 1)], 100, 0.0, HZ, 3.0, 4.0, 0.5) == (None, None)


def test_grid_memuat_pembanding_tanpa_kunci():
    """Tanpa baris pembanding, selisihnya tidak bisa dihitung."""
    assert None not in S.PEMICU
    assert len(S.PEMICU) >= 5, "grid harus cukup lebar agar bentuk kurva terlihat"
