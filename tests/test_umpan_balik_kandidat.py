"""
Umpan balik hasil -> kandidat harus terpasang di KEDUA jalur tutup posisi.

KENAPA TES INI ADA
══════════════════════════════════════════════════════════════════════
Dua kegagalan berbeda pernah terjadi di blok penutupan posisi ini:

1. 27 Sep 2026 — ai_journal.on_outcome() ada sejak awal tapi TIDAK PERNAH
   dipanggil. 30.636 kandidat tercatat dengan outcome=null selamanya, dan
   Hermes tidak punya satu pun umpan balik untuk belajar.

2. 25 Sep 2026 — sisipan di blok yang sama dipasang pada indentasi yang
   salah, sehingga pos.closed_at, self._paper_pnl, closed.append(pos) dan
   remove_position() ikut tertelan ke dalam blok `except`. try tidak pernah
   melempar -> posisi tidak pernah benar-benar tutup, sementara saldo
   dikredit ulang tiap siklus. py_compile lolos:
   indentasi yang salah tetap Python yang sah, hanya semantiknya lain.

Karena itu tes ini menjaga DUA hal: hooknya ada, dan indentasinya benar.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

EXEC = Path(__file__).resolve().parent.parent / "execution.py"
MAIN = Path(__file__).resolve().parent.parent / "main.py"

_HOOK = "catat_hasil("

# DETEKTOR JALUR TUTUP — diganti 30 Sep 2026.
#
# Dulu: "closed.append(pos)". Proksi itu MELEWATKAN satu jalur penuh.
# force_deadlock_exit() menutup posisi lengkap (pnl, exit_price, closed_at,
# log [REALIZED_PNL_RECORDED]) lalu `return pos` — ia tidak pernah
# memanggil closed.append(). Jadi tes ini menghitung 2 jalur, melihat 2
# hook, dan LULUS — sementara jalur ketiga diam-diam tidak punya hook dan
# kandidatnya ber-"outcome": null selamanya.
#
# Itu kelas kegagalan yang paling berbahaya: tes yang memberi rasa aman
# palsu. Sekarang detektornya `pos.closed_at = ` — setiap penutupan yang
# sungguhan menyetelnya, bagaimana pun posisinya dikembalikan.
_TUTUP = "pos.closed_at = "


def _baris(p: Path) -> list[str]:
    return p.read_text(encoding="utf-8").splitlines()


def _indent(s: str) -> int:
    return len(s) - len(s.lstrip())


def test_modul_jembatan_ada():
    mod = EXEC.parent / "core" / "ai_journal" / "outcome_hook.py"
    assert mod.is_file(), (
        "core/ai_journal/outcome_hook.py hilang — tanpa itu hasil trade "
        "tidak pernah sampai ke jurnal kandidat dan Hermes buta lagi."
    )


def test_hook_terpasang_di_semua_jalur_tutup():
    baris = _baris(EXEC)
    n_tutup = sum(1 for b in baris if _TUTUP in b and not b.lstrip().startswith("#"))
    n_hook = sum(1 for b in baris if _HOOK in b and not b.lstrip().startswith("#"))

    assert n_tutup >= 3, (
        f"Hanya {n_tutup} jalur penutupan posisi ditemukan (diharapkan 3: "
        f"paper, live check_positions, dan force_deadlock_exit). Struktur "
        f"execution.py berubah — perbarui tes ini, JANGAN turunkan angkanya "
        f"tanpa memeriksa jalur mana yang hilang."
    )
    assert n_hook == n_tutup, (
        f"Ada {n_tutup} jalur tutup posisi tapi {n_hook} panggilan catat_hasil. "
        f"Setiap jalur tutup HARUS mengirim hasilnya ke jurnal — kalau satu "
        f"jalur terlewat, sebagian trade tidak pernah berlabel dan kalibrasi "
        f"belajar dari sampel yang bias."
    )


def test_hook_tidak_lebih_dangkal_dari_penutupan():
    """
    Inti pelajaran 25 Sep: indentasi yang salah tidak membuat Python error,
    ia hanya memindahkan kode ke blok lain. Hook yang lebih dangkal dari
    closed.append(pos) berarti ia sudah keluar dari cabang penutupan.
    """
    baris = _baris(EXEC)
    idx_tutup = [i for i, b in enumerate(baris)
                 if _TUTUP in b and not b.lstrip().startswith("#")]

    # Jendela 80 baris, bukan 20. Di force_deadlock_exit hook-nya duduk ~63
    # baris setelah pos.closed_at karena ada beberapa log [REALIZED] dan
    # pencatatan latensi di antaranya — jarak itu sah, bukan tanda salah
    # tempat. Yang dijaga tes ini tetap indentasinya (di bawah), karena
    # ITU yang menentukan hook ada di dalam cabang penutupan atau tidak.
    _JENDELA = 80

    for i in idx_tutup:
        indent_tutup = _indent(baris[i])
        hook_i = next(
            (j for j in range(i + 1, min(i + 1 + _JENDELA, len(baris)))
             if _HOOK in baris[j] and not baris[j].lstrip().startswith("#")),
            None,
        )
        assert hook_i is not None, (
            f"Tidak ada catat_hasil() dalam {_JENDELA} baris setelah "
            f"'{_TUTUP}' di baris {i+1}. Jalur tutup ini tidak mengirim "
            f"hasilnya ke jurnal — kandidatnya akan ber-outcome null selamanya."
        )
        assert _indent(baris[hook_i]) >= indent_tutup, (
            f"catat_hasil() di baris {hook_i+1} indentasinya "
            f"({_indent(baris[hook_i])}) lebih dangkal dari "
            f"'{_TUTUP}' di baris {i+1} ({indent_tutup}). "
            f"Itu berarti ia sudah KELUAR dari cabang penutupan posisi — "
            f"persis kelas bug 25 Sep yang membuat saldo paper meledak."
        )


def test_candidate_id_ditempelkan_ke_posisi():
    """Tanpa kunci join ini, on_outcome tidak punya apa pun untuk disambungkan."""
    src = MAIN.read_text(encoding="utf-8")
    assert re.search(r'setattr\(\s*pos\s*,\s*["\']candidate_id["\']', src), (
        "candidate_id tidak lagi ditempelkan ke posisi di main.py. "
        "Tanpa itu hasil trade tidak bisa dikembalikan ke kandidat asalnya "
        "dan seluruh rantai belajar putus di mata rantai pertama."
    )


def test_hook_tidak_pernah_melempar_ke_pemanggil():
    """Jurnal advisory tidak boleh menjatuhkan penutupan posisi."""
    src = (EXEC.parent / "core" / "ai_journal" / "outcome_hook.py").read_text(
        encoding="utf-8"
    )
    assert "except Exception:" in src, (
        "outcome_hook.catat_hasil harus menelan semua error. Kegagalan "
        "pencatatan tidak boleh menyentuh jalur uang."
    )
    if "raise" in src:
        pytest.fail(
            "outcome_hook.py memuat 'raise' — hook pencatatan tidak boleh "
            "melempar ke jalur penutupan posisi."
        )
