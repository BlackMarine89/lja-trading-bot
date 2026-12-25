import json

import pytest

from core.brain import v2_python as vp


@pytest.fixture
def py(tmp_path, monkeypatch):
    monkeypatch.setattr(vp, "BERKAS", tmp_path / "py.json")
    monkeypatch.setattr(vp, "_STATE", {"terapan": False, "blok_ts": 0.0, "mtime": 0.0, "dipasang": set()})
    for k in vp.SETELAN:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TANGGA_JUAL_1", "30")
    monkeypatch.setenv("PY_SETEL_MODE", "on")
    return vp


ALASAN = "efisiensi exit 47%, puncak sering terlewat"


def test_setel_dijepit_dan_langkah_maks(py):
    r = py.setel([{"param": "TANGGA_JUAL_1", "nilai": 99, "alasan": ALASAN}], sekarang=1000.0)
    assert r[0]["status"] == "diterapkan" and r[0]["baru"] == 37.5          # 25% rentang 20-50 = 7,5
    assert py.nilai("TANGGA_JUAL_1") == 37.5


def test_pagar_ketua(py):
    r = py.setel([{"param": "COST_HARD_SL_MIN_PCT", "nilai": 2, "alasan": ALASAN},          # pagar inti: bukan setelan Python
                  {"param": "TANGGA_JUAL_2", "nilai": 50, "alasan": "x"},                   # alasan terlalu pendek
                  {"param": "TRAIL_IMPAS_PCT", "nilai": 2.0, "alasan": ALASAN},
                  {"param": "TRAIL_MIN_LOCK_PCT", "nilai": 2.8, "alasan": ALASAN}], sekarang=1000.0)
    st = [x["status"] for x in r]
    assert st[0].startswith("ditolak") and st[1].startswith("ditolak") and st[2] == "diterapkan" and st[3] == "diterapkan"
    r2 = py.setel([{"param": "TRAIL_IMPAS_PCT", "nilai": 1.2, "alasan": ALASAN}], sekarang=2000.0)   # < 6 jam
    assert r2[0]["status"].startswith("ditolak")
    r3 = py.setel([{"param": "TRAIL_IMPAS_PCT", "nilai": 1.2, "alasan": ALASAN}], sekarang=1000.0 + 7 * 3600)
    assert r3[0]["status"] == "diterapkan"


def test_kembalikan_dan_sinkron_antar_proses(py, monkeypatch):
    py.setel([{"param": "TANGGA_JUAL_1", "nilai": 35, "alasan": ALASAN}], sekarang=1000.0)
    assert py.nilai("TANGGA_JUAL_1") == 35
    # proses lain (dashboard) menghapus setelan dari berkas -> bot memulihkan bawaan pada sinkron berikutnya
    d = json.loads(py.BERKAS.read_text())
    d["nilai"] = {}
    py.BERKAS.write_text(json.dumps(d))
    py.sinkron(paksa=True)
    assert py.nilai("TANGGA_JUAL_1") == 30.0


def test_blok_dan_status(py):
    b = py.blok_ketua(paksa=True)
    assert "KARYAWAN PYTHON" in b and "setel_python" in b and "TANGGA_JUAL_1" in b
    assert py.blok_ketua() != ""                                             # belum terkirim ke Ketua: tetap ditawarkan
    py.tandai_terkirim()
    assert py.blok_ketua() == ""                                             # hemat token: tidak tiap siklus
    s = py.status()
    assert s["atasan"] == "Ketua" and any(t["id"] == "tangga" for t in s["tugas"])
    kunci = {x["param"]: x["boleh_ketua"] for t in s["tugas"] for x in t["setelan"]}
    assert kunci["COST_HARD_SL_MIN_PCT"] is False and kunci["TANGGA_JUAL_1"] is True


def test_mode_off(py, monkeypatch):
    monkeypatch.setenv("PY_SETEL_MODE", "off")
    assert py.setel([{"param": "TANGGA_JUAL_1", "nilai": 35, "alasan": ALASAN}]) == []
