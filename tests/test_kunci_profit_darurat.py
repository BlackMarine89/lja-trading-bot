"""
Kunci profit darurat — lapisan yang hanya menyala saat otak tidak ada.

Yang paling penting dijaga di sini BUKAN bahwa ia bekerja, melainkan
bahwa ia TIDAK IKUT CAMPUR selama LLM masih mengendalikan bot. Lapisan
cadangan yang menyala saat tidak diperlukan akan memotong keputusan LLM,
dan itu persis kesalahan BE_STOP lama (keluar sebelum sempat bergerak).
"""
from __future__ import annotations

import pytest

from core.strategy import kunci_profit_darurat as K


@pytest.fixture(autouse=True)
def _aktif(monkeypatch):
    import config
    monkeypatch.setattr(config, "KUNCI_DARURAT_ENABLED", True)      # bawaan: mati


class Pos:
    def __init__(self, entry=100.0, pair="BTC/USDT"):
        self.entry_price = entry
        self.pair = pair


DIAM = K.DIAM_MIN_S + 60      # LLM sudah diam cukup lama
AKTIF = 10.0                  # LLM baru saja memutuskan


# ── yang paling penting: tidak ikut campur saat LLM hidup ────────────
def test_diam_saat_llm_masih_aktif():
    p = Pos()
    K.periksa(p, 115.0, llm_diam_s=AKTIF)          # naik 15%
    assert K.periksa(p, 100.5, llm_diam_s=AKTIF) is None, (
        "Lapisan cadangan menyala padahal LLM masih memutuskan. Ia akan "
        "memotong keputusan otak — kesalahan BE_STOP lama terulang."
    )


def test_tepat_di_ambang_diam_belum_menyala():
    p = Pos()
    K.periksa(p, 115.0, llm_diam_s=K.DIAM_MIN_S - 1)
    assert K.periksa(p, 100.5, llm_diam_s=K.DIAM_MIN_S - 1) is None


# ── yang harus terjadi saat otak tidak ada ───────────────────────────
def test_mengunci_setelah_puncak_lalu_berbalik():
    """Pola 28 Sep: naik tinggi, lalu diserahkan kembali."""
    p = Pos()
    assert K.periksa(p, 110.0, llm_diam_s=DIAM) is None    # puncak +10%
    # turun ke +4% -> di bawah lantai (10% x 0.5 = 5%)
    assert K.periksa(p, 104.0, llm_diam_s=DIAM) == K.ALASAN


def test_tidak_mengunci_saat_masih_di_atas_lantai():
    p = Pos()
    K.periksa(p, 110.0, llm_diam_s=DIAM)
    assert K.periksa(p, 106.0, llm_diam_s=DIAM) is None, (
        "+6% masih di atas lantai +5% — tidak boleh dikunci."
    )


def test_puncak_dilacak_bukan_harga_sesaat():
    p = Pos()
    K.periksa(p, 112.0, llm_diam_s=DIAM)     # puncak 12%
    K.periksa(p, 108.0, llm_diam_s=DIAM)     # turun, puncak tetap 12%
    assert getattr(p, "_puncak_darurat") == pytest.approx(12.0)
    # lantai 6% -> di +5% harus terkunci
    assert K.periksa(p, 105.0, llm_diam_s=DIAM) == K.ALASAN


# ── batas: ini KUNCI PROFIT, bukan stop kedua ────────────────────────
def test_tidak_pernah_menyala_di_bawah_entry():
    """
    Kerugian adalah urusan hard stop. Kalau lapisan ini ikut menutup
    posisi rugi, ia jadi stop kedua yang tidak pernah diminta — dan
    stop yang terlalu ketat sudah terbukti merusak.
    """
    p = Pos()
    for harga in (99.0, 95.0, 90.0, 80.0):
        assert K.periksa(p, harga, llm_diam_s=DIAM) is None, (
            f"menyala pada harga {harga} (rugi) — ini bukan tugasnya"
        )


def test_tidak_menyala_kalau_puncak_belum_cukup_tinggi():
    """
    Pemicu +8% datang dari pengukuran: di bawahnya biaya mengunci
    melonjak (+1% -> -0,862%; +4% -> -0,617%).
    """
    p = Pos()
    K.periksa(p, 105.0, llm_diam_s=DIAM)     # puncak cuma 5%
    assert K.periksa(p, 100.1, llm_diam_s=DIAM) is None


def test_pemicu_default_di_titik_yang_terukur_murah():
    assert K.PEMICU_PCT >= 6.0, (
        f"pemicu {K.PEMICU_PCT}% terlalu rendah — sapu_kunci_profit "
        f"mengukur biaya melonjak di bawah +8%."
    )


# ── ketahanan ────────────────────────────────────────────────────────
@pytest.mark.parametrize("entry,cur", [(0, 100), (100, 0), (-5, 100), (100, -5)])
def test_harga_tidak_masuk_akal_diabaikan(entry, cur):
    assert K.periksa(Pos(entry=entry), cur, llm_diam_s=DIAM) is None


def test_objek_rusak_tidak_meledak():
    assert K.periksa(object(), 100.0, llm_diam_s=DIAM) is None
    assert K.periksa(None, 100.0, llm_diam_s=DIAM) is None


def test_diam_tidak_terbaca_dianggap_aktif_atau_aman():
    """Nilai sampah tidak boleh memicu penutupan tak terduga."""
    p = Pos()
    K.periksa(p, 115.0, llm_diam_s=DIAM)
    assert K.periksa(p, 100.5, llm_diam_s="bukan angka") is None
