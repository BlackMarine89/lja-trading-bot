import json
import os

import pytest

from core.brain import jev_shadow as s

T0 = 1_800_000_000.0


@pytest.fixture(autouse=True)
def _setelan_bawaan(monkeypatch):
    for k in list(os.environ):
        if k.startswith("JEV_SHADOW"):
            monkeypatch.delenv(k)


def _pasar(px=100.0):
    return lambda: {"AAAUSDT": {"harga": px, "ramai": 9e9, "chg24": 1.0, "funding": 0.01}, "BBBUSDT": {"harga": px, "ramai": 8e9, "chg24": -1.0, "funding": 0.01}}


def _tanya(nilai=None, porsi=1.0, tutup=0.1):
    """nilai: {"long_0": 0.8}; pertanyaan entry lain dijawab 0,1."""
    def f(state, q, timeout=None):
        return {k: {"score": porsi} if k.startswith("porsi") else {"noul": tutup if k.startswith("tutup") else (nilai or {}).get(k, 0.1)} for k in q}
    return f


def _langkah(d, px=100.0, tanya=None, t=T0):
    return s.langkah(str(d), tanya=tanya or _tanya(), pasar=_pasar(px), teknikal=lambda x: "tek", sekarang=t)


def test_entry_tanpa_syarat_bot_memilih_arah_tertinggi(tmp_path):
    st = _langkah(tmp_path, tanya=_tanya({"long_0": 0.6, "short_0": 0.75, "long_1": 0.49}))
    assert [(p["pair"], p["arah"]) for p in st["buka"]] == [("AAA/USDT", "short")]
    p = st["buka"][0]
    assert p["porsi"] == 0.12 and p["notional"] == pytest.approx(120) and "sl" not in p
    assert st["hitung"] == {"scan": 1, "dinilai": 2, "setuju": 1, "dibuka": 1, "lewat_modal": 0}
    assert st["scan_terakhir"][0] == {"pair": "AAA/USDT", "arah": "short", "jev": 0.75}


def test_scan_mengikuti_jadwal_dan_pair_dipegang_tidak_ditanya(tmp_path):
    ditanya = []

    def tanya(state, q, timeout=None):
        ditanya.append(sorted(q))
        return _tanya({"long_0": 0.9})(state, q)
    _langkah(tmp_path, tanya=tanya)
    n = len(ditanya)
    _langkah(tmp_path, tanya=tanya, t=T0 + 60)
    assert len(ditanya) == n
    _langkah(tmp_path, tanya=tanya, t=T0 + 900)
    assert ["long_0", "short_0"] in ditanya                            # hanya BBB; AAA sudah dipegang


def test_jev_gagal_berarti_tidak_ada_trade(tmp_path):
    st = _langkah(tmp_path, tanya=lambda *a, **k: None)
    assert st["buka"] == [] and st["jev_gagal"] == 1

    def porsi_gagal(state, q, timeout=None):
        return None if any(k.startswith("porsi") for k in q) else _tanya({"long_0": 0.9})(state, q)
    st = _langkah(tmp_path, tanya=porsi_gagal, t=T0 + 900)
    assert st["buka"] == [] and st["jev_gagal"] == 2


def test_tidak_ada_sl_hanya_jev_yang_menutup(tmp_path):
    _langkah(tmp_path, tanya=_tanya({"long_0": 0.9}))
    st = _langkah(tmp_path, px=50.0, tanya=_tanya(tutup=0.49), t=T0 + 900)
    assert len(st["buka"]) == 1 and st["buka"][0]["jev_tutup"] == 0.49 and st["buka"][0]["harga"] == 50.0
    st = _langkah(tmp_path, px=110.0, tanya=_tanya(tutup=0.5), t=T0 + 1800)
    assert st["buka"] == [] and st["realized"] == pytest.approx(120 * (10 - s.BIAYA) / 100)
    t = json.loads((tmp_path / "jev_shadow_trades.jsonl").read_text())
    assert t["alasan"] == "Jev menutup" and t["pnl_pct"] == pytest.approx(10 - s.BIAYA)


def test_pair_boleh_dibuka_lagi_tanpa_jeda(tmp_path):
    _langkah(tmp_path, tanya=_tanya({"long_0": 0.9}))
    st = _langkah(tmp_path, tanya=_tanya({"long_0": 0.9}, tutup=0.9), t=T0 + 900)
    assert [p["pair"] for p in st["buka"]] == ["AAA/USDT"] and st["buka"][0]["ts"] == T0 + 900


def test_total_posisi_tidak_melebihi_equity(tmp_path, monkeypatch):
    monkeypatch.setenv("JEV_SHADOW_MODAL", "100")
    st = _langkah(tmp_path, tanya=_tanya({"long_0": 0.9, "long_1": 0.8}, porsi=1.0))
    assert len(st["buka"]) == 2
    st["buka"][0]["notional"] = 95.0
    s._tulis_state(str(tmp_path), st)
    st = s.langkah(str(tmp_path), tanya=_tanya({"long_0": 0.9}), pasar=lambda: {**_pasar()(), "CCCUSDT": {"harga": 1.0, "ramai": 1.0, "chg24": 0.0, "funding": 0.0}},
                   teknikal=lambda x: "tek", sekarang=T0 + 900)
    assert len(st["buka"]) == 2 and st["hitung"]["lewat_modal"] == 1


def test_data_bursa_gagal_tidak_merusak_state(tmp_path):
    def gagal():
        raise OSError("putus")
    st = s.langkah(str(tmp_path), tanya=_tanya(), pasar=gagal, teknikal=lambda x: "tek", sekarang=T0)
    assert st["galat"] == "OSError" and s.laporan(str(tmp_path), pembanding=False)["ok"]


def test_teknikal():
    c = [[101.0, 99.0, 100.0 + i, 10.0] for i in range(30)]
    t = s.hitung_teknikal(c)
    assert "RSI14=100" in t and "1j=+0.78%" in t
    assert s.hitung_teknikal(c[:5]).startswith("teknikal: tidak")


def test_laporan_ringkasan(tmp_path):
    _langkah(tmp_path, tanya=_tanya({"long_0": 0.9, "short_1": 0.9}))
    _langkah(tmp_path, px=94.0, tanya=lambda st, q, timeout=None: {"tutup_0": {"noul": 0.9}, "tutup_1": {"noul": 0.1}} if "tutup_0" in q else None, t=T0 + 900)
    r = s.laporan(str(tmp_path), pembanding=False)
    assert r["semua"]["n"] == 1 and r["semua"]["menang_pct"] == 0 and r["per_arah"]["long"]["n"] == 1
    assert r["buka"][0]["pair"] == "BBB/USDT" and r["buka"][0]["pnl_pct"] == pytest.approx(6 - s.BIAYA)
    assert r["equity"] == pytest.approx(1000 + r["semua"]["pnl"] + r["mengambang"], abs=0.01) and len(r["kurva"]) == 2


def test_laporan_tanpa_state(tmp_path):
    assert s.laporan(str(tmp_path))["ok"] is False
