"""
H48 — dua lubang di satu-satunya pengaman yang tersisa.

═══════════════════════════════════════════════════════════════════════
KONTEKS
═══════════════════════════════════════════════════════════════════════
H48 (25 Sep 2026) mematikan SELURUH logika exit kecuali dua:
    1. hard stop loss
    2. Hermes bilang EXIT

Trail, profit-lock, spike, consensus — semuanya jadi pengumpul data saja.
Dan karena Hermes belum pernah mengeluarkan satu exit pun sepanjang
riwayat, praktis hanya SATU pengaman yang tersisa: hard stop.

Kalau pengaman tunggal itu punya lubang, tidak ada lapisan kedua.

Dua lubang yang ditemukan 30 Sep dan ditutup:

LUBANG 1 — posisi tanpa stop tidak diperiksa sama sekali.
    `if _hs > 0 and current <= _hs` — kalau stop_loss nol, syaratnya
    gagal dan tidak ada exit apa pun yang dievaluasi. Posisi itu jadi
    tanpa batas kerugian, diam-diam.

LUBANG 2 — `except: return ""` diberi label "fail-safe: hold".
    Untuk sebuah posisi, menahan saat error adalah fail-OPEN. Kalau
    exception terjadi sebelum pemeriksaan stop, posisi yang sudah
    menembus stop tetap ditahan — karena kode kita yang error, bukan
    karena pasarnya.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

EXEC = Path(__file__).resolve().parent.parent / "execution.py"


def _blok_h48() -> str:
    src = EXEC.read_text(encoding="utf-8")
    i = src.index("H48 (25 Sep 2026): HERMES FULL CONTROL")
    return src[i: src.index("def _check_exit_core_ORIGINAL", i)]


# ── lubang 1: posisi tanpa stop ──────────────────────────────────────
def test_ada_penanganan_posisi_tanpa_stop():
    blok = _blok_h48()
    assert "STOP_DARURAT_TANPA_SL" in blok, (
        "Tidak ada penanganan untuk posisi ber-stop nol. Dengan seluruh "
        "exit lain dimatikan H48, posisi seperti itu tidak punya batas "
        "kerugian sama sekali."
    )


def test_stop_darurat_tidak_mendahului_stop_sah():
    """
    Batas darurat harus JAUH lebih longgar dari stop normal, supaya ia
    hanya menangkap kasus 'tidak ada stop' — bukan menutup posisi yang
    stop-nya sah dan masih jauh.
    """
    blok = _blok_h48()
    m = re.search(r'H48_STOP_DARURAT_PCT",\s*([0-9.]+)', blok)
    assert m, "ambang stop darurat tidak ditemukan"
    assert float(m.group(1)) >= 0.10, (
        f"ambang darurat {m.group(1)} terlalu ketat — ia akan mendahului "
        f"stop yang sah (band normal 3-15%)."
    )


def test_stop_darurat_hanya_saat_stop_kosong():
    blok = _blok_h48()
    assert "_hs <= 0" in blok, (
        "Stop darurat harus dijaga syarat _hs <= 0. Tanpa itu ia bisa "
        "menutup posisi yang stop-nya sudah sah."
    )


# ── lubang 2: error tidak boleh menahan posisi yang tembus stop ──────
def test_error_tetap_memeriksa_stop():
    blok = _blok_h48()
    i = blok.index("except Exception as _e:")
    penanganan = blok[i:]
    assert "HARD STOP LOSS" in penanganan, (
        "Cabang except memulangkan '' tanpa memeriksa stop. Posisi yang "
        "sudah menembus stop akan ditahan karena KODE KITA error — "
        "kerugian yang tidak perlu, dan tidak ada lapisan kedua."
    )


def test_label_fail_safe_yang_menyesatkan_sudah_hilang():
    """
    Komentar lama menyebutnya 'fail-safe: hold'. Nama itu membuat
    perilaku fail-open terlihat seperti keputusan yang benar, dan itu
    sebabnya lubangnya bertahan lama tanpa dipertanyakan.
    """
    blok = _blok_h48()
    assert "fail-safe: hold" not in blok, (
        "Label 'fail-safe: hold' masih ada. Menahan posisi saat error "
        "adalah fail-OPEN; namanya harus jujur."
    )


# ── yang TIDAK boleh berubah ─────────────────────────────────────────
def test_hard_stop_masih_pengaman_utama():
    blok = _blok_h48()
    assert "HARD STOP LOSS" in blok and "current <= _hs" in blok


def test_hermes_exit_masih_dihormati():
    blok = _blok_h48()
    assert "HERMES_EXIT" in blok, (
        "Jalur exit Hermes hilang — itu satu-satunya cara otak menutup "
        "posisi."
    )
