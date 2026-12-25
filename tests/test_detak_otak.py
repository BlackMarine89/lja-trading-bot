"""
Detak otak — 'diam' bukan 'mati'.

KEJADIAN 28 Sep 2026
══════════════════════════════════════════════════════════════════════
Otak berjalan sempurna tiap 15 menit: log utuh, nol error, pasar terbaca,
7 posisi terpantau. Tapi kandidatnya 0, jadi 0 keputusan ditulis.

router.kesehatan_otak() mengukur hidup-matinya HANYA dari mtime berkas
keputusan, jadi ia melaporkan 'otak diam 455 menit'. Gerbang lalu menolak
SEMUA entry, dan buku menyusut 8 -> 7 tanpa pernah terisi lagi.

Otak yang benar menyimpulkan "tidak ada yang perlu dilakukan" dihukum
seolah ia mati. Itu kesalahan kategori, dan biayanya seluruh jalur entry.

YANG DIJAGA
  1. detak segar = hidup, walau keputusan basi
  2. fail-closed TETAP utuh: dua-duanya basi = mati
  3. 'hidup tapi tak memutuskan' tetap TERLIHAT, tidak tersamar jadi 'ok'
"""
from __future__ import annotations

import os
import time

import pytest

from core.brain import router as R


@pytest.fixture
def berkas(tmp_path, monkeypatch):
    kep = tmp_path / "keputusan.jsonl"
    det = tmp_path / "detak.json"
    monkeypatch.setattr(R, "_DECISIONS", str(kep))
    monkeypatch.setattr(R, "_DETAK", str(det))
    return kep, det


def _umur(p, detik):
    p.write_text("x", encoding="utf-8")
    t = time.time() - detik
    os.utime(p, (t, t))


# ── 1. detak segar menyelamatkan otak yang diam ──────────────────────
def test_keputusan_basi_detak_segar_tetap_hidup(berkas):
    kep, det = berkas
    _umur(kep, 27275)        # 7,6 jam — persis kasus 28 Sep
    _umur(det, 60)           # baru jalan semenit lalu
    h = R.kesehatan_otak()
    assert h.hidup is True, (
        "Otak yang berjalan tapi tidak punya kandidat dinyatakan mati. "
        "Ini yang mematikan seluruh jalur entry pada 28 Sep."
    )


def test_alasan_menyebut_tanpa_keputusan(berkas):
    """Jangan sembunyikan 'idle' di balik kata 'ok'."""
    kep, det = berkas
    _umur(kep, 27275)
    _umur(det, 60)
    h = R.kesehatan_otak()
    assert "tanpa keputusan" in h.alasan or "detak" in h.alasan, (
        f"alasan={h.alasan!r} — 'hidup tapi tak memutuskan apa pun' harus "
        f"tetap terlihat, bukan tersamar jadi 'ok'."
    )


# ── 2. fail-closed tetap utuh ────────────────────────────────────────
def test_dua_duanya_basi_berarti_mati(berkas):
    kep, det = berkas
    _umur(kep, 27275)
    _umur(det, 27275)
    h = R.kesehatan_otak()
    assert h.hidup is False, (
        "KESELAMATAN: detak basi TIDAK boleh dianggap hidup. Kalau ini "
        "longgar, bot akan membuka posisi berdasarkan otak yang sudah mati."
    )


def test_tidak_ada_berkas_sama_sekali_berarti_mati(berkas):
    h = R.kesehatan_otak()
    assert h.hidup is False
    assert h.umur_s is None


def test_hanya_detak_tanpa_berkas_keputusan(berkas):
    """Otak baru pertama kali jalan: belum ada keputusan, tapi hidup."""
    _, det = berkas
    _umur(det, 30)
    h = R.kesehatan_otak()
    assert h.hidup is True


def test_hanya_keputusan_tanpa_detak_masih_bekerja(berkas):
    """Kompatibilitas mundur: pemasangan lama tanpa berkas detak."""
    kep, _ = berkas
    _umur(kep, 60)
    h = R.kesehatan_otak()
    assert h.hidup is True
    assert h.alasan == "ok"


# ── 3. umur yang dilaporkan adalah tanda hidup TERBARU ───────────────
def test_umur_memakai_sinyal_paling_baru(berkas):
    kep, det = berkas
    _umur(kep, 5000)
    _umur(det, 100)
    h = R.kesehatan_otak()
    assert h.umur_s == pytest.approx(100, abs=5)


# ── 4. status() tidak boleh membuat satu umur menyamar jadi umur lain ──
def test_status_memisahkan_umur_keputusan_dan_detak(berkas):
    """
    Sempat terjadi: umur_keputusan_s diisi sinyal hidup TERBARU, sehingga
    dashboard menulis 'Keputusan terakhir 2 menit' padahal keputusan
    sungguhan berumur 7,7 jam. Label bilang satu hal, angkanya hal lain.
    """
    kep, det = berkas
    _umur(kep, 27275)        # 7,6 jam
    _umur(det, 120)          # 2 menit
    st = R.status()
    assert st["umur_keputusan_s"] == pytest.approx(27275, abs=10), (
        f"umur_keputusan_s={st['umur_keputusan_s']} — ini harus umur "
        f"KEPUTUSAN, bukan umur detak."
    )
    assert st["umur_detak_s"] == pytest.approx(120, abs=10)
    assert st["otak_hidup"] is True
    assert st["diam_tanpa_keputusan"] is True, (
        "'hidup tapi tak memutuskan apa pun' harus terlihat eksplisit, "
        "bukan tersamar di balik otak_hidup=true."
    )


def test_status_tidak_menandai_diam_saat_keputusan_segar(berkas):
    kep, det = berkas
    _umur(kep, 60)
    _umur(det, 30)
    st = R.status()
    assert st["diam_tanpa_keputusan"] is False


def test_gagal_memeriksa_dianggap_mati(berkas, monkeypatch):
    """Tidak tahu = jangan masuk."""
    kep, det = berkas
    _umur(kep, 10); _umur(det, 10)
    def _meledak(_p):
        raise OSError("disk hilang")
    monkeypatch.setattr(R.os.path, "getmtime", _meledak)
    h = R.kesehatan_otak()
    assert h.hidup is False
