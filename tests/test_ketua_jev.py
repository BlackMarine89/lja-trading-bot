import json
import threading
import time

from core.brain import jev, orchestrator as o
from core.brain.orchestrator_v2 import _validasi_klaim

K = [{"pair": "AAA/USDT", "arah": "short"}, {"pair": "BBB/USDT"}]
P = [{"pair": "CCC/USDT", "direction": "long"}, {"pair": "DDD/USDT"}]
JAWAB = {"masuk_0": {"noul": 0.81}, "porsi_0": {"score": 1.0}, "masuk_1": {"noul": 0.59}, "porsi_1": {"score": 0.0},
         "tutup_0": {"noul": 0.7}, "tutup_1": {"noul": 0.69}}


def test_ambang_dan_bentuk_keputusan():
    d = json.loads(jev.susun_keputusan(JAWAB, K, P))
    assert [e["pair"] for e in d["entries"]] == ["AAA/USDT"]
    assert d["entries"][0]["confidence"] == 0.81 and d["entries"][0]["size_pct"] == 0.12
    assert [x["pair"] for x in d["exits"]] == ["CCC/USDT"] and [h["pair"] for h in d["holds"]] == ["DDD/USDT"]


def test_jawaban_tidak_lengkap_turun_ke_cadangan():
    assert jev.susun_keputusan({"masuk_0": {"noul": 0.9}}, K, P) is None


def test_alasan_tidak_dibuang_validasi_klaim():
    d = json.loads(jev.susun_keputusan(JAWAB, K, P))
    _validasi_klaim(d, "prompt tanpa angka desimal")
    assert [e["pair"] for e in d["entries"]] == ["AAA/USDT"]


def test_format_json_tidak_masuk_state():
    st = jev._state("Aturan.\nJawab HANYA JSON valid. Tanpa markdown.", 'DATA\nBuat keputusan. JSON:\n{"entries":[]}')
    assert "DATA" in st and "Aturan" in st and "JSON" not in st


def _rantai(monkeypatch, jawab_jev):
    urut = []
    monkeypatch.setenv("JEV_API_KEY", "x")
    monkeypatch.setenv("KETUA_JEV", "on")
    monkeypatch.setenv("KETUA_REKAM", "off")
    monkeypatch.setenv("KETUA_BAYANGAN", "off")
    monkeypatch.setattr(jev, "ketua_ganda", lambda *a: urut.append("jev") or jawab_jev)
    monkeypatch.setattr(o, "_qwen_ketua_aktif", lambda: True)
    monkeypatch.setattr(o, "_call_qwen_ketua", lambda p, s: urut.append("qwen") or '{"entries":[]}')
    return urut


def test_jev_dulu_lalu_qwen_saat_gagal(monkeypatch):
    urut = _rantai(monkeypatch, '{"entries":[]}')
    o._call_with_fallback("p", "s", primary="m", jev_ctx={"kandidat": K, "posisi": []})
    assert urut == ["jev"] and o._MODEL_TERPAKAI["nama"].startswith("Ketua Jev")
    urut = _rantai(monkeypatch, None)
    o._call_with_fallback("p", "s", primary="m", jev_ctx={"kandidat": K, "posisi": []})
    assert urut == ["jev", "qwen"] and o._MODEL_TERPAKAI["nama"].startswith("Ketua Qwen")


def test_saklar_mati_langsung_qwen(monkeypatch):
    urut = _rantai(monkeypatch, '{"entries":[]}')
    monkeypatch.setenv("KETUA_JEV", "off")
    o._call_with_fallback("p", "s", primary="m", jev_ctx={"kandidat": K, "posisi": []})
    assert urut == ["qwen"]


def _ganda(monkeypatch, noul, qwen=None, posisi=None, ganti=False):
    kand = [{"pair": p, "arah": "long"} for p in noul["e"]]
    pos = posisi or []
    jawab = {}
    for i, c in enumerate(kand):
        jawab[f"masuk_{i}"] = {"noul": noul["e"][c["pair"]]}
        jawab[f"porsi_{i}"] = {"score": 0.5}
    for i, p in enumerate(pos):
        jawab[f"tutup_{i}"] = {"noul": noul["x"][p["pair"]]}
    monkeypatch.setenv("JEV_API_KEY", "x")
    monkeypatch.setenv("KETUA_JEV", "on")
    monkeypatch.setattr(jev, "tanya", lambda *a, **k: jawab)
    monkeypatch.setattr(jev, "_pergantian_arah", lambda: ganti)
    jev._QWEN_TERAKHIR["ts"] = 9e12                                 # tinjauan berkala tidak ikut memicu Qwen kecuali diuji
    dipanggil = []

    def q(p, s):
        dipanggil.append(p)
        return json.dumps(qwen) if qwen is not None else None
    r = json.loads(jev.ketua_ganda("s", "p", kand, pos, q, json.loads))
    return r, dipanggil


def test_rute_entry_tiga_zona(monkeypatch):
    r, q = _ganda(monkeypatch, {"e": {"RENDAH/USDT": 0.1, "ABU/USDT": 0.4, "TINGGI/USDT": 0.8}},
                  {"entries": [{"pair": "ABU/USDT", "confidence": 0.7}, {"pair": "RENDAH/USDT", "confidence": 0.9}], "quarantine": [{"pair": "Q/USDT"}], "analysis": "a"})
    oleh = {e["pair"]: e["ketua_oleh"] for e in r["entries"]}
    assert oleh == {"TINGGI/USDT": "jev", "ABU/USDT": "qwen"} and len(q) == 1     # penolakan Jev tidak bisa dibatalkan Qwen
    assert r["quarantine"] == [{"pair": "Q/USDT"}]


def test_tanpa_abu_qwen_tidak_dipanggil(monkeypatch):
    _, q = _ganda(monkeypatch, {"e": {"A/USDT": 0.1, "B/USDT": 0.9}}, {"entries": []})
    assert q == []


def test_qwen_gagal_abu_ditolak_dan_posisi_pakai_jev(monkeypatch):
    p = [{"pair": "RUGI/USDT", "pnl_pct": -2.0}]
    r, q = _ganda(monkeypatch, {"e": {"ABU/USDT": 0.4}, "x": {"RUGI/USDT": 0.9}}, None, p)
    assert r["entries"] == [] and [x["pair"] for x in r["exits"]] == ["RUGI/USDT"] and q


def test_posisi_berisiko_diputus_qwen_sehat_oleh_jev(monkeypatch):
    p = [{"pair": "RUGI/USDT", "pnl_pct": -2.0}, {"pair": "SEHAT/USDT", "pnl_pct": 1.0}]
    r, _ = _ganda(monkeypatch, {"e": {}, "x": {"RUGI/USDT": 0.01, "SEHAT/USDT": 0.01}},
                  {"exits": [{"pair": "RUGI/USDT", "reason": "tesis rusak"}, {"pair": "SEHAT/USDT"}]}, p)
    assert [(x["pair"], x["ketua_oleh"]) for x in r["exits"]] == [("RUGI/USDT", "qwen")]
    assert [(h["pair"], h["ketua_oleh"]) for h in r["holds"]] == [("SEHAT/USDT", "jev")]


def test_pergantian_arah_yang_yakin_pun_ke_qwen(monkeypatch):
    r, q = _ganda(monkeypatch, {"e": {"T/USDT": 0.9}}, {"entries": []}, ganti=True)
    assert r["entries"] == [] and q


def test_tinjauan_berkala_memanggil_qwen(monkeypatch):
    kand = [{"pair": "A/USDT"}]
    monkeypatch.setenv("JEV_API_KEY", "x")
    monkeypatch.setenv("KETUA_JEV", "on")
    monkeypatch.setattr(jev, "tanya", lambda *a, **k: {"masuk_0": {"noul": 0.1}, "porsi_0": {"score": 0}})
    monkeypatch.setattr(jev, "_pergantian_arah", lambda: False)
    jev._QWEN_TERAKHIR["ts"] = 0.0
    r = json.loads(jev.ketua_ganda("s", "p", kand, [], lambda p, s: '{"setel_python":[{"a":1}],"entries":[{"pair":"A/USDT"}]}', json.loads))
    assert r["setel_python"] == [{"a": 1}] and r["entries"] == []


def test_jev_gagal_turun_ke_rantai(monkeypatch):
    monkeypatch.setattr(jev, "tanya", lambda *a, **k: None)
    assert jev.ketua_ganda("s", "p", [{"pair": "A/USDT"}], [], lambda p, s: "{}", json.loads) is None


def test_tier_terbuka_hanya_saat_jev_siap(monkeypatch):
    from core.brain import v2_tier as vt
    panel = {"cand": [{"pair": "A/USDT"}], "jury": {"A/USDT": 20}, "trace": {"analis": {"A/USDT": 1}}}
    monkeypatch.setenv("JEV_API_KEY", "x")
    monkeypatch.setenv("KETUA_JEV", "on")
    monkeypatch.setitem(jev._JEDA, "sampai", 0.0)
    assert vt.klasifikasi_entry(panel, panel["cand"])["A/USDT"]["tier"] == "ketua"
    panel["veto"] = {"A/USDT": "x"}
    assert vt.klasifikasi_entry(panel, panel["cand"])["A/USDT"]["tier"] == "tim_skip"      # veto tetap
    panel["veto"] = {}
    monkeypatch.setenv("KETUA_JEV", "off")
    assert vt.klasifikasi_entry(panel, panel["cand"])["A/USDT"]["tier"] == "tim_skip"


def test_berita_blokir_wajib_kata_peristiwa():
    from core.brain.analis_berita import judul_mendukung as j
    assert j("hack", ["KelpDAO exploit drains $90M"]) and j("delisting", ["Bybit to delist XYZ"])
    assert not j("hack", ["Analyzing BNB's rebound opportunity"]) and not j("hack", ["Bitcoin slides below $80,000"])


def test_auditor_tidak_membatalkan_kecuali_diminta(monkeypatch):
    from core.brain.orchestrator_v2 import _auditor_membatalkan as a
    monkeypatch.delenv("AUDITOR_BISA_MEMBATALKAN", raising=False)
    assert a() is False
    monkeypatch.setenv("AUDITOR_BISA_MEMBATALKAN", "on")
    assert a() is True


def test_putusan_terakhir_gabung_auditor_dan_juri(tmp_path):
    lg, rn = tmp_path / "g.jsonl", tmp_path / "r.jsonl"
    lg.write_text("sampah\n" + json.dumps({"ts": 100.0, "jenis": "entry", "pair": "A/USDT", "arah": "long", "jev": 0.8, "rute": "jev", "putusan": "setuju"}) + "\n"
                  + json.dumps({"ts": 100.0, "jenis": "posisi", "pair": "B/USDT", "arah": "short", "jev": 0.1, "rute": "qwen", "putusan": "hold"}) + "\n")
    rn.write_text("x\n" + json.dumps({"ts": 150.0, "jalur": "entry", "jury": {"A/USDT": 30}, "auditor_tidak_setuju": ["A/USDT"]}) + "\n")
    h = jev.putusan_terakhir(log_path=str(lg), runs_path=str(rn))
    assert [x["pair"] for x in h] == ["B/USDT", "A/USDT"]
    assert h[1]["auditor"] == "tidak setuju" and h[1]["juri"] == 30 and h[0]["auditor"] == ""


def test_status_pemutus_qwen_ketua_kedua(monkeypatch):
    monkeypatch.setenv("JEV_API_KEY", "x")
    monkeypatch.setenv("KETUA_JEV", "on")
    monkeypatch.setattr(o, "_qwen_ketua_aktif", lambda: True)
    r = o.status_pemutus()["rantai"]
    assert r[0]["model"].startswith("jev") and r[1]["peran"] == "Ketua kedua" and r[2]["peran"] == "Cadangan 1"


def test_ketua_penuh_tier_semua_ke_ketua(monkeypatch):
    from core.brain import v2_tier as vt
    panel = {"cand": [{"pair": "V/USDT"}, {"pair": "B/USDT"}], "veto": {"V/USDT": {}}, "blok_risk": {}, "jury": {},
             "trace": {"biaya": {"B/USDT": {"lolos": False}}, "analis": {}}}
    monkeypatch.setenv("KETUA_PENUH", "on")
    e = vt.klasifikasi_entry(panel, panel["cand"])
    assert {v["tier"] for v in e.values()} == {"ketua"}
    monkeypatch.setenv("KETUA_PENUH", "off")
    monkeypatch.setenv("KETUA_JEV", "off")
    assert {v["tier"] for v in vt.klasifikasi_entry(panel, panel["cand"]).values()} == {"tim_skip"}


def test_belajar_bayangan_mencatat_tanpa_entry(tmp_path):
    from core.brain.orchestrator_v2 import _catat_belajar_bayangan as c
    f = tmp_path / "b.jsonl"
    c({"pair": "A/USDT", "arah": "short", "price": 2.0, "skenario": "SHORT_LANJUT"}, {"jury": {"A/USDT": 40}, "biaya": {"A/USDT": {"net_rr": 0.9}}}, "r1", str(f))
    d = json.loads(f.read_text())
    assert d["pair"] == "A/USDT" and d["arah"] == "short" and d["harga"] == 2.0 and d["juri"] == 40 and d["net_rr"] == 0.9


def test_audit_tanpa_veto_saat_ketua_penuh():
    from core.brain.orchestrator_v2 import audit_deterministik as a
    k = {"pair": "A/USDT", "confidence": 0.9}
    d, b = a({"entries": [k]}, cover={"A/USDT"}, veto={}, blok_risk={}, jury={}, open_pairs=set(), n_open=0, entry_diizinkan=True)
    assert d["entries"] == [k] and not b
    d, b = a({"entries": [k]}, cover={"A/USDT"}, veto={}, blok_risk={}, jury={}, open_pairs={"A/USDT"}, n_open=1, entry_diizinkan=True)
    assert d["entries"] == [] and "dipegang" in b[0]["alasan"]                  # pengaman tetap berlaku


def test_scan_hanya_mencatat(monkeypatch, tmp_path):
    f = tmp_path / "s.jsonl"
    monkeypatch.setattr(jev, "tanya", lambda *a, **k: {"masuk_0": {"noul": 0.8}, "masuk_1": {"noul": 0.4}, "masuk_2": {"noul": 0.1}})
    monkeypatch.setattr(jev, "_rapor", lambda: "")
    k = [{"pair": "A/USDT", "arah": "short", "price": 2.0}, {"pair": "B/USDT"}, {"pair": "C/USDT"}]
    assert jev.scan_nilai(k, ["a", "b", "c"], "ctx", str(f)) == 3
    r = [json.loads(x) for x in f.read_text().splitlines()]
    assert [x["putusan"] for x in r] == ["setuju", "abu", "tolak"] and r[0]["arah"] == "short"


def test_evaluasi_arah_biaya_dan_tidak_dobel(tmp_path):
    from core.brain import jev_evaluasi as ev
    (tmp_path / "jev_scan.jsonl").write_text(
        json.dumps({"ts": 3600.0, "pair": "A/USDT", "arah": "short", "jev": 0.8, "harga": 100.0, "putusan": "setuju"}) + "\n"
        + json.dumps({"ts": 3600.0, "pair": "B/USDT", "arah": "long", "jev": 0.1, "putusan": "tolak"}) + "\n")
    (tmp_path / "ketua_ganda.jsonl").write_text(json.dumps({"ts": 3600.0, "jenis": "posisi", "pair": "C/USDT", "arah": "long", "jev": 0.1, "putusan": "hold"}) + "\n")
    harga = {"A/USDT": {6: 90.0}, "B/USDT": {2: 100.0, 6: 110.0}, "C/USDT": {2: 100.0, 6: 110.0}}
    assert ev.perbarui(str(tmp_path), lambda p: harga[p], sekarang=90000) == 3
    assert ev.perbarui(str(tmp_path), lambda p: harga[p], sekarang=90000) == 0
    r = {x["pair"]: x["hasil"] for x in ev._baca(str(tmp_path / "jev_evaluasi.jsonl"))}
    assert r == {"A/USDT": 9.79, "B/USDT": 9.79, "C/USDT": 10.0}                 # short untung saat turun; posisi tanpa biaya
    assert {(x["sumber"], x["zona"]) for x in ev.ringkas(str(tmp_path))} == {("scan", "68% ke atas"), ("scan", "di bawah 30%"), ("posisi", "di bawah 30%")}


def test_rapor_masuk_state_hanya_bila_sampel_cukup(tmp_path, monkeypatch):
    from core.brain import jev_evaluasi as ev
    (tmp_path / "jev_evaluasi.jsonl").write_text("".join(json.dumps({"ts": 1, "sumber": "scan", "pair": "A", "jev": 0.7, "hasil": 1.0}) + "\n" for _ in range(29)))
    monkeypatch.delenv("JEV_RAPOR_MIN_N", raising=False)
    assert ev.blok_state(str(tmp_path)) == ""
    with open(tmp_path / "jev_evaluasi.jsonl", "a") as f:
        f.write(json.dumps({"ts": 1, "sumber": "scan", "pair": "A", "jev": 0.7, "hasil": 1.0}) + "\n")
    assert "n=30" in ev.blok_state(str(tmp_path))


def test_scan_dimulai_di_utas_latar(monkeypatch):
    from core.brain import jev_evaluasi as ev, orchestrator_v2 as o
    terima = threading.Event()
    monkeypatch.setattr(jev, "aktif", lambda: True)
    monkeypatch.setattr(ev, "perbarui_latar", lambda: None)
    monkeypatch.setattr(jev, "scan_nilai", lambda *a, **k: terima.set())
    o._mulai_scan_jev([{"pair": "A/USDT", "price": 1.0}], {"label": "x", "score": 1}, {}, "entry", "")
    assert terima.wait(2)
    terima.clear()
    o._mulai_scan_jev([{"pair": "A/USDT"}], {}, {}, "hold", "")
    o._mulai_scan_jev([{"pair": "A/USDT"}], {}, {}, "entry", "slot penuh")
    assert not terima.wait(0.2)


def test_tren_harian_arah_dan_data_kurang():
    from core.brain import tren_harian as th
    naik = [100 + i for i in range(200)]
    assert th.ensemble(naik) == 1.0
    assert th.ensemble(list(reversed(naik))) == -1.0
    assert th.ensemble(list(reversed(naik)), short=False) == 0.0
    assert th.ensemble([100.0] * 200) == 0.0
    assert th.ensemble([100.0] * 10) is None


def test_tren_bayangan_satu_baris_per_hari_dan_potong_biaya(tmp_path):
    from core.brain import tren_harian as th
    f = str(tmp_path / "t.jsonl")
    naik = [100 * 1.01 ** i for i in range(200)]
    baru = lambda: ["A/USDT"]
    assert th.perbarui_bayangan(f, lambda p: naik, baru, sekarang=86400.0 * 100) is True
    assert th.perbarui_bayangan(f, lambda p: naik, baru, sekarang=86400.0 * 100 + 60) is False
    assert th.perbarui_bayangan(f, lambda p: naik, baru, sekarang=86400.0 * 101) is True
    r = [json.loads(x) for x in open(f)]
    w = r[0]["bobot"]["A/USDT"]
    assert w > 0 and r[0]["hasil_pct"] < 0                                # hari pertama hanya biaya masuk
    assert r[1]["hasil_pct"] == round(w * 0.01 * 100, 4)                  # bobot sama: tanpa biaya ganti
    assert th.ringkas_bayangan(f)["hari"] == 2


def test_evaluasi_tren_searah_melawan(tmp_path):
    from core.brain import jev_evaluasi as ev
    (tmp_path / "jev_evaluasi.jsonl").write_text(
        json.dumps({"ts": 1, "sumber": "scan", "pair": "A", "arah": "short", "tren": -1.0, "hasil": 1.0}) + "\n"
        + json.dumps({"ts": 1, "sumber": "scan", "pair": "B", "arah": "long", "tren": -0.5, "hasil": -2.0}) + "\n"
        + json.dumps({"ts": 1, "sumber": "entry", "pair": "C", "arah": "long", "tren": 1.0, "hasil": 5.0}) + "\n")
    assert {x["tren"]: x["rata"] for x in ev.ringkas_tren(str(tmp_path))} == {"searah": 1.0, "melawan": -2.0}


def test_gather_berbatas_menyimpan_yang_selesai(monkeypatch):
    import asyncio
    from core.brain import orchestrator_v2 as o2

    async def cepat():
        return "ok"

    async def lambat():
        await asyncio.sleep(30)

    async def rusak():
        raise ValueError("x")
    r = asyncio.run(o2._gather_berbatas([cepat(), lambat(), rusak()], 0.05))
    assert r[0] == "ok" and isinstance(r[1], TimeoutError) and isinstance(r[2], ValueError)
    monkeypatch.setenv("KETUA_PENUH", "on")
    monkeypatch.setenv("PANEL_BATAS_S", "300")
    assert 290 < o2._sisa_panel(time.time(), [1]) <= 300
    assert o2._sisa_panel(time.time(), []) is None
    monkeypatch.setenv("KETUA_PENUH", "off")
    assert o2._sisa_panel(time.time(), [1]) is None
