"""
Tes sapu pita.

Yang dijaga: "tanpa cap target" benar-benar membiarkan pemenang berjalan,
stop tetap memotong, dan kasus tak terselesaikan tidak diam-diam dihitung
sebagai menang atau kalah.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parent.parent / "scripts" / "sapu_pita.py"
_spec = importlib.util.spec_from_file_location("sapu_pita", _SRC)
sp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sp)          # type: ignore[union-attr]

HZ = 86400


def _c(ts, hi, lo, close=None):
    return {"ts": ts, "high": hi, "low": lo, "open": lo,
            "close": close if close is not None else hi}


def test_tanpa_cap_menangkap_seluruh_kenaikan():
    """Inti pengujian: cap 6% memotong, tanpa cap tidak."""
    lilin = [_c(100, 101, 99), _c(2000, 125, 100, close=124)]
    r_cap, _ = sp.hasil_pita(lilin, 100, 100.0, HZ, 3.0, 6.0)
    r_bebas, _ = sp.hasil_pita(lilin, 100, 100.0, HZ, 3.0, None)
    assert r_cap == pytest.approx(6.0)
    assert r_bebas == pytest.approx(24.0, abs=0.5)
    assert r_bebas > r_cap * 3, (
        "Tanpa cap harus menangkap jauh lebih banyak di tren kuat — "
        "kalau tidak, skripnya tidak mengukur apa yang dimaksud."
    )


def test_tanpa_cap_tetap_dipotong_stop():
    """'Biarkan berjalan' TIDAK berarti membuang stop."""
    lilin = [_c(100, 101, 96), _c(2000, 130, 120, close=128)]
    r, h = sp.hasil_pita(lilin, 100, 100.0, HZ, 3.0, None)
    assert h == "stop"
    assert r == pytest.approx(-3.0)


def test_cap_stop_kena_duluan():
    lilin = [_c(100, 100, 96), _c(2000, 110, 100)]
    r, h = sp.hasil_pita(lilin, 100, 100.0, HZ, 3.0, 6.0)
    assert h == "stop"
    assert r == pytest.approx(-3.0)


def test_ambigu_tidak_ditebak():
    """Target dan stop di satu lilin -> None, bukan menang/kalah."""
    lilin = [_c(100, 107, 96)]
    r, h = sp.hasil_pita(lilin, 100, 100.0, HZ, 3.0, 6.0)
    assert h == "ambigu"
    assert r is None


def test_belum_resolve_ikut_harga_akhir():
    """Tidak menyentuh apa pun -> pakai harga penutup, bukan dibuang."""
    lilin = [_c(100, 101, 99), _c(2000, 102, 100, close=101.5)]
    r, h = sp.hasil_pita(lilin, 100, 100.0, HZ, 3.0, 6.0)
    assert h == "akhir"
    assert r == pytest.approx(1.5, abs=0.01)


def test_lilin_setelah_horizon_diabaikan():
    lilin = [_c(100, 101, 99, close=100.5),
             _c(100 + HZ + 99999, 500, 490, close=495)]
    r, _ = sp.hasil_pita(lilin, 100, 100.0, HZ, 3.0, None)
    assert r == pytest.approx(0.5, abs=0.01), (
        "Harga jauh sesudah horizon tidak boleh bocor ke hasil."
    )


def test_tanpa_lilin_none():
    assert sp.hasil_pita([], 100, 100.0, HZ, 3.0, 6.0) == (None, None)
    assert sp.hasil_pita([], 100, 100.0, HZ, 3.0, None) == (None, None)


def test_pita_bot_sekarang_ada_di_daftar():
    assert (3.0, 6.0) in sp.PITA, (
        "Pita yang dipakai bot harus selalu ikut disapu — tanpa pembanding "
        "itu, tabelnya tidak bisa menjawab 'berapa yang kita tinggalkan'."
    )


def test_ada_pita_tanpa_cap():
    assert any(p[1] is None for p in sp.PITA), (
        "Harus ada pita tanpa cap sebagai batas atas 'biarkan berjalan'."
    )
