"""
Jurnal kandidat ditulis di titik EVALUASI, bukan titik commit.

KENAPA
══════════════════════════════════════════════════════════════════════
Mencatat di commit membuat bot BUTA persis saat ia sibuk. Begitu buku
penuh 8/8, adaptive_cycle_focus menyetel skip_pair_screening=True, tidak
ada kandidat yang commit, dan jurnal menulis NOL baris.

Terukur: proses bot yang sudah hidup 1,38 jam menulis nol kandidat,
sementara 30.635 baris sebelumnya berhenti pada 25 Sep 18:46 — tepat saat
gerbang otak dipasang di awal commit.

Padahal saat buku penuh, "peluang apa yang saya lewatkan?" adalah
pertanyaan yang paling berharga, dan hanya label kontrafaktual yang bisa
menjawabnya.

TIGA HAL YANG DIJAGA
  1. pencatatan ada di evaluasi, bukan di commit
  2. TIDAK ada pencatatan ganda (evaluasi + commit = n menggelembung)
  3. satu kandidat = satu ID di seluruh rantai (jurnal, abort, posisi)
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

MAIN = Path(__file__).resolve().parent.parent / "main.py"

_EVAL_FN = "def _evaluate_pair_body("
_COMMIT_FN = "def _commit_qualified_entry_impl("
_WRAPPER_FN = "def _commit_qualified_entry("
_TULIS = "_aj.on_candidate("


def _src() -> str:
    return MAIN.read_text(encoding="utf-8")


def _badan(src: str, penanda: str) -> str:
    mulai = src.index(penanda)
    sisa = src[mulai + len(penanda):]
    m = re.search(r"\n(?:def |class )", sisa)
    return sisa[: m.start()] if m else sisa


def test_pencatatan_ada_di_evaluasi():
    badan = _badan(_src(), _EVAL_FN)
    assert _TULIS in badan, (
        "Tidak ada on_candidate di _evaluate_pair_body. Tanpa itu, kandidat "
        "hanya tercatat kalau berhasil commit — dan bot yang bukunya penuh "
        "berhenti mencatat sama sekali."
    )


def test_pencatatan_tidak_ada_lagi_di_commit():
    badan = _badan(_src(), _COMMIT_FN)
    assert _TULIS not in badan, (
        "on_candidate muncul lagi di _commit_qualified_entry_impl. Kandidat "
        "akan tercatat DUA KALI (evaluasi + commit), n menggelembung, dan "
        "setiap kalibrasi yang memakainya jadi terlalu percaya diri."
    )


def test_pencatatan_mendahului_gerbang_penolak():
    """
    TAHAP 2 (28 Sep 2026). Mencatat di ujung fungsi hanya menangkap kandidat
    yang LOLOS SEGALANYA. Saat pasar berbalik bearish dan gerbang menolak
    semuanya, jurnal berhenti di 651 baris — padahal bot punya 3 slot
    kosong, kas cukup, dan gerbang otak terbuka.

    Kita jadi buta persis ketika pertanyaannya paling berharga: apakah
    menolak semua kandidat itu benar? Tanpa catatan, yang ditolak tidak
    pernah dilabeli, jadi tidak pernah diukur.

    Pencatatan harus berada SESUDAH skor lengkap (audit snapshot) dan
    SEBELUM gerbang mana pun.
    """
    badan = _badan(_src(), _EVAL_FN)
    i_tulis = badan.index(_TULIS)
    assert "final_edge_score" in badan[:i_tulis], (
        "Pencatatan mendahului pengisian skor — fitur akan tercatat kosong "
        "dan kandidatnya tidak berguna untuk belajar."
    )
    assert 'decision="dinilai"' in badan, (
        "Penanda 'dinilai' hilang. Di titik pra-gerbang kita belum tahu "
        "nasib kandidat, dan menebaknya mencemari setiap analisis."
    )


def test_dua_titik_penulisan_dengan_penjaga_anti_ganda():
    """
    Ada dua blok on_candidate: pra-gerbang (utama) dan yang lama di ujung
    fungsi. Yang kedua HARUS dijaga oleh signal.candidate_id supaya tidak
    menulis kandidat yang sama dua kali — n ganda merusak setiap kalibrasi.
    """
    src = _src()
    n = src.count(_TULIS)
    assert n <= 2, f"Ada {n} panggilan on_candidate — terlalu banyak."
    assert src.count('not getattr(signal, "candidate_id", "")') >= n, (
        "Tidak setiap blok pencatatan dijaga penanda anti-ganda. Satu "
        "kandidat bisa tercatat dua kali dan n menggelembung."
    )


def test_pencatatan_sebelum_percabangan_defer_commit():
    """
    Harus mendahului `if defer_commit:` supaya KEDUA jalur — ranked dan
    langsung — sama-sama tercatat. Kalau ia di bawahnya, jalur ranked
    kehilangan seluruh kandidatnya.
    """
    badan = _badan(_src(), _EVAL_FN)
    assert badan.index(_TULIS) < badan.index("if defer_commit:"), (
        "Pencatatan berada SESUDAH percabangan defer_commit — jalur ranked "
        "tidak akan tercatat."
    )


def test_decision_bukan_commit_path():
    """
    Di titik evaluasi kita belum tahu apakah kandidat akan jadi posisi.
    Menandainya 'commit_path' adalah klaim yang belum tentu benar dan akan
    mencemari setiap analisis yang memakai field itu.
    """
    badan = _badan(_src(), _EVAL_FN)
    # H83: filter komentar sebelum cek
    _kode = chr(10).join(l for l in badan.splitlines() if not l.strip().startswith("#"))
    assert "commit_path" not in _kode, (
        "Penanda 'commit_path' muncul di titik evaluasi — itu klaim tentang "
        "nasib yang belum diketahui."
    )
    assert ('decision="dinilai"' in badan or 'decision="dievaluasi"' in badan)


def test_id_dipakai_ulang_bukan_dibangkitkan_baru():
    """Satu kandidat harus punya satu ID di jurnal, abort, dan posisi."""
    badan = _badan(_src(), _WRAPPER_FN)
    assert 'getattr(_sig, "candidate_id"' in badan, (
        "Pembungkus commit membangkitkan ID baru alih-alih memakai ID dari "
        "evaluasi. Catatan abort dan jurnal jadi dua kandidat berbeda, dan "
        "join di antaranya mustahil."
    )


def test_signal_menyimpan_id():
    badan = _badan(_src(), _EVAL_FN)
    assert re.search(r"signal\.candidate_id\s*=", badan), (
        "candidate_id tidak disimpan ke signal — ID tidak akan mengalir ke "
        "commit maupun ke posisi."
    )


def test_pencatatan_tidak_melempar_ke_jalur_entry():
    badan = _badan(_src(), _EVAL_FN)
    i = badan.index(_TULIS)
    blok = badan[max(0, i - 1500): i + 1800]
    assert "except Exception:" in blok, (
        "Pencatatan jurnal harus menelan semua error. Kegagalan mencatat "
        "tidak boleh menghentikan evaluasi atau entry."
    )
