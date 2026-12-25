"""
Setiap kandidat yang dicatat HARUS bisa dilabeli.

═══════════════════════════════════════════════════════════════════════
KEJADIAN 28 Sep 2026
═══════════════════════════════════════════════════════════════════════
Jalur pencatatan H75f (main.py, hermes_brain_poll) menulis 16.535 rekaman
tanpa mengirim `entry=`. Akibatnya entry_price kosong pada 32,5% isi
jurnal.

Pelabel kontrafaktual dan sapu pita keduanya menyaring `ref > 0`, jadi
seluruh rekaman itu MUSTAHIL diberi hasil. Volume tanpa informasi.

Biayanya baru terasa saat dibutuhkan: pasar berbalik bearish — rezim yang
belum pernah kita punya datanya — tapi sapu kunci-profit tetap memakai 846
kandidat lama dari jendela NAIK, karena kandidat jendela turun semuanya
tanpa harga acuan. Uji yang paling kita butuhkan jadi tidak bisa jalan,
dan hasilnya terlihat seperti "konsisten dengan run sebelumnya" padahal
itu literal data yang sama.

Kandidat tanpa harga acuan bukan sekadar kurang lengkap — ia tidak bisa
diukur, jadi ia tidak bisa mengajari apa pun.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

MAIN = Path(__file__).resolve().parent.parent / "main.py"


def _panggilan_on_candidate(src: str) -> list[str]:
    """Potong setiap blok argumen on_candidate(...) dari sumber."""
    out = []
    for m in re.finditer(r"on_candidate\(", src):
        i = m.end()
        depth = 1
        j = i
        while j < len(src) and depth:
            if src[j] == "(":
                depth += 1
            elif src[j] == ")":
                depth -= 1
            j += 1
        out.append(src[i:j])
    return out


def test_setiap_pencatatan_mengirim_harga_acuan():
    """
    Tanpa `entry=`, kandidatnya tidak akan pernah punya hasil terukur —
    dan kita tidak akan tahu sampai saat kita membutuhkannya.
    """
    blok = _panggilan_on_candidate(MAIN.read_text(encoding="utf-8"))
    assert blok, "tidak ada panggilan on_candidate di main.py"
    tanpa = [i for i, b in enumerate(blok) if "entry=" not in b]
    assert tanpa == [], (
        f"{len(tanpa)} panggilan on_candidate tidak mengirim entry= "
        f"(indeks {tanpa}). Kandidat tanpa harga acuan tidak bisa dilabeli, "
        f"jadi tidak bisa diukur, jadi tidak bisa mengajari apa pun."
    )


def test_setiap_pencatatan_punya_pair_dan_decision():
    blok = _panggilan_on_candidate(MAIN.read_text(encoding="utf-8"))
    for i, b in enumerate(blok):
        assert "pair=" in b, f"panggilan #{i} tanpa pair="
        assert "decision=" in b, f"panggilan #{i} tanpa decision="


def test_tidak_ada_penanda_commit_path_di_titik_awal():
    """
    'commit_path' adalah klaim bahwa kandidat sampai ke commit. Di titik
    pencatatan mana pun sebelum commit, klaim itu belum tentu benar.
    """
    src = MAIN.read_text(encoding="utf-8")
    for b in _panggilan_on_candidate(src):
        assert '"commit_path"' not in b, (
            "Penanda 'commit_path' dipakai di titik yang belum tahu nasib "
            "kandidatnya — itu mencemari setiap analisis yang memakainya."
        )


def test_pelabel_menolak_kandidat_tanpa_harga():
    """
    Sisi pelabel harus TETAP menolak kandidat tanpa harga acuan. Kalau ia
    dilonggarkan agar 'tidak ada yang terbuang', ia akan mengarang acuan —
    dan label karangan lebih buruk daripada tidak ada label.
    """
    import importlib.util
    src = Path(__file__).resolve().parent.parent / "scripts" / "label_kandidat.py"
    spec = importlib.util.spec_from_file_location("lk_ref", src)
    lk = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lk)          # type: ignore[union-attr]
    assert lk.forward_return_pct(0, 100.0, "long") is None
    assert lk.forward_return_pct(None, 100.0, "long") is None
