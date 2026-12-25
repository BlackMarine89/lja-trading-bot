"""
Tes uji null (kontrol acak).

Uji null yang bias adalah hal paling berbahaya yang bisa dibangun di sini:
ia memberi izin resmi untuk percaya pada sesuatu yang tidak ada. Karena itu
yang dijaga bukan cuma aritmatikanya, tapi juga bahwa null memakai fungsi
penilaian yang SAMA PERSIS dengan jalur nyata.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parent.parent / "scripts" / "kontrol_acak.py"
_spec = importlib.util.spec_from_file_location("kontrol_acak", _SRC)
ka = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ka)          # type: ignore[union-attr]


def test_memakai_fungsi_penilaian_yang_sama():
    """
    Null harus memanggil nilai_jalur milik pelabel nyata, bukan salinan.
    Dua implementasi akan menyimpang diam-diam dan membuat perbandingannya
    tidak sah tanpa ada yang menyadari.
    """
    import importlib.util as iu
    src = Path(__file__).resolve().parent.parent / "scripts" / "label_path_kandidat.py"
    spec = iu.spec_from_file_location("lp_ref", src)
    lp_ref = iu.module_from_spec(spec)
    spec.loader.exec_module(spec and lp_ref)  # type: ignore[union-attr]

    assert ka.lp.nilai_jalur.__code__.co_code == lp_ref.nilai_jalur.__code__.co_code, (
        "kontrol_acak memakai penilaian jalur yang berbeda dari pelabel nyata."
    )


# ── ringkas() ────────────────────────────────────────────────────────
def test_ekspektasi_asimetris_lebih_tinggi_walau_win_rate_rendah():
    """Inti pelajaran hari ini: win rate bukan tujuan."""
    # 47,3% menang pada pita 3/6
    asim = ka.ringkas(["target"] * 473 + ["stop"] * 527, 3.0, 6.0)
    # 61,8% menang pada pita 3/3
    sim = ka.ringkas(["target"] * 618 + ["stop"] * 382, 3.0, 3.0)

    assert sim["base_rate"] > asim["base_rate"], "win rate simetris harus lebih tinggi"
    assert asim["ekspektasi_pct"] > sim["ekspektasi_pct"], (
        "Pita asimetris harus menang pada EKSPEKTASI meski kalah win rate. "
        "Kalau tidak, alat ini memihak perasaan sering benar."
    )
    assert asim["ekspektasi_pct"] == pytest.approx(1.257, abs=0.01)
    assert sim["ekspektasi_pct"] == pytest.approx(0.708, abs=0.01)


def test_ambigu_dan_belum_dibuang_dari_base_rate():
    """Kasus tak terselesaikan tidak boleh diam-diam dihitung sebagai kalah."""
    r = ka.ringkas(["target", "stop", "ambigu", "belum", "ambigu"], 3.0, 6.0)
    assert r["n"] == 2, "hanya target/stop yang masuk hitungan"
    assert r["base_rate"] == pytest.approx(0.5)
    assert r["dibuang_ambigu"] == 2
    assert r["belum"] == 1


def test_biaya_dikurangkan():
    r = ka.ringkas(["target"] * 100, 3.0, 6.0)
    assert r["ekspektasi_pct"] == pytest.approx(6.0)
    assert r["ekspektasi_bersih_pct"] == pytest.approx(6.0 - ka.BIAYA_PCT)


def test_kosong_tidak_mengarang():
    assert ka.ringkas([], 3.0, 6.0) == {"n": 0}
    assert ka.ringkas(["ambigu", "belum"], 3.0, 6.0) == {"n": 0}


def test_semua_kalah_ekspektasi_negatif():
    r = ka.ringkas(["stop"] * 50, 3.0, 6.0)
    assert r["base_rate"] == 0.0
    assert r["ekspektasi_pct"] == pytest.approx(-3.0)
