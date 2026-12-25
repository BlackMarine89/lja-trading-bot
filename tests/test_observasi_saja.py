"""
Mode OBSERVASI SAJA — boleh melihat, tidak boleh masuk.

MASALAH YANG DIPECAHKAN
══════════════════════════════════════════════════════════════════════
Gerbang risiko di _evaluate_pair_body dulu menghentikan SELURUH evaluasi
saat buku penuh. Terukur akibatnya: jurnal kandidat membeku 40 jam
sementara bot tampak sibuk bekerja — 30.635 baris berhenti total, dan
setiap alat belajar yang kita bangun kelaparan.

Batas eksposur adalah batas MEMBUKA POSISI, bukan batas mengamati pasar.
Mengamati tidak memakai modal.

YANG DIJAGA DI SINI — dan kenapa ini tes keselamatan, bukan tes fitur:
melonggarkan gerbang risiko supaya bot bisa mengamati HANYA aman kalau
titik henti commit-nya benar-benar ada dan berada di tempat yang tepat.
Kalau titik henti itu hilang, perubahan ini berubah dari "boleh melihat"
menjadi "boleh menembus batas eksposur" — persis jenis regresi yang tidak
akan terlihat sampai ada uang yang hilang.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "main.py"
RISK = ROOT / "core" / "risk" / "risk.py"

_EVAL_FN = "def _evaluate_pair_body("


def _badan(src: str, penanda: str) -> str:
    mulai = src.index(penanda)
    sisa = src[mulai + len(penanda):]
    m = re.search(r"\n(?:def |class )", sisa)
    return sisa[: m.start()] if m else sisa


def _eval_src() -> str:
    return _badan(MAIN.read_text(encoding="utf-8"), _EVAL_FN)


# ── kopling teks dengan risk.py ──────────────────────────────────────
def test_pesan_risk_py_masih_cocok():
    """
    main.py membedakan 'buku penuh' dari penolakan lain lewat awalan pesan.
    Kalau pesan di risk.py berubah, bot diam-diam kembali buta saat penuh —
    tanpa satu pun error. Tes ini yang menangkapnya.
    """
    src_main = MAIN.read_text(encoding="utf-8")
    m = re.search(r'_ALASAN_BUKU_PENUH\s*=\s*"([^"]+)"', src_main)
    assert m, "_ALASAN_BUKU_PENUH hilang dari main.py"
    awalan = m.group(1)
    assert awalan in RISK.read_text(encoding="utf-8"), (
        f"main.py mencari pesan {awalan!r} tapi core/risk/risk.py tidak lagi "
        f"memproduksinya. Bot akan berhenti mengamati saat buku penuh, dan "
        f"jurnal membeku lagi seperti 25-27 Sep."
    )


# ── titik henti commit WAJIB ada ─────────────────────────────────────
def test_ada_titik_henti_observasi():
    badan = _eval_src()
    assert "if _observasi_saja:" in badan, (
        "KESELAMATAN: titik henti observasi hilang. Gerbang risiko sudah "
        "dilonggarkan di langkah 3, jadi tanpa penghenti ini kandidat akan "
        "menembus batas eksposur."
    )


def test_henti_sebelum_kedua_jalur_commit():
    badan = _eval_src()
    i_henti = badan.index("if _observasi_saja:")
    assert i_henti < badan.index("if defer_commit:"), (
        "Penghenti observasi berada SESUDAH percabangan defer_commit — "
        "jalur ranked masih bisa membuka posisi saat buku penuh."
    )
    assert i_henti < badan.index("_commit_qualified_entry("), (
        "Penghenti observasi berada SESUDAH commit langsung."
    )


def test_henti_sesudah_pencatatan():
    """Kalau berhenti sebelum mencatat, kita kembali ke titik nol: buta."""
    badan = _eval_src()
    assert badan.index("_aj.on_candidate(") < badan.index("if _observasi_saja:"), (
        "Penghenti observasi berada SEBELUM pencatatan jurnal — kandidat "
        "tidak tercatat dan seluruh tujuan perubahan ini hilang."
    )


def test_penghenti_benar_benar_return():
    badan = _eval_src()
    i = badan.index("if _observasi_saja:")
    blok = badan[i: i + 400]
    assert re.search(r"return\b", blok), (
        "Cabang _observasi_saja tidak memuat return — eksekusi akan jatuh "
        "ke commit."
    )


# ── penolakan risiko lain tetap menghentikan total ───────────────────
def test_alasan_lain_tetap_return_dini():
    """
    Hanya 'buku penuh' yang boleh lanjut mengamati. Kesehatan API, hard
    stop rugi harian, dan kunci pair harus tetap menghentikan evaluasi —
    melonggarkan itu berarti mengambil risiko nyata demi data.
    """
    badan = _eval_src()
    i = badan.index("ok, reason = risk.can_trade(pair)")
    blok = badan[i: i + 700]
    assert "else:" in blok and "return" in blok, (
        "Cabang 'alasan lain' hilang — semua penolakan risiko kini "
        "diperlakukan sebagai 'boleh mengamati'."
    )
    assert "_ALASAN_BUKU_PENUH" in blok, (
        "Pembedaan alasan hilang; gerbang risiko dilonggarkan untuk "
        "semua alasan, bukan hanya buku penuh."
    )


def test_observasi_default_false():
    """Default harus aman: tanpa penolakan, bukan mode observasi."""
    badan = _eval_src()
    assert "_observasi_saja = False" in badan, (
        "_observasi_saja tidak diinisialisasi False — nilai sisa dari "
        "jalur lain bisa menahan entry yang sah."
    )
