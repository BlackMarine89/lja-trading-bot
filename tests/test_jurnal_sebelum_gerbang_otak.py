"""
Jurnal kandidat HARUS ditulis sebelum gerbang otak.

KENAPA TES INI ADA
══════════════════════════════════════════════════════════════════════
Pada 25 Sep 2026 gerbang otak dipasang di awal _commit_qualified_entry_impl,
sementara penulisan jurnal kandidat tetap di akhir fungsi. Itu menutup
lingkaran:

    Hermes hanya melihat kandidat dari data/ai_journal/candidates.jsonl
      -> file itu hanya ditulis kalau kandidat lolos gerbang otak
        -> lolos gerbang otak butuh Hermes bilang "ya"
          -> Hermes hanya bilang "ya" untuk pair yang sudah ada di jurnal

Jurnal membeku pada 25 Sep 18:46 dengan dua pair. Selama 38 jam Hermes
mengusulkan dua pair yang sama dengan edge yang sama persis, ~96x sehari,
dan bot berhenti membuka posisi baru.

Tidak ada tes yang menangkapnya karena keduanya benar sendiri-sendiri —
yang salah hanya URUTANNYA. Itulah yang dijaga di sini.

Tes ini sengaja membaca teks sumber, bukan menjalankan fungsinya:
_commit_qualified_entry_impl butuh engine, risk, health, signal hidup, dan
memalsukan semuanya akan menguji mock, bukan urutan yang sesungguhnya.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

MAIN = Path(__file__).resolve().parent.parent / "main.py"

_PENANDA_FUNGSI = "def _commit_qualified_entry_impl("
_PENANDA_JURNAL = "_aj.on_candidate("
_PENANDA_GERBANG = "_brain_gate.periksa("


def _sumber() -> str:
    return MAIN.read_text(encoding="utf-8")


def _potong_fungsi(src: str) -> str:
    """Ambil badan _commit_qualified_entry_impl sampai def top-level berikutnya."""
    mulai = src.index(_PENANDA_FUNGSI)
    sisa = src[mulai + len(_PENANDA_FUNGSI):]
    m = re.search(r"\n(?:def |class )", sisa)
    return sisa[: m.start()] if m else sisa


def test_fungsi_commit_masih_ada():
    assert _PENANDA_FUNGSI in _sumber(), (
        "_commit_qualified_entry_impl tidak ditemukan — nama fungsinya berubah? "
        "Perbarui tes ini, jangan hapus."
    )


def test_gerbang_otak_masih_di_commit():
    """Wewenang keputusan tetap ditegakkan di satu titik."""
    badan = _potong_fungsi(_sumber())
    assert _PENANDA_GERBANG in badan, (
        "Gerbang otak (_brain_gate.periksa) hilang dari "
        "_commit_qualified_entry_impl — wewenang tidak lagi ditegakkan."
    )


def test_jurnal_sudah_tidak_di_commit():
    """
    PEMBARUAN 27 Sep 2026 — invariannya BERUBAH, bukan dilanggar.

    Tes ini dulu menjaga "jurnal sebelum gerbang otak", yang benar selama
    jurnal masih ditulis di commit. Ternyata itu belum cukup: saat buku
    penuh 8/8, TIDAK ADA yang commit sama sekali, jadi jurnal tetap
    membeku walau urutannya sudah benar.

    Jurnal kini ditulis di titik EVALUASI. Lingkaran yang dulu ditutup
    tes ini sekarang dijaga oleh tests/test_jurnal_di_evaluasi.py, dengan
    jaminan yang lebih kuat: kandidat tercatat bahkan ketika bot tidak
    bisa membuka posisi sama sekali.
    """
    badan = _potong_fungsi(_sumber())
    assert _PENANDA_JURNAL not in badan, (
        "on_candidate kembali ke _commit_qualified_entry_impl. Kandidat akan "
        "tercatat dua kali dan n menggelembung — lihat test_jurnal_di_evaluasi."
    )
