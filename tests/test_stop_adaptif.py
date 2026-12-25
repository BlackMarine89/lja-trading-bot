"""
Stop adaptif volatilitas — dan penjaga satuan.

DUA KEGAGALAN DIAM YANG DIJAGA
══════════════════════════════════════════════════════════════════════
1. CABANG MATI. Stop adaptif sudah ditulis lengkap sejak lama, tapi fitur
   sumbernya muncul NOL kali dari 30.635 kandidat. Semua keputusan diam-diam
   jatuh ke fallback 3% — yang sapu pita ukur sebagai stop TERBURUK, karena
   3% berada di dalam derau normal kripto.

2. SALAH SATUAN. Repo ini memakai dua konvensi 'atr_pct' sekaligus:
     core/analysis/entry_conviction.py : PECAHAN (dibanding dengan 0.025)
     core/strategy/asym_guard.py       : PERSEN  (atr/entry*100)
   dan core/forensics/hard_stop_classifier.py bahkan MENEBAK satuannya
   lewat 'if atr_pct > 0.5: atr_pct /= 100'.

   Memperlakukan pecahan 0.02 sebagai persen menghasilkan stop 0,5% —
   enam kali lebih ketat dari yang sudah terbukti terburuk, tanpa satu pun
   error. Itulah kelas bug yang tes ini ada untuk menangkapnya.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parent.parent / "scripts" / "hermes_brain_helpers.py"
_spec = importlib.util.spec_from_file_location("hbh", _SRC)
H = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(H)          # type: ignore[union-attr]


PASAR = {"breadth_ratio": 0.5, "regime_pasar": "SIDE", "btc_bias": "neutral"}
BERITA = {"macro_risk_level": "GREEN", "n_items": 0}
BUKU = {"equity": 10000.0, "positions": []}


def _kandidat(**extra):
    d = {"pair": "BTC/USDT", "final_edge": 0.95, "ml_confidence": 0.9}
    d.update(extra)
    return d


def _satu(**extra):
    dec, _ = H.hitung_keputusan(PASAR, BERITA, [_kandidat(**extra)], BUKU)
    masuk = [x for x in dec if x["action"] == "enter"]
    assert masuk, "kandidat skor tinggi seharusnya ENTER"
    return masuk[0]


# ── cabang adaptif benar-benar hidup ─────────────────────────────────
def test_atr_frac_mengubah_stop():
    """Kalau ini gagal, cabang adaptif mati lagi dan semua stop jadi 3%."""
    d = _satu(atr_frac=0.04)
    assert d["stop_pct"] == pytest.approx(0.06, abs=1e-6), (
        f"stop={d['stop_pct']} — harusnya 0.04*1.5=0.06. "
        f"Cabang adaptif tidak jalan."
    )
    assert d["target_pct"] == pytest.approx(0.12, abs=1e-6)


def test_volatilitas_beda_stop_beda():
    tenang = _satu(atr_frac=0.01)
    liar = _satu(atr_frac=0.06)
    assert liar["stop_pct"] > tenang["stop_pct"], (
        "Pair liar harus dapat stop lebih longgar. Stop seragam untuk semua "
        "pair adalah persis kondisi yang membuat 3% jadi terburuk."
    )


# ── penjaga satuan ───────────────────────────────────────────────────
def test_pecahan_tidak_diperlakukan_sebagai_persen():
    """
    atr_frac=0.02 berarti 2%. Kalau dibaca sebagai persen ia jadi 0,02%,
    lalu stop terjepit ke STOP_MIN = 0,5%. Tidak ada error, cuma stop yang
    enam kali lebih ketat dari yang sudah terbukti terburuk.
    """
    d = _satu(atr_frac=0.02)
    assert d["stop_pct"] > H.STOP_MIN, (
        f"stop={d['stop_pct']} terjepit ke STOP_MIN — pecahan dibaca "
        f"sebagai persen."
    )
    assert d["stop_pct"] == pytest.approx(0.03, abs=1e-6)


def test_rentang_persen_dibagi_seratus():
    """rentang14h_pct=4.0 berarti 4% -> stop 6%."""
    d = _satu(rentang14h_pct=4.0)
    assert d["stop_pct"] == pytest.approx(0.06, abs=1e-6)


def test_dua_kunci_tidak_saling_menimpa():
    """
    Sebelumnya keduanya digabung dengan `or`. atr_frac harus menang, dan
    hasilnya harus memakai satuannya sendiri — bukan satuan tetangganya.
    """
    d = _satu(atr_frac=0.04, rentang14h_pct=4.0)
    assert d["stop_pct"] == pytest.approx(0.06, abs=1e-6)


@pytest.mark.parametrize("nilai", [0, -0.01, 1.5, 50.0, None, "x"])
def test_atr_frac_tidak_masuk_akal_jatuh_ke_fallback(nilai):
    """Nilai di luar (0,1) bukan pecahan — jangan dipakai, jangan ditebak."""
    d = _satu(atr_frac=nilai)
    assert d["stop_pct"] == pytest.approx(0.03, abs=1e-6)


# ── pagar tetap berlaku ──────────────────────────────────────────────
def test_stop_tidak_melewati_langit_langit():
    d = _satu(atr_frac=0.9)
    assert d["stop_pct"] <= H.STOP_MAX


def test_rr_minimum_dijaga():
    for v in (0.005, 0.01, 0.02, 0.04, 0.08):
        d = _satu(atr_frac=v)
        assert d["target_pct"] / d["stop_pct"] >= H.MIN_RR - 1e-9, (
            f"R:R jatuh di bawah {H.MIN_RR} pada atr_frac={v}"
        )


def test_tanpa_volatilitas_tetap_jalan():
    """Fitur hilang tidak boleh menghentikan keputusan — hanya fallback."""
    d = _satu()
    assert d["stop_pct"] == pytest.approx(0.03, abs=1e-6)
    assert "fallback" in d["reason"], (
        "Saat fallback dipakai, alasannya harus mengatakannya — supaya "
        "cabang mati tidak bisa bersembunyi lagi selama berhari-hari."
    )
