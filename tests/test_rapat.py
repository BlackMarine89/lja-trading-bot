"""Rapat keputusan: diskusi dua arah, notulen untuk Ketua, pencatatan pembelajaran dan pelajaran dari hasil harga."""
import importlib
import json

import pytest


@pytest.fixture()
def vr(monkeypatch, tmp_path):
    monkeypatch.setenv("RAPAT_KEPUTUSAN_LOG", str(tmp_path / "rapat.jsonl"))
    monkeypatch.setenv("RAPAT_KEPUTUSAN_STATE", str(tmp_path / "state.json"))
    monkeypatch.setenv("V2_LABELS_PATH", str(tmp_path / "labels.json"))
    monkeypatch.setenv("TIER_RAPAT_MODE", "on")
    import core.brain.v2_rapat as m
    m = importlib.reload(m)
    import core.brain.v2_office as vo
    ingat, peristiwa = [], []
    monkeypatch.setattr(vo, "ingat", lambda agen, jenis, teks, penting=3.0, ref=None: ingat.append((agen, jenis, teks, penting)))
    monkeypatch.setattr(vo, "catat_peristiwa", lambda *a, **k: peristiwa.append((a, k)) or 1)
    monkeypatch.setattr(vo, "blok_ingatan", lambda agen, kueri="", n=5: "")
    m._ingat, m._peristiwa = ingat, peristiwa
    return m


def raw_entry(pair="A/USDT"):
    return {"s1": {"scores": {pair: [{"role": "tren", "model": "m-analis1", "score": 0.8, "reason": "tren naik"},
                                      {"role": "struktur", "model": "m-analis2", "score": 0.7, "reason": "dekat support"}]}},
            "s2": {"contexts": []}, "s3": {"votes": {pair: [{"model": "m-penantang", "cancel": 0.7, "reasons": ["RSI tinggi, volume menurun"]}]}},
            "s4": {"reviews": {pair: [{"model": "m-risk", "risk": 0.3, "max_loss": 4.0, "warnings": []}]}}, "s6": {"fin": {}}}


def fake_tanya(vr, monkeypatch, balasan):
    import core.brain.v2_office as vo
    panggilan = []

    def f(daftar, system, timeout=70, lokal=None):
        panggilan.append([m for m, _ in daftar])
        out = []
        for m, pr in daftar:
            j = balasan(m, pr)
            out.append({"model": m, "ok": j is not None, "teks": json.dumps(j or {}), "json": j})
        return out
    monkeypatch.setattr(vo, "_tanya_banyak", f)
    return panggilan


def test_pernyataan_entry(vr):
    ps = vr.pernyataan_entry("A/USDT", raw_entry())
    assert {p["model"] for p in ps} == {"m-analis1", "m-analis2", "m-penantang", "m-risk"}
    assert next(p for p in ps if p["model"] == "m-penantang")["sikap"] == "tolak"
    assert next(p for p in ps if p["model"] == "m-analis1")["sikap"] == "masuk"


def test_rapat_dua_arah_dan_arsip(vr, monkeypatch):
    def balasan(m, pr):
        if "berkata:" in pr:                                                  # ronde 3: adu argumen
            return {"balasan": f"{m} menjawab langsung", "sikap_akhir": "tolak" if m == "m-analis2" else ("masuk" if m != "m-penantang" else "tolak")}
        if m == "m-analis1":
            return {"sikap": "masuk", "tanggapan": [{"kepada": "m-penantang", "isi": "RSI belum jenuh di 4H"}], "ubah_pendapat": False, "alasan": "tren kuat"}
        if m == "m-penantang":
            return {"sikap": "tolak", "tanggapan": [{"kepada": "m-analis1", "isi": "volume menurun saat naik"}], "ubah_pendapat": False, "alasan": "volume lemah", "pertanyaan_ketua": "apakah target realistis?"}
        return {"sikap": "masuk", "tanggapan": [{"kepada": "m-penantang", "isi": "setuju risiko terkendali"}], "ubah_pendapat": False, "alasan": "ok"}
    panggilan = fake_tanya(vr, monkeypatch, balasan)
    tp, ent = {}, {"A/USDT": {"tier": "ketua", "alasan": "lolos semua syarat"}}
    n = vr.jalankan("run1234", raw_entry(), tp, ent, [], {"A/USDT": "harga=1 net_rr=2.4"})
    assert n and len(panggilan) == 2                                          # ronde 2 (semua) + ronde 3 (dua pihak berseberangan)
    k = n["kasus"][0]
    assert any(t["ronde"] == 2 and t["dari"] == "m-analis1" and t["kepada"] == "m-penantang" for t in k["transkrip"])
    assert any(t["ronde"] == 3 for t in k["transkrip"])                       # balasan langsung (dua arah)
    assert k["tally"]["tolak"] >= 1 and not k["bulat"]
    assert "NOTULEN RAPAT KEPUTUSAN" in n["teks"] and "BERBEDA PENDAPAT" in n["teks"] and "apakah target realistis" in n["teks"]
    assert vr._peristiwa and any(a[0] == "rapat_diskusi" for a, _ in vr._peristiwa)
    vr.selesaikan(n, {"entries": [{"pair": "A/USDT", "reason": "net_rr bagus"}], "exits": [], "holds": []}, 1000.0)
    assert any(i[1] == "rapat_keputusan" for i in vr._ingat)                  # semua peserta + Ketua mencatat
    row = json.loads(open(vr.LOG).read().splitlines()[0])
    assert row["kasus"][0]["keputusan"] == "ENTRY" and row["ts_run"] == 1000.0


def test_tanpa_kasus_ketua_tidak_rapat(vr, monkeypatch):
    fake_tanya(vr, monkeypatch, lambda m, pr: None)
    assert vr.jalankan("r", raw_entry(), {}, {"A/USDT": {"tier": "tim_skip", "alasan": "x"}}, [], {}) is None


def test_mati_via_env(vr, monkeypatch):
    monkeypatch.setenv("TIER_RAPAT_MODE", "off")
    assert vr.jalankan("r", raw_entry(), {}, {"A/USDT": {"tier": "ketua", "alasan": "x"}}, [], {}) is None


def test_pelajaran_dari_hasil(vr, monkeypatch, tmp_path):
    def balasan(m, pr):
        return {"sikap": "tolak" if m == "m-penantang" else "masuk", "tanggapan": [{"kepada": "m-penantang", "isi": "x"}], "alasan": "y"}
    fake_tanya(vr, monkeypatch, balasan)
    n = vr.jalankan("run9999", raw_entry(), {}, {"A/USDT": {"tier": "ketua", "alasan": "x"}}, [], {})
    vr.selesaikan(n, {"entries": [{"pair": "A/USDT", "reason": "r"}], "exits": [], "holds": []}, 2000.0)
    (tmp_path / "labels.json").write_text(json.dumps({"2000|A/USDT": {"f4": -2.0, "f24": 4.0}}))
    ing0 = len(vr._ingat)
    assert vr.tinjau_hasil() == 2                                              # f4 dan f24
    pel = [i for i in vr._ingat[ing0:] if i[1] == "rapat_hasil"]
    assert any("SALAH" in i[2] for i in pel) and any("BENAR" in i[2] for i in pel)   # entry setelah turun = salah; setelah naik 4% > biaya = benar
    assert any("m-penantang" in i[0] and "tepat" in i[2] for i in pel)         # penantang yang menolak benar pada f4
    assert vr.tinjau_hasil() == 0                                              # tidak diulang
    t = vr.terbaru(5)
    assert t[0]["kasus"][0]["hasil"]["f4"]["ok"] is False and t[0]["kasus"][0]["hasil"]["f24"]["ok"] is True
