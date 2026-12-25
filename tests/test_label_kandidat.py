"""
Tes pelabel kontrafaktual.

Tiga sifat yang dijaga, semuanya sifat yang kalau rusak TIDAK akan terlihat
di angka agregat mana pun — jenis kesalahan yang paling mahal:

 1. Tanda arah. Short menang saat harga turun. Kalau ini terbalik, model
    diajari kebalikan dari kebenaran dan tetap terlihat "belajar".
 2. Dedupe. Bot menulis pair yang sama tiap ~8 detik. Melabeli semuanya
    membuat n menggelembung, sehingga kalibrasi tampak kuat padahal sampel
    independennya sedikit (pseudo-replikasi).
 3. Tidak menebak. Harga yang tidak tersedia harus menghasilkan None, bukan
    angka terdekat sejauh apa pun. Label karangan lebih buruk dari kosong.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parent.parent / "scripts" / "label_kandidat.py"
_spec = importlib.util.spec_from_file_location("label_kandidat", _SRC)
lk = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lk)          # type: ignore[union-attr]


# ── 1. tanda arah ────────────────────────────────────────────────────
def test_long_naik_positif():
    assert lk.forward_return_pct(100.0, 110.0, "long") == pytest.approx(10.0)


def test_long_turun_negatif():
    assert lk.forward_return_pct(100.0, 90.0, "long") == pytest.approx(-10.0)


def test_short_turun_positif():
    """Short untung saat harga turun — ini yang paling mudah terbalik."""
    assert lk.forward_return_pct(100.0, 90.0, "short") == pytest.approx(10.0)


def test_short_naik_negatif():
    assert lk.forward_return_pct(100.0, 110.0, "short") == pytest.approx(-10.0)


def test_arah_kosong_diperlakukan_long():
    assert lk.forward_return_pct(100.0, 110.0, "") == pytest.approx(10.0)


@pytest.mark.parametrize("ref,harga", [(0, 100), (100, 0), (-5, 100), (100, -5)])
def test_harga_tidak_masuk_akal_jadi_none(ref, harga):
    assert lk.forward_return_pct(ref, harga, "long") is None


def test_input_sampah_jadi_none():
    assert lk.forward_return_pct("x", 100.0, "long") is None
    assert lk.forward_return_pct(None, 100.0, "long") is None


# ── 2. dedupe ────────────────────────────────────────────────────────
def test_wakil_satu_per_dedup_key():
    kandidat = [
        {"candidate_id": "a", "ts": 1000.0, "dedup_key": "K1"},
        {"candidate_id": "b", "ts": 1008.0, "dedup_key": "K1"},
        {"candidate_id": "c", "ts": 1016.0, "dedup_key": "K1"},
        {"candidate_id": "d", "ts": 1020.0, "dedup_key": "K2"},
    ]
    wakil = lk._wakil(kandidat)
    assert len(wakil) == 2, (
        "Dedupe gagal: tiga penilaian pair yang sama dalam 16 detik adalah "
        "SATU pengamatan, bukan tiga. Menghitungnya tiga kali membuat n palsu."
    )
    ids = {w["candidate_id"] for w in wakil}
    assert ids == {"a", "d"}, "Wakil harus yang paling awal di ember waktunya."


def test_baris_lama_tanpa_dedup_key_tetap_terpakai():
    """30.000 baris historis tidak punya dedup_key — jangan dibuang."""
    kandidat = [
        {"candidate_id": "a", "ts": 1000.0, "pair": "BTC/USDT", "direction": "long"},
        {"candidate_id": "b", "ts": 1008.0, "pair": "BTC/USDT", "direction": "long"},
        {"candidate_id": "c", "ts": 1000.0, "pair": "ETH/USDT", "direction": "long"},
    ]
    wakil = lk._wakil(kandidat)
    assert len(wakil) == 2
    assert {w["pair"] for w in wakil} == {"BTC/USDT", "ETH/USDT"}


# ── 3. tidak menebak ─────────────────────────────────────────────────
def test_harga_terdekat_dipakai_kalau_dalam_toleransi():
    lilin = [{"ts": 1000.0, "close": 10.0}, {"ts": 4600.0, "close": 12.0}]
    assert lk._harga_pada(lilin, 4600.0) == pytest.approx(12.0)


def test_harga_terlalu_jauh_jadi_none():
    """Di luar toleransi = kita tidak tahu harganya. Jangan mengarang."""
    lilin = [{"ts": 1000.0, "close": 10.0}]
    jauh = 1000.0 + lk.TOLERANSI_S + 60.0
    assert lk._harga_pada(lilin, jauh) is None


def test_lilin_kosong_jadi_none():
    assert lk._harga_pada([], 1000.0) is None


def test_close_nol_jadi_none():
    assert lk._harga_pada([{"ts": 1000.0, "close": 0.0}], 1000.0) is None
