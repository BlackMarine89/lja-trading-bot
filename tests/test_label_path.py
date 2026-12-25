"""
Tes penilaian jalur (target vs stop, mana lebih dulu).

Yang dijaga adalah sifat-sifat yang kalau rusak akan menghasilkan angka
yang terlihat wajar tapi menyesatkan — terutama penanganan kasus ambigu,
yang justru muncul pada lilin paling volatil, yakni sampel yang paling
menentukan hasil.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parent.parent / "scripts" / "label_path_kandidat.py"
_spec = importlib.util.spec_from_file_location("label_path_kandidat", _SRC)
lp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lp)          # type: ignore[union-attr]


def _lilin(ts, hi, lo):
    return {"ts": ts, "high": hi, "low": lo, "open": lo, "close": hi}


HZ = 14400


def test_target_kena_duluan():
    lilin = [_lilin(100, 101, 99), _lilin(1000, 107, 100)]
    r = lp.nilai_jalur(lilin, 100, 100.0, HZ, 3.0, 6.0)
    assert r["hasil"] == "target"


def test_stop_kena_duluan():
    lilin = [_lilin(100, 101, 99), _lilin(1000, 100, 96)]
    r = lp.nilai_jalur(lilin, 100, 100.0, HZ, 3.0, 6.0)
    assert r["hasil"] == "stop"


def test_urutan_lilin_menentukan():
    """Stop di lilin pertama harus menang atas target di lilin kedua."""
    lilin = [_lilin(100, 100, 96), _lilin(1000, 107, 100)]
    r = lp.nilai_jalur(lilin, 100, 100.0, HZ, 3.0, 6.0)
    assert r["hasil"] == "stop"


def test_ambigu_saat_keduanya_satu_lilin():
    """
    Ini inti kejujurannya: satu lilin yang menyentuh target DAN stop tidak
    memberi tahu urutannya. Menebak akan mencemari sampel paling volatil.
    """
    lilin = [_lilin(100, 107, 96)]
    r = lp.nilai_jalur(lilin, 100, 100.0, HZ, 3.0, 6.0)
    assert r["hasil"] == "ambigu", (
        "Lilin yang menyentuh target dan stop sekaligus harus 'ambigu', "
        "bukan ditebak sebagai salah satu."
    )


def test_belum_resolve_kalau_tak_ada_yang_tersentuh():
    lilin = [_lilin(100, 101, 99), _lilin(1000, 102, 99)]
    r = lp.nilai_jalur(lilin, 100, 100.0, HZ, 3.0, 6.0)
    assert r["hasil"] == "belum"


def test_short_terbalik():
    """Short menang saat harga TURUN 6%, bukan naik."""
    lilin = [_lilin(1000, 100, 93)]
    r = lp.nilai_jalur(lilin, 100, 100.0, HZ, 3.0, 6.0, short=True)
    assert r["hasil"] == "target"

    lilin2 = [_lilin(1000, 104, 100)]
    r2 = lp.nilai_jalur(lilin2, 100, 100.0, HZ, 3.0, 6.0, short=True)
    assert r2["hasil"] == "stop"


def test_mfe_mae_terisi():
    lilin = [_lilin(100, 104, 98), _lilin(1000, 102, 97)]
    r = lp.nilai_jalur(lilin, 100, 100.0, HZ, 3.0, 6.0)
    assert r["mfe_pct"] == pytest.approx(4.0, abs=0.01)
    assert r["mae_pct"] == pytest.approx(-3.0, abs=0.01)


def test_lilin_di_luar_horizon_diabaikan():
    lilin = [_lilin(100, 101, 99), _lilin(100 + HZ + 9999, 200, 190)]
    r = lp.nilai_jalur(lilin, 100, 100.0, HZ, 3.0, 6.0)
    assert r["hasil"] == "belum", "Lilin sesudah horizon tidak boleh dihitung."


def test_tanpa_lilin_none():
    assert lp.nilai_jalur([], 100, 100.0, HZ, 3.0, 6.0) is None


def test_ref_nol_none():
    assert lp.nilai_jalur([_lilin(100, 1, 1)], 100, 0.0, HZ, 3.0, 6.0) is None


def test_dedupe_dipakai():
    kandidat = [
        {"candidate_id": "a", "ts": 100.0, "dedup_key": "K"},
        {"candidate_id": "b", "ts": 108.0, "dedup_key": "K"},
        {"candidate_id": "c", "ts": 120.0, "dedup_key": "L"},
    ]
    assert {d["candidate_id"] for d in lp._wakil(kandidat)} == {"a", "c"}
