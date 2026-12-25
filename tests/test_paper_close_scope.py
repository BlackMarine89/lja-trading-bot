"""
Penutupan posisi paper harus berada di scope yang benar — 25 Sep 2026.

CACAT YANG DITUTUP, DAN SIAPA YANG MEMBUATNYA
════════════════════════════════════════════════════════════════════════
Saya menyisipkan blok `tandai_terpakai` memakai pencocokan teks dengan
indentasi 16 spasi. Ia mendarat tepat setelah `pos.exit_reason` yang
berindentasi 20 spasi, sehingga KELUAR dari blok `if exit_reason:`.

Akibatnya seluruh baris sesudahnya — yang berindentasi 20 spasi — masuk
ke dalam `except Exception:` milik blok sisipan itu:

    self._balance += current * pos.qty - fee_sell   <- TETAP jalan
    ...
    try:                          <- sisipan salah indentasi
        _bx = ...                 <- tidak pernah melempar
    except Exception:
        pass
        pos.closed_at = ...       <- MASUK ke except
        self._paper_pnl += pnl    <- MASUK
        closed.append(pos)        <- MASUK
        remove_position(...)      <- MASUK

Blok `try` itu tidak pernah melempar, jadi `except` tidak pernah
dijalankan: **posisi tidak pernah benar-benar ditutup.** Kas tetap
dikredit tiap siklus sementara posisinya bertahan di buku.

Akibatnya ekuitas paper bertambah tiap siklus tanpa satu pun trade
tercatat. `realized_pnl` dan `total_trades` tetap 0 — dua angka

Python menerima struktur itu tanpa error. Satu-satunya yang menangkapnya
adalah angka yang mustahil.

PELAJARANNYA
────────────────────────────────────────────────────────────────────────
Jangan menyisipkan kode ke dalam blok berindentasi dengan pencocokan
teks. Gunakan pengeditan yang sadar konteks, dan verifikasi strukturnya
sesudahnya — bukan hanya `py_compile`, karena kode yang salah scope tetap
kompilasi dengan bersih.
"""

from __future__ import annotations

import ast
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_SRC = Path(__file__).resolve().parents[1] / "execution.py"


def _pohon() -> ast.AST:
    return ast.parse(_SRC.read_text(encoding="utf-8"))


class _Pelacak(ast.NodeVisitor):
    """Catat baris pemanggilan tertentu yang berada di dalam ExceptHandler."""

    def __init__(self, cocok) -> None:
        self.cocok = cocok
        self.temuan: list[int] = []
        self._dalam_except = 0

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        self._dalam_except += 1
        self.generic_visit(node)
        self._dalam_except -= 1

    def visit_Call(self, node: ast.Call) -> None:
        if self._dalam_except and self.cocok(node):
            self.temuan.append(node.lineno)
        self.generic_visit(node)


def _panggilan_atribut(nama_objek: str, atribut: str):
    def _c(node: ast.Call) -> bool:
        f = node.func
        return (
            isinstance(f, ast.Attribute)
            and f.attr == atribut
            and isinstance(f.value, ast.Name)
            and f.value.id == nama_objek
        )

    return _c


# ══ inti cacatnya ═══════════════════════════════════════════════════
def test_closed_append_tidak_di_dalam_except():
    """
    `closed.append(pos)` adalah yang menandai posisi benar-benar ditutup.
    Kalau ia hanya jalan saat exception, posisi tidak pernah keluar dari
    buku sementara kas terus dikredit.
    """
    v = _Pelacak(_panggilan_atribut("closed", "append"))
    v.visit(_pohon())
    assert not v.temuan, (
        f"closed.append(pos) berada di dalam except pada baris {v.temuan} — "
        "posisi tidak akan pernah ditutup"
    )


def test_trade_log_append_tidak_di_dalam_except():
    v = _Pelacak(_panggilan_atribut("self", "_trade_log"))
    v.visit(_pohon())
    assert not v.temuan


def test_pos_closed_at_tidak_sejajar_dengan_pass():
    """
    Bentuk PERSIS dari cacat yang terjadi: `pass` dan `pos.closed_at`
    berada pada indentasi YANG SAMA, artinya keduanya di dalam
    `except`. Yang benar adalah `pos.closed_at` DEDENT keluar darinya.

        RUSAK                       BENAR
        except Exception:           except Exception:
            pass                        pass
            pos.closed_at = ...     pos.closed_at = ...
    """
    baris = _SRC.read_text(encoding="utf-8").split("\n")
    for i, b in enumerate(baris[:-1]):
        if b.strip() != "pass":
            continue
        ind_pass = len(b) - len(b.lstrip())
        # baris bermakna berikutnya
        j = i
        while j < len(baris) - 1:
            j += 1
            if baris[j].strip() and not baris[j].strip().startswith("#"):
                break
        if "pos.closed_at" not in baris[j]:
            continue
        ind_next = len(baris[j]) - len(baris[j].lstrip())
        assert ind_next < ind_pass, (
            f"baris {j + 1}: pos.closed_at sejajar dengan 'pass' di baris "
            f"{i + 1} — keduanya di dalam except, posisi tidak akan ditutup"
        )


# ══ penanda exit otak tetap ada di KEDUA jalur tutup ════════════════
def test_penanda_exit_otak_di_kedua_jalur():
    """
    Penutupan simulasi, penutupan penuh, dan sebagian semuanya menandai. Tanpa penanda di salah satunya, satu
    perintah exit Hermes dieksekusi berulang tiap siklus.
    """
    src = _SRC.read_text(encoding="utf-8")
    assert src.count("_be.tandai_terpakai") == 4


def test_penanda_tidak_menelan_baris_sesudahnya():
    """
    Setiap blok penanda harus diikuti `pos.closed_at` pada indentasi YANG
    SAMA dengan `try:`-nya — bukan lebih dalam.
    """
    baris = _SRC.read_text(encoding="utf-8").split("\n")
    for i, b in enumerate(baris):
        if "_be.tandai_terpakai" not in b:
            continue
        # cari 'try:' pembuka di atasnya
        j = i
        while j > 0 and baris[j].strip() != "try:":
            j -= 1
        indent_try = len(baris[j]) - len(baris[j].lstrip())
        # cari baris bermakna pertama setelah blok except/pass
        k = i
        while k < len(baris) - 1:
            k += 1
            s = baris[k].strip()
            if not s or s.startswith("#"):
                continue
            if s in ("pass",) or s.startswith("except"):
                continue
            break
        indent_after = len(baris[k]) - len(baris[k].lstrip())
        assert indent_after <= indent_try, (
            f"baris {k + 1} ('{baris[k].strip()[:40]}') berindentasi lebih "
            f"dalam dari try: di baris {j + 1} — ia tertelan blok penanda"
        )


# ══ pengaman akuntansi ══════════════════════════════════════════════
def test_kredit_kas_dan_penutupan_di_blok_yang_sama():
    """
    `self._balance += ...` (kredit kas saat exit) dan `closed.append(pos)`
    harus dijalankan oleh kondisi yang sama.

    Kalau kredit jalan tapi penutupan tidak, kas bertambah tiap siklus
    tanpa posisi pernah keluar dari buku.
    """
    src = _SRC.read_text(encoding="utf-8")
    i_kredit = src.find("self._balance += current * pos.qty - fee_sell")
    i_closed = src.find("closed.append(pos)", i_kredit)
    assert i_kredit > 0 and i_closed > i_kredit

    potongan = src[i_kredit:i_closed]
    # Tidak boleh ada dedent ke indentasi < 20 di antara keduanya:
    # itu tanda blok penutup keluar dari scope kredit.
    for b in potongan.split("\n")[1:]:
        if not b.strip() or b.strip().startswith("#"):
            continue
        indent = len(b) - len(b.lstrip())
        assert indent >= 20, (
            f"dedent ke {indent} spasi antara kredit kas dan penutupan "
            f"posisi: '{b.strip()[:50]}'"
        )


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
