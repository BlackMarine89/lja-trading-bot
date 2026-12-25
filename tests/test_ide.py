import json
import time

import pytest

from core.brain import v2_ide as vi
from core.brain import v2_office as of


@pytest.fixture(autouse=True)
def _tmp(tmp_path, monkeypatch):
    from core.brain import v2_memory as vm
    monkeypatch.setattr(vm, "DB_PATH", str(tmp_path / "m.db"))
    monkeypatch.setattr(of, "OVERRIDE_PATH", str(tmp_path / "ov.json"))
    monkeypatch.setattr(of, "SCHED_PATH", str(tmp_path / "sch.json"))
    monkeypatch.setattr(vi, "LOG", tmp_path / "ide.jsonl")
    monkeypatch.setenv("IDE_MODE", "on")
    of._siap.clear()


def _tanya(ide_json, ketua_json):
    def f(daftar, system, timeout=70, **kw):
        return [{"ok": True, "json": ide_json if "Tugasmu" in daftar[0][1] else ketua_json}]
    return f


IDE = {"ide": "Gerbang net RR terlalu longgar karena pita 1-1,5 rugi di bayangan, usul naikkan sedikit.", "kategori": "parameter", "alasan": "bayangan RR 1-1,5 rata -8%"}


def test_ide_diterima_diteruskan_ke_usulan_dan_menjadi_ingatan():
    k = {"putusan": "terima", "balasan": "Bagus, saya ajukan ke dewan.", "usulan": {"param": "veto_threshold", "nilai": 0.8, "judul": "naikkan veto", "alasan": "x", "risiko": "y"}}
    eid = vi.satu_ide(tanya=_tanya(IDE, k), pilih=lambda: "analis_pasar|deepseek-v4-pro:0813")
    assert eid > 0
    rec = vi.terbaru(1)[0]
    assert rec["status"] == "diterima" and rec["diteruskan"] == ["usulan parameter veto_threshold"]
    assert of._q("SELECT status FROM usulan WHERE param='veto_threshold'", one=True)["status"] == "menunggu"
    ev = of.peristiwa_sejak(0)
    assert ev[-1]["jenis"] == "ide" and "[DITERIMA]" in ev[-1]["teks_b"]
    assert "Ide saya ke Ketua" in of.ingatan_terbaru("analis_pasar|deepseek-v4-pro:0813", 5)[0]["teks"]


def test_ide_ditolak_tidak_membuat_usulan_dan_ide_mirip_dilewati():
    k = {"putusan": "tolak", "balasan": "Datanya belum cukup.", "usulan": {"param": "veto_threshold", "nilai": 0.8}}
    pil = lambda: "penantang|gpt-oss:20b"
    assert vi.satu_ide(tanya=_tanya(IDE, k), pilih=pil) > 0
    assert of._q("SELECT id FROM usulan", one=True) is None
    assert vi.satu_ide(sekarang=time.time() + 3 * 3600, tanya=_tanya(IDE, k), pilih=pil) == 0      # ide sama diulang -> dilewati


def test_laju_jeda_dan_batas_harian():
    k = {"putusan": "tunda", "balasan": "Bawa ke rapat."}
    pil = lambda: "penantang|gpt-oss:20b"
    ide2 = {"ide": "Tambahkan pengecekan likuiditas orderbook sebelum penantang menolak entry kecil.", "kategori": "proses", "alasan": "pengalaman"}
    assert vi.satu_ide(tanya=_tanya(IDE, k), pilih=pil) > 0
    assert vi.satu_ide(sekarang=time.time() + 60, tanya=_tanya(ide2, k), pilih=pil) == 0           # jeda 90 menit belum lewat
    assert "ditunda" in vi.blok_agenda()


def test_pilih_karyawan_bukan_ketua_dan_adil():
    a = vi.pilih_karyawan()
    assert a and not a.startswith(("ketua|", "auditor|"))
