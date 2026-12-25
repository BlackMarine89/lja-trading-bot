"""
Keputusan exit Hermes.

KENAPA TES INI ADA
══════════════════════════════════════════════════════════════════════
Sampai 27 Sep 2026, Hermes punya WEWENANG menutup posisi tapi tidak punya
cara mengucapkannya: core/brain/exits.py, jalur BRAIN_EXIT di execution.py,
dan gerbang exit yang selalu aktif semuanya menunggu `action: "exit"` yang
tidak pernah ditulis siapa pun.

Ini pola ketiga yang sama di sesi ini — kemampuan dibangun di satu sisi
antarmuka lalu tidak pernah disambung di sisi lain, dan tidak ada yang
gagal dengan suara keras:
  1. on_outcome/on_label  : ada, tidak pernah dipanggil
  2. stop adaptif         : ada, fiturnya tidak pernah ditulis
  3. keputusan exit       : konsumennya ada, produsennya bisu

Yang dijaga di sini bukan cuma "exit keluar", tapi juga DUA HAL YANG TIDAK
BOLEH DILAKUKAN — karena keduanya bertabrakan dengan yang sudah terukur.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parent.parent / "scripts" / "hermes_brain_helpers.py"
_spec = importlib.util.spec_from_file_location("hbh", _SRC)
H = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(H)          # type: ignore[union-attr]

PASAR = {"regime_pasar": "SIDE", "breadth_ratio": 0.5}
HIJAU = {"macro_risk_level": "GREEN"}
MERAH = {"macro_risk_level": "RED"}


def _pos(pair="BTC/USDT", pnl=0.0, umur=1.0, health=0.7):
    return {"pair": pair, "pnl_pct": pnl, "umur_jam": umur,
            "health": health, "heat": "green", "entry": 100.0, "harga": 100.0}


# ── yang HARUS terjadi ───────────────────────────────────────────────
def test_tidak_ada_exit_karena_umur():
    """
    Ambang umur DIHAPUS atas permintaan pemilik, dan alasannya kuat:
    48 jam dipilih dari intuisi, sementara perputaran posisi nyata 1-3 jam,
    jadi ia tidak akan pernah menyala. Angka tebakan yang menggantikannya
    hanya memindahkan kesalahan yang sama.

    Ambang umur baru boleh masuk KALAU ia dihitung dari distribusi umur
    dan kemajuan posisi yang nyata — bukan dikarang lagi.
    """
    for umur in (1, 12, 48, 100, 500):
        for pnl in (-0.5, 0.0, 0.3, 0.9):
            out = H.keputusan_exit([_pos(pnl=pnl, umur=umur)], HIJAU, PASAR)
            assert out == [], (
                f"Posisi ditutup karena umur {umur}j di {pnl}% — ambang "
                f"tebakan masuk kembali diam-diam."
            )


def test_makro_merah_dan_rugi_dikeluarkan():
    out = H.keputusan_exit([_pos(pnl=-2.0, umur=3)], MERAH, PASAR)
    assert len(out) == 1
    assert "RED" in out[0]["reason"]


def test_exit_punya_candidate_id_unik():
    """Kontrak menolak candidate_id kosong — anti-duplikat mustahil tanpanya."""
    out = H.keputusan_exit(
        [_pos(pair="BTC/USDT", pnl=-1.0), _pos(pair="ETH/USDT", pnl=-1.0)],
        MERAH, PASAR)
    ids = [d["candidate_id"] for d in out]
    assert len(ids) == 2 and len(set(ids)) == 2
    assert all(i.strip() for i in ids)


# ── yang TIDAK BOLEH terjadi ─────────────────────────────────────────
def test_pemenang_tidak_pernah_ditutup():
    """
    Beli-dan-tahan (+24,4%) mengalahkan semua pita (+1,3-1,8%). Menutup
    posisi yang sedang menang adalah kesalahan yang justru sudah kita ukur.
    """
    for pnl in (2.0, 5.0, 12.0, 40.0):
        for umur in (1, 24, 60, 200):
            out = H.keputusan_exit([_pos(pnl=pnl, umur=umur)], HIJAU, PASAR)
            assert out == [], (
                f"Posisi menang {pnl}% pada {umur} jam ditutup. Tidak boleh "
                f"ada aturan ambil-untung di sini."
            )


def test_rugi_kecil_tidak_ditutup():
    """
    Stop 3% terbukti terlalu ketat (di dalam derau). Hermes tidak boleh
    menambahkan stop kedua di atas stop lokal.
    """
    for pnl in (-1.5, -2.5, -4.0):
        out = H.keputusan_exit([_pos(pnl=pnl, umur=5)], HIJAU, PASAR)
        assert out == [], f"rugi {pnl}% ditutup — ini stop kedua terselubung"


def test_posisi_muda_tanpa_gerak_tidak_ditutup():
    out = H.keputusan_exit([_pos(pnl=0.2, umur=5)], HIJAU, PASAR)
    assert out == []


def test_makro_merah_tapi_untung_tidak_ditutup():
    out = H.keputusan_exit([_pos(pnl=3.0, umur=5)], MERAH, PASAR)
    assert out == [], "makro RED tidak boleh memotong pemenang"


# ── ketahanan ────────────────────────────────────────────────────────
def test_tanpa_posisi_tidak_ada_exit():
    assert H.keputusan_exit([], HIJAU, PASAR) == []
    assert H.keputusan_exit(None, HIJAU, PASAR) == []


def test_posisi_rusak_dilewati_bukan_meledak():
    out = H.keputusan_exit(
        [{"pair": "", "pnl_pct": -1.0}, {"pair": "OK/USDT", "pnl_pct": -1.0}],
        MERAH, PASAR)
    assert len(out) == 1 and out[0]["pair"] == "OK/USDT"


def test_umur_label_diurai():
    assert H._umur_jam({"age_label": "10h59m"}) == pytest.approx(10.98, abs=0.02)
    assert H._umur_jam({"age_label": "45m"}) == pytest.approx(0.75, abs=0.02)
    assert H._umur_jam({"age_label": ""}) == 0.0
    assert H._umur_jam({}) == 0.0
