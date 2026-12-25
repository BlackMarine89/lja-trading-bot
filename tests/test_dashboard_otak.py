"""
Dashboard pasca-perombakan + pengaman skrip reset — 25 Sep 2026.

DUA HAL YANG DIJAGA
════════════════════════════════════════════════════════════════════════
1. Panel yang menjelaskan proses keputusan RULE ENGINE tidak ikut
   dibundel. Bukan soal kerapian: `signals`, `conviction`, dan
   `entryquality` menjelaskan penilaian yang SUDAH TIDAK MEMUTUSKAN.
   Membacanya membuat orang mengira angka itu menjelaskan kenapa sebuah
   trade terjadi, padahal Hermes yang memutuskan.

2. Skrip reset MENOLAK berjalan saat bot hidup, dan tidak pernah
   menghapus sebelum arsipnya terverifikasi.

   Urutan salin -> verifikasi -> hapus tidak boleh dibalik. Arsip yang
   gagal ditulis tapi reset tetap jalan = data hilang permanen.
"""

from __future__ import annotations

import json
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# ══ DASHBOARD ═══════════════════════════════════════════════════════
def test_section_otak_terdaftar():
    from dashboard import server as S

    assert "otak" in S._BUNDLE_SECTIONS


@pytest.mark.parametrize("nama", [
    "signals", "conviction", "entryquality", "ml", "sectorcmd",
    "experiments", "shadow", "shortlane",
])
def test_panel_rule_engine_tidak_dibundel(nama):
    from dashboard import server as S

    assert nama not in S._BUNDLE_SECTIONS, (
        f"'{nama}' menjelaskan proses yang tidak lagi memutuskan"
    )


@pytest.mark.parametrize("nama", ["risk", "protection", "hardstop"])
def test_panel_keselamatan_tetap_ada(nama):
    """Yang menjaga modal tidak pernah dicabut."""
    from dashboard import server as S

    assert nama in S._BUNDLE_SECTIONS


def test_daftar_dicabut_terdokumentasi():
    """
    Section yang tidak ada di daftar putih pulang KOSONG tanpa error —
    dari sisi UI terlihat 'belum ada data'. Daftar tercabut yang eksplisit
    mencegah jam-jam pencarian sia-sia.
    """
    from dashboard import server as S

    assert S._SECTIONS_DICABUT
    assert not (set(S._SECTIONS_DICABUT) & set(S._BUNDLE_SECTIONS))


def test_panel_otak_punya_empat_jawaban():
    """Panel harus menjawab: siapa memutuskan, kenapa ditolak,
    apa bedanya dengan rule engine, hasilnya bagaimana."""
    from dashboard.brain_panel import build_brain_authority_panel

    d = build_brain_authority_panel()
    for k in ("wewenang", "penolakan", "bayangan", "hasil_hermes",
              "aliran_keputusan"):
        assert k in d, f"panel kehilangan '{k}'"


def test_panel_otak_tidak_melempar_saat_data_kosong(tmp_path, monkeypatch):
    from dashboard import brain_panel as BP

    monkeypatch.setattr(BP, "_REPO", str(tmp_path))
    monkeypatch.setattr(BP, "_p", lambda *a: os.path.join(str(tmp_path), *a))
    d = BP.build_brain_authority_panel()
    assert d["penolakan"]["kontrak_24j"] == 0


def test_penolakan_membedakan_kontrak_dan_pagar():
    """
    Penolakan KONTRAK berasal dari sisi Hermes; PAGAR dari batas bot.
    Mencampurnya membuat orang menyalahkan pihak yang salah.
    """
    from dashboard.brain_panel import _penolakan

    d = _penolakan()
    assert "kontrak_alasan" in d and "pagar_alasan" in d
    assert d["catatan"]


# ══ SKRIP RESET ═════════════════════════════════════════════════════
def _muat_skrip():
    import importlib.util

    p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "scripts", "arsip_dan_reset.py")
    spec = importlib.util.spec_from_file_location("arsip_dan_reset", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)          # type: ignore[union-attr]
    return m


def test_menolak_saat_bot_hidup(tmp_path, monkeypatch):
    m = _muat_skrip()
    live = tmp_path / "data" / "live"
    live.mkdir(parents=True)
    (live / "heartbeat.json").write_text(
        json.dumps({"updated_at": time.time(), "cycle": 1}), encoding="utf-8"
    )
    monkeypatch.setattr(m, "_REPO", str(tmp_path))
    hidup, _ = m._hidup()
    assert hidup is True


def test_heartbeat_basi_berarti_berhenti(tmp_path, monkeypatch):
    m = _muat_skrip()
    live = tmp_path / "data" / "live"
    live.mkdir(parents=True)
    (live / "heartbeat.json").write_text(
        json.dumps({"updated_at": time.time() - 9999}), encoding="utf-8"
    )
    monkeypatch.setattr(m, "_REPO", str(tmp_path))
    assert m._hidup()[0] is False


def test_gagal_memeriksa_dianggap_HIDUP(tmp_path, monkeypatch):
    """Gagal-tertutup: kalau tidak bisa memastikan, jangan reset."""
    m = _muat_skrip()
    live = tmp_path / "data" / "live"
    live.mkdir(parents=True)
    (live / "heartbeat.json").write_text("{rusak", encoding="utf-8")
    monkeypatch.setattr(m, "_REPO", str(tmp_path))
    assert m._hidup()[0] is True


def test_masukan_dan_pelajaran_dipertahankan():
    """
    Menghapus riwayat penolakan berarti membuang satu-satunya petunjuk
    kenapa bot jarang masuk posisi.
    """
    m = _muat_skrip()
    assert "data/analytics/brain_rejects.jsonl" in m.PERTAHANKAN
    assert "data/experiments/hermes_brain_decisions.jsonl" in m.PERTAHANKAN


def test_hasil_direset():
    m = _muat_skrip()
    semua = set(m.RESET_HAPUS) | set(m.RESET_KOSONGKAN_LIST)
    for f in ("data/trade_history.json", "data/paper_wallet_state.json",
              "data/live/closed_positions.json"):
        assert f in semua, f"{f} tidak ikut direset"


def test_tidak_ada_berkas_di_dua_daftar():
    """Sebuah berkas tidak boleh sekaligus dipertahankan dan dihapus."""
    m = _muat_skrip()
    reset = set(m.RESET_HAPUS) | set(m.RESET_KOSONGKAN_LIST)
    assert not (reset & set(m.PERTAHANKAN))


def test_mode_tinjau_default(tmp_path, monkeypatch):
    """Tanpa --lakukan, tidak boleh ada yang berubah."""
    m = _muat_skrip()
    monkeypatch.setattr(sys, "argv", ["arsip_dan_reset.py"])
    monkeypatch.setattr(m, "_REPO", str(tmp_path))
    (tmp_path / "data" / "live").mkdir(parents=True)
    (tmp_path / "data" / "live" / "heartbeat.json").write_text(
        json.dumps({"updated_at": 0}), encoding="utf-8"
    )
    assert m.main() == 0
    assert not (tmp_path / "data" / "archive").exists()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
