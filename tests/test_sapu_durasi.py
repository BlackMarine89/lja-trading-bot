"""
Tes sapu durasi.

Membandingkan return SELURUH JENDELA dengan return PER TRADE adalah
perbandingan yang tidak setara, dan setiap kesimpulan di atasnya cacat.

Yang dijaga di sini: normalisasi waktu benar, stop tetap dihormati, dan
posisi yang keluar lebih awal tidak dinormalkan pakai horizon penuh —
kesalahan terakhir itu akan MELEBIH-LEBIHKAN return harian trade pendek
dan membalik kesimpulannya.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parent.parent / "scripts" / "sapu_durasi.py"
_spec = importlib.util.spec_from_file_location("sapu_durasi", _SRC)
S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(S)          # type: ignore[union-attr]

JAM = 3600


def _c(ts, hi, lo, close=None):
    return {"ts": ts, "high": hi, "low": lo, "open": lo,
            "close": close if close is not None else hi}


# ── stop tetap dihormati ─────────────────────────────────────────────
def test_stop_memotong_dan_melaporkan_jam_sebenarnya():
    """
    Posisi kena stop di jam ke-1 dari horizon 24 jam. Kalau jam yang
    dilaporkan 24 (horizon penuh), return hariannya akan terlihat 24x
    lebih kecil dari sebenarnya — dan trade pendek akan tampak jauh lebih
    buruk daripada kenyataannya.
    """
    lilin = [_c(0, 101, 100), _c(1 * JAM, 100, 96), _c(20 * JAM, 110, 108)]
    r, jam = S.tahan(lilin, 0, 100.0, 24 * JAM, 3.0)
    assert r == pytest.approx(-3.0)
    assert jam == pytest.approx(1.0, abs=0.1), (
        f"jam={jam} — harus waktu SAMPAI stop, bukan horizon penuh."
    )


def test_tanpa_stop_pakai_harga_akhir_horizon():
    lilin = [_c(0, 101, 99), _c(12 * JAM, 106, 104, close=105)]
    r, jam = S.tahan(lilin, 0, 100.0, 24 * JAM, 3.0)
    assert r == pytest.approx(5.0, abs=0.01)
    assert jam == pytest.approx(12.0, abs=0.1)


def test_lilin_setelah_horizon_diabaikan():
    lilin = [_c(0, 101, 99, close=100.5), _c(99 * JAM, 500, 490, close=495)]
    r, _ = S.tahan(lilin, 0, 100.0, 24 * JAM, 3.0)
    assert r == pytest.approx(0.5, abs=0.01), (
        "Harga jauh sesudah horizon bocor ke hasil."
    )


def test_horizon_lebih_panjang_melihat_lebih_jauh():
    """Durasi 48 jam harus menangkap kenaikan yang 24 jam lewatkan."""
    lilin = [_c(0, 101, 99, close=100), _c(20 * JAM, 102, 100, close=101),
             _c(40 * JAM, 115, 113, close=114)]
    r24, _ = S.tahan(lilin, 0, 100.0, 24 * JAM, 3.0)
    r48, _ = S.tahan(lilin, 0, 100.0, 48 * JAM, 3.0)
    assert r48 > r24


# ── ketahanan ────────────────────────────────────────────────────────
def test_tanpa_lilin_none():
    assert S.tahan([], 0, 100.0, 24 * JAM, 3.0) == (None, None)


def test_ref_nol_none():
    assert S.tahan([_c(0, 1, 1)], 0, 0.0, 24 * JAM, 3.0) == (None, None)


def test_jam_tidak_pernah_nol():
    """Pembagi nol akan meledakkan normalisasi harian jadi tak hingga."""
    lilin = [_c(0, 100, 96)]
    _r, jam = S.tahan(lilin, 0, 100.0, 24 * JAM, 3.0)
    assert jam is not None and jam >= 0.25


# ── grid ─────────────────────────────────────────────────────────────
def test_grid_mencakup_durasi_bot_sekarang():
    """Tanpa 24 jam sebagai pembanding, kurvanya tidak bisa dibaca."""
    assert 24 in S.DURASI_JAM


# ── normalisasi: rasio jumlah, bukan rata-rata rasio ─────────────────
def _harian_agregat(v):
    """Rumus yang dipakai skrip: jumlahkan return, jumlahkan waktu, bagi."""
    tr = sum(x for x, _ in v)
    tj = sum(j for _, j in v)
    return (tr / tj * 24.0) if tj > 0 else 0.0


def _harian_rata_rasio(v):
    """Rumus LAMA yang salah — disimpan di sini sebagai pembanding."""
    return sum((x / max(j, 0.25)) * 24.0 for x, j in v) / len(v)


def test_tanda_per_trade_dan_per_hari_wajib_sama():
    """
    Return per trade positif dengan return per hari negatif TIDAK MUNGKIN:
    positif dibagi waktu positif tidak bisa negatif. Itu tanda rumusnya
    rusak, bukan pasarnya.
    """
    v = [(1.0, 24.0), (2.0, 24.0), (-3.0, 0.25), (1.5, 20.0)]
    per_trade = sum(x for x, _ in v) / len(v)
    agregat = _harian_agregat(v)
    assert per_trade > 0
    assert agregat > 0, (
        f"per_trade={per_trade:+.3f} tapi per_hari={agregat:+.3f} — "
        f"tanda berbeda berarti rumus normalisasi rusak."
    )


def test_rumus_lama_memang_menghasilkan_kemustahilan():
    """
    Menahan bukti kesalahannya. Kalau seseorang 'menyederhanakan' kembali
    ke rata-rata rasio, tes ini menjelaskan kenapa itu salah.
    """
    v = [(1.0, 24.0), (2.0, 24.0), (-3.0, 0.25), (1.5, 20.0)]
    assert sum(x for x, _ in v) > 0
    assert _harian_rata_rasio(v) < 0, (
        "Rata-rata rasio seharusnya menghasilkan tanda yang mustahil pada "
        "data ini — itu inti kesalahannya."
    )


def test_satu_stop_cepat_tidak_menenggelamkan_agregat():
    """
    Satu trade -3% dalam 15 menit mengekstrapolasi jadi -288%/hari. Pada
    rata-rata rasio ia menelan puluhan trade lain; pada rasio jumlah ia
    hanya menyumbang -3% dan 0,25 jam.
    """
    banyak = [(1.0, 24.0)] * 50
    dengan_stop = banyak + [(-3.0, 0.25)]
    assert _harian_agregat(dengan_stop) > 0.8 * _harian_agregat(banyak), (
        "Satu stop cepat menggeser agregat terlalu jauh — normalisasinya "
        "masih rentan ekor."
    )


def test_agregat_setara_return_total_dibagi_waktu_total():
    v = [(2.0, 12.0), (4.0, 12.0)]
    # total +6% dalam 24 jam -> +6%/hari
    assert _harian_agregat(v) == pytest.approx(6.0)


def test_laju_dipegang_bukan_return_kalender():
    """
    JEBAKAN 28 Sep 2026 (versi kedua).

    Setelah normalisasi diperbaiki, durasi 6 jam melaporkan +6,63%/hari
    melawan beli-dan-tahan +2,24%/hari — dan sempat disimpulkan "menangkap
    296% dari beli-dan-tahan".

    Itu membandingkan hal yang berbeda lagi:
      * kolom /hari = laju SAAT MODAL DIPEGANG
      * beli-dan-tahan = return kalender, dipegang 100% waktu

    Trade 6 jam menganggur 18 jam sisanya dan menghasilkan NOL di situ.
    Untuk setara, laju harus dikali fraksi waktu modal benar-benar aktif.
    """
    # dua trade 6 jam sehari -> aktif 12/24 jam
    v = [(1.0, 6.0), (1.0, 6.0)]
    laju = _harian_agregat(v)            # 2.0 / 12 * 24 = 4%/hari saat dipegang
    assert laju == pytest.approx(4.0)

    kalender = sum(x for x, _ in v)      # yang benar-benar didapat sehari
    assert kalender == pytest.approx(2.0)
    assert laju > kalender, (
        "Laju-saat-dipegang harus LEBIH BESAR dari return kalender saat "
        "modal tidak aktif penuh. Kalau sama, normalisasinya tidak "
        "membedakan keduanya dan perbandingan ke beli-dan-tahan jadi salah."
    )


def test_aktif_penuh_membuat_laju_sama_dengan_kalender():
    """Saat modal dipegang 24 jam penuh, keduanya harus identik."""
    v = [(3.0, 24.0)]
    assert _harian_agregat(v) == pytest.approx(3.0)


def test_grid_cukup_lebar():
    assert min(S.DURASI_JAM) <= 12 and max(S.DURASI_JAM) >= 72, (
        "Grid harus melebar ke dua arah — lebih pendek DAN lebih panjang "
        "dari perilaku bot sekarang."
    )
