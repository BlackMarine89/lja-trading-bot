"""Kantor V2: memori pantry, catatan Ketua, rapat+usulan (hanya diterapkan setelah disetujui pemilik), batas parameter."""
import json
import time

import pytest

from core.brain import v2_office as of


@pytest.fixture(autouse=True)
def _tmp(tmp_path, monkeypatch):
    from core.brain import v2_memory as vm
    monkeypatch.setattr(vm, "DB_PATH", str(tmp_path / "m.db"))
    monkeypatch.setattr(of, "OVERRIDE_PATH", str(tmp_path / "ov.json"))
    monkeypatch.setattr(of, "SCHED_PATH", str(tmp_path / "sch.json"))
    of._siap.clear()
    # parameter env/modul dipulihkan setelah tes
    import os
    from core.brain import orchestrator_v2 as o2
    simpan = {k: getattr(o2, k) for k in ("VETO_THRESHOLD", "MIN_JURY_BUY", "MIN_CONFIDENCE", "RISK_BLOCK_SCORE", "MAX_CAND")}
    env0 = {k: os.environ.get(k) for k in ("ORCH_SHORTLIST_N", "LLM_HOLD_INTERVAL_S", "ORCH_REST_MIN")}
    yield
    for k, v in simpan.items():
        setattr(o2, k, v)
    for k, v in env0.items():
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


def test_peristiwa_dan_pantry_menyimpan_memori():
    eid = of.obrolan_pantry_baru()
    assert eid > 0
    ev = of.peristiwa_sejak(0)
    assert ev and ev[0]["jenis"] == "pantry" and ev[0]["status"] == "belum_diverifikasi"
    assert of.id_terakhir() == ev[-1]["id"]
    assert of.hipotesis_terbaru(5)


def test_param_dijepit_dan_di_luar_daftar_putih_ditolak():
    assert of._jepit("veto_threshold", 5) == 0.95
    assert of._jepit("max_cand", 100) == 16
    assert of._validasi_usulan({"param": "stop_loss_pct", "nilai": 1}) is None          # SL tidak boleh diusulkan
    assert of._validasi_usulan({"param": "veto_threshold", "nilai": 0.85}) is None       # sama dengan sekarang
    v = of._validasi_usulan({"param": "veto_threshold", "nilai": 0.97, "judul": "x"})
    assert v and v["nilai_baru"] == 0.95


def test_usulan_hanya_diterapkan_setelah_disetujui_dan_bisa_dikembalikan():
    from core.brain import orchestrator_v2 as o2
    asli = o2.VETO_THRESHOLD
    uid = of._w("INSERT INTO usulan(rapat_id,ts,param,nilai_lama,nilai_baru,judul,alasan,risiko,status) VALUES(1,?,?,?,?,?,?,?,?)",
                (time.time(), "veto_threshold", asli, 0.9, "naikkan", "a", "r", "menunggu"))
    assert of.proses_keputusan_usulan() == 0 and o2.VETO_THRESHOLD == asli               # belum disetujui -> tidak berubah
    assert of.putuskan_usulan(uid, "setuju")["ok"]
    assert o2.VETO_THRESHOLD == asli                                                     # menyetujui saja belum menerapkan
    assert of.proses_keputusan_usulan() == 1 and o2.VETO_THRESHOLD == 0.9
    assert json.load(open(of.OVERRIDE_PATH))["veto_threshold"] == 0.9
    assert of._q("SELECT status,nilai_asli FROM usulan WHERE id=?", (uid,), one=True) == {"status": "diterapkan", "nilai_asli": asli}
    assert of.putuskan_usulan(uid, "kembalikan")["ok"] and of.proses_keputusan_usulan() == 1
    assert o2.VETO_THRESHOLD == asli and "veto_threshold" not in json.load(open(of.OVERRIDE_PATH))
    uid2 = of._w("INSERT INTO usulan(rapat_id,ts,param,nilai_lama,nilai_baru,judul,status) VALUES(1,?,?,?,?,?,?)", (time.time(), "min_jury", 50, 60, "j", "menunggu"))
    assert of.putuskan_usulan(uid2, "tolak")["ok"] and of.proses_keputusan_usulan() == 0
    assert of.putuskan_usulan(uid2, "setuju")["ok"] is False                             # sudah ditolak


def test_override_dipulihkan_saat_start():
    from core.brain import orchestrator_v2 as o2
    of._simpan_override({"min_confidence": 0.7, "bukan_param": 1})
    assert of.terapkan_override_tersimpan() == 1 and o2.MIN_CONFIDENCE == 0.7


def test_rapat_menghasilkan_notulen_dan_usulan_menunggu(monkeypatch):
    def palsu(daftar, system, timeout=70, lokal=None):
        out = []
        for m, p in daftar:
            if "Kamu Ketua" in p:
                out.append({"model": m, "ok": True, "teks": "", "json": {
                    "kesimpulan": ["VETO terlalu ketat"], "pelajaran": ["Ambang veto perlu dilonggarkan"],
                    "usulan": [{"param": "veto_threshold", "nilai": 0.9, "judul": "Longgarkan veto", "alasan": "VETO tepat 19%", "risiko": "lebih banyak entry"},
                               {"param": "stop_loss_pct", "nilai": 2, "judul": "ubah SL"}],
                    "tindakan": ["pantau 24 jam"]}})
            else:
                out.append({"model": m, "ok": True, "teks": "", "json": {"pendapat": f"{m} setuju", "usulan": []}})
        return out
    monkeypatch.setattr(of, "_tanya_banyak", palsu)
    rid = of.jalankan_rapat("review")
    assert rid > 0
    us = of._q("SELECT * FROM usulan")
    assert len(us) == 1 and us[0]["status"] == "menunggu" and us[0]["param"] == "veto_threshold"   # SL ditolak, tidak jadi usulan
    r = of.rapat_terbaru(1)[0]
    assert r["notulen"]["saran_manual"] == ["ubah SL"] and r["notulen"]["pelajaran"]
    jenis = [e["jenis"] for e in of.peristiwa_sejak(0)]
    assert jenis[0] == "rapat_mulai" and jenis[-1] == "rapat_selesai" and "rapat_bicara" in jenis
    assert "Ambang veto" in of.blok_prompt_ketua()                                       # pelajaran masuk memori Ketua
    # usulan yang sama tidak diusulkan ulang selagi menunggu
    assert of._validasi_usulan({"param": "veto_threshold", "nilai": 0.8}) is None


def test_rapat_dibatalkan_bila_peserta_kurang(monkeypatch):
    monkeypatch.setattr(of, "_tanya_banyak", lambda d, s, t=70, lokal=None, **kw: [{"model": m, "ok": False, "teks": "", "json": None} for m, _ in d])
    assert of.jalankan_rapat("review") == 0 and of._q("SELECT * FROM rapat") == []


def test_catatan_ketua_dan_blok_prompt(monkeypatch):
    of._upsert_memori("k1", "akurasi", "SKIP tepat 43% (n=98)")
    of._upsert_memori("k1", "akurasi", "SKIP tepat 45% (n=100)")                         # upsert: tidak dobel
    assert len(of.memori_ketua_terbaru(10)) == 1
    b = of.blok_prompt_ketua()
    assert "CATATAN PRIBADI KETUA" in b and "45%" in b


def _sesi(mode, berbahaya=False):
    return {"mode": mode, "berbahaya": berbahaya, "akhir_pekan": False, "waktu": "", "sumber": "uji"}


def _pasang_tick(monkeypatch):
    chalk = []
    monkeypatch.setattr(of, "jalankan_rapat", lambda j: chalk.append(j) or 1)
    monkeypatch.setattr(of, "_tenang", lambda: True)
    monkeypatch.setattr(of, "obrolan_pantry_baru", lambda: 0)
    monkeypatch.setattr(of, "perbarui_catatan_ketua", lambda: 0)
    monkeypatch.setattr(of, "_gerbang_tutup", lambda: False)
    monkeypatch.setattr(of, "wawancara_acak", lambda: 0)
    monkeypatch.setattr(of, "bantuan_postmortem", lambda: 0)
    return chalk


def test_pasar_sepi_mengikuti_penanda_sesi_bot(monkeypatch):
    for mode, bahaya, harap in (("conservative", False, True), ("normal", False, True), ("aggressive", False, False),
                                ("neutral", False, False), ("normal", True, False)):
        monkeypatch.setattr(of, "sesi_pasar", lambda now=None, m=mode, b=bahaya: _sesi(m, b))
        assert of.pasar_sepi()[0] is harap, (mode, bahaya)


def test_rapat_hanya_di_jam_sepi_pasar_dan_sekali_per_jendela(monkeypatch):
    chalk = _pasang_tick(monkeypatch)
    monkeypatch.setenv("OFFICE_PERDANA", "0")
    senin = lambda h, m=30: time.mktime((2026, 10, 7, h, m, 0, 0, 0, -1))        # Rabu
    # 04:30 sesi konservatif (sepi) -> review jendela 04-06
    monkeypatch.setattr(of, "sesi_pasar", lambda now=None: _sesi("conservative"))
    assert "rapat:review" in of._tick(senin(4))
    assert "rapat:review" not in of._tick(senin(4, 40))                              # jendela 04-06 sudah dipakai
    # 07:30 pagi (normal) -> review jendela 07-10
    monkeypatch.setattr(of, "sesi_pasar", lambda now=None: _sesi("normal"))
    assert "rapat:review" in of._tick(senin(7))
    # 21:00 pasar ramai (US-open) -> tidak ada rapat walau jam cocok dengan jendela lain
    monkeypatch.setattr(of, "sesi_pasar", lambda now=None: _sesi("aggressive", True))
    monkeypatch.setattr(of, "REVIEW_WINDOWS", [(20, 23)])
    assert not [x for x in of._tick(senin(21)) if x.startswith("rapat")]
    # sepi tetapi worker sibuk -> tidak rapat
    monkeypatch.setattr(of, "sesi_pasar", lambda now=None: _sesi("conservative"))
    monkeypatch.setattr(of, "REVIEW_WINDOWS", [(4, 6), (7, 10)])
    monkeypatch.setattr(of, "_tenang", lambda: False)
    assert not [x for x in of._tick(time.mktime((2026, 10, 8, 4, 30, 0, 0, 0, -1))) if x.startswith("rapat")]


def test_rapat_besar_perdana_mingguan_di_pagi_sepi(monkeypatch):
    chalk = _pasang_tick(monkeypatch)
    monkeypatch.setattr(of, "sesi_pasar", lambda now=None: _sesi("conservative"))
    assert "rapat:besar_perdana" in of._tick(time.mktime((2026, 10, 7, 4, 15, 0, 0, 0, -1)))          # perdana: pagi sepi pertama
    minggu = time.mktime((2026, 10, 11, 4, 30, 0, 0, 0, -1))                                           # Minggu 04:30
    assert "rapat:besar_mingguan" in of._tick(minggu)
    assert "rapat:besar_mingguan" not in of._tick(minggu + 120)
    sore = time.mktime((2026, 10, 11, 20, 30, 0, 0, 0, -1))
    monkeypatch.setattr(of, "sesi_pasar", lambda now=None: _sesi("aggressive", True))
    assert not [x for x in of._tick(sore) if x.startswith("rapat")]


def test_titik_data_wawancara_dari_skor_vs_hasil(tmp_path, monkeypatch):
    from core.brain import llm_team_stats as lts
    ts = time.time() - 9000
    (tmp_path / "r.jsonl").write_text(json.dumps({"ts": ts, "run_id": "r1", "skor_model": {"analis": {"modelA": {"X/USDT": 0.8, "Y/USDT": 0.5}}, "juri": {"modelJ": {"X/USDT": 30.0}}}}) + "\n")
    (tmp_path / "l.json").write_text(json.dumps({f"{ts:.0f}|X/USDT": {"f1": -1.4, "f4": None}, f"{ts:.0f}|Y/USDT": {"f1": 0.1, "f4": None}}))
    monkeypatch.setattr(lts, "RUNS_PATH", str(tmp_path / "r.jsonl"))
    monkeypatch.setattr(lts, "LABELS_PATH", str(tmp_path / "l.json"))
    d = of._titik_data_model()
    assert d and d[0] == "modelA" and d[1] == "X/USDT" and "-1.40%" in d[2]               # skor tinggi, harga jatuh


def _repo_dummy(tmp_path, n=4, hari=0.5):
    import os
    d = tmp_path / "data"; d.mkdir(exist_ok=True)
    now = time.time(); lines = []
    for i in range(n):
        lines.append(json.dumps({"pair": f"P{i}/USDT", "pnl_quote": 8.0, "opened_at": now - hari * 86400, "closed_at": now - i * 60, "btc_bias": "bullish",
                                 "exit_reason": "PROFIT FLOOR STOP", "pnl_basis": "paper_cost_full"}))
    (d / "trades.jsonl").write_text("\n".join(lines) + "\n")
    (d / "paper_positions.json").write_text(json.dumps([{"entry_price": 10.0, "stop_loss": 9.0, "qty": 10}]))
    return str(tmp_path)


def test_kesiapan_belum_siap_dan_tidak_bisa_diubah_llm(tmp_path):
    k = of.kesiapan_live(repo=_repo_dummy(tmp_path), kpi={"juri": {"ok_pct": 64, "calls": 70}}, env={"PORTFOLIO_USAGE_CAP": "0.95", "MAX_DAILY_DRAWDOWN_PCT": "0.03", "MAX_DRAWDOWN_HALT_PCT": "8"})
    g = {x["id"]: x for x in k["gerbang"]}
    assert k["verdict"] == "BELUM SIAP" and g["jumlah_trade"]["lulus"] is False and g["stabilitas_llm"]["lulus"] is False
    assert g["batas_eksposur"]["lulus"] is False and g["batas_rugi_harian"]["lulus"] is True and g["henti_drawdown"]["lulus"] is True
    assert g["fill_nyata"]["lulus"] is None                                                # tidak terukur dari data paper => memblokir
    assert g["profit_factor"]["lulus"] is None and k["estimasi_hari_min"] > 0 and "tidak ada otomatisasi" in k["catatan"]
    assert "BELUM SIAP" in of.kesiapan_teks(k)


def test_rapat_besar_menyertakan_kesiapan_dan_mengirim_laporan(monkeypatch, tmp_path):
    kirim = []
    monkeypatch.setattr(of, "kesiapan_live", lambda **k: {"verdict": "BELUM SIAP", "gerbang": [], "lulus": 3, "total_kritis": 12, "belum": ["Trade tertutup"],
                                                         "estimasi_hari_min": 9.5, "n_trade": 4, "ts": 0, "catatan": "x"})
    monkeypatch.setattr(of, "_kirim_laporan_kesiapan", lambda rid, j, n, u: kirim.append((rid, j, n["kesiapan"]["verdict"])) or True)
    def palsu(daftar, system, timeout=70, lokal=None):
        out = []
        for m, p in daftar:
            if "Kamu Ketua" in p:
                assert "laporan_kesiapan" in p and "TIDAK boleh kamu ubah" in p
                out.append({"model": m, "ok": True, "teks": "", "json": {"kesimpulan": ["x"], "pelajaran": [], "usulan": [], "tindakan": [],
                            "laporan_kesiapan": {"ringkasan": "Siap sekali!", "risiko_utama": ["a"], "langkah": ["l1", "l2"], "estimasi": "2 minggu"}}})
            else:
                out.append({"model": m, "ok": True, "teks": "", "json": {"pendapat": "ok", "usulan": []}})
        return out
    monkeypatch.setattr(of, "_tanya_banyak", palsu)
    rid = of.jalankan_rapat("besar_perdana")
    n = of.rapat_terbaru(1)[0]["notulen"]
    assert n["kesiapan"]["verdict"] == "BELUM SIAP"                                         # verdict Python, bukan 'Siap sekali!' dari LLM
    assert n["kesiapan"]["ketua"]["ringkasan"] == "Siap sekali!" and kirim == [(rid, "besar_perdana", "BELUM SIAP")]
    assert "Kesiapan live" in " ".join(m["teks"] for m in of.memori_ketua_terbaru(20))


def test_obrolan_berkumpul_di_pantry_atau_lobby_dengan_penyimpanan_sama(monkeypatch):
    import random
    lok = []
    for i in range(40):
        random.seed(i)
        assert of.obrolan_pantry_baru() > 0
    ev = of.peristiwa_sejak(0, 100)
    assert len(ev) == 40 and all(e["jenis"] == "pantry" and e["status"] == "belum_diverifikasi" for e in ev)   # satu jenis & status, sama seperti sebelumnya
    lok = {(e["data"] or {}).get("lokasi") for e in ev}
    assert lok == {"pantry", "lobby"}                                                                         # kedua tempat dipakai
    assert of.hipotesis_terbaru(10)                                                                           # tetap masuk memori hipotesis


def test_memori_pribadi_dari_peristiwa_skor_dan_refleksi(monkeypatch):
    a, b = "analis_pasar|m1", "penantang|m2"
    monkeypatch.setattr(of, "agen_keys", lambda: [a, b])
    of.catat_peristiwa("pantry", a, b, "Soal BTC sepi ya", "Iya sepi", "santai", "belum_diverifikasi", data={"lokasi": "lobby"})
    of.catat_peristiwa("chat_pemilik", "pemilik", a, "Tolong waspada soal ETH", "", "chat", "info")
    assert len(of.ingatan_terbaru(a, 10)) == 2 and len(of.ingatan_terbaru(b, 10)) == 1      # pantry untuk keduanya; pesan pemilik hanya penerimanya
    top = of.ingatan_agen(a, 1, "ETH waspada")
    assert "ETH" in top[0]["teks"]                                                           # kepentingan 7 + relevansi kata menang
    assert "INGATAN PRIBADIMU" in of.blok_ingatan(a, "ETH")
    for i in range(12):
        of.ingat(a, "rapat", f"kejadian penting {i}", 8)
    assert of.refleksi_berikut() == a
    monkeypatch.setattr(of, "_info_agen", lambda k: {"model": "m1", "label": "Analis", "lokal": False, "stage": "analis_pasar", "role": "", "desc": ""})
    monkeypatch.setattr(of, "_tanya_banyak", lambda d, s, t=70, lokal=None, **kw: [{"ok": True, "json": {"pelajaran": ["P1", "P2", "P3"]}}])
    assert of.refleksi_agen(a) == 3
    assert [m["teks"] for m in of.ingatan_terbaru(a, 3)] == ["P1", "P2", "P3"] or {m["jenis"] for m in of.ingatan_terbaru(a, 3)} == {"refleksi"}
    assert of.refleksi_berikut() is None                                                      # baru saja merefleksi -> jeda


def test_pertanggungjawaban_menyusun_laporan_dari_fakta_trade(monkeypatch, tmp_path):
    now = time.time()
    trades = [{"trade_id": f"t{i}", "pair": f"P{i}/USDT", "pnl_pct": -3.0 + i, "pnl_quote": -10.0 + 4 * i, "hold_minutes": 600, "sl_pct": 0.12, "mfe_pct": 0.4,
               "mae_pct": -2.0, "exit_reason": "HERMES_EXIT", "opened_at": now - 90000, "closed_at": now - 1000, "entry_reason": "x"} for i in range(3)]
    d = tmp_path / "data"
    d.mkdir()
    (d / "trades.jsonl").write_text("\n".join(json.dumps(t) for t in trades))
    monkeypatch.setattr(of, "_BRAIN", str(d / "brain"))
    seen = {}

    def palsu(daftar, system, timeout=70, lokal=None):
        seen["prompt"] = daftar[0][1]
        assert len(daftar) == 3                                    # dua panggilan: separuh trade masing-masing (hindari jawaban terpotong)
        return [{"ok": True, "json": {"trade": [{"pair": "P0/USDT", "keputusan": "k", "penilaian": "p", "jenis": "parameter", "pelajaran": "l"}]}},
                {"ok": True, "json": {"trade": [{"pair": "P1/USDT", "keputusan": "k", "penilaian": "p", "jenis": "pasar", "pelajaran": "l"}]}},
                {"ok": True, "json": {"ringkasan": "Saya bertanggung jawab.",
                                      "pola_kesalahan": ["SL terlalu lebar"], "komitmen": ["usul SL lebih ketat"], "yang_perlu_dibahas_di_rapat": []}}]
    monkeypatch.setattr(of, "_tanya_banyak", palsu)
    r = of.pertanggungjawaban(10)
    assert r["ok"] and "P0/USDT" in seen["prompt"] and "FAKTA" in seen["prompt"]
    pj = of.pj_terbaru()
    assert pj["isi"]["pola_kesalahan"] == ["SL terlalu lebar"] and pj["n"] == 3 and len(pj["isi"]["trade"]) == 2
    assert any("pertanggungjawaban" in m["teks"].lower() for m in of.memori_ketua_terbaru(5))
    assert of._PJ_KATA.search("minta pertanggung jawaban 10 trade terakhir")


def test_monitor_ketua_status_prompt_dan_reaksi(monkeypatch, tmp_path):
    d = tmp_path / "data"
    (d / "live").mkdir(parents=True)
    (d / "brain").mkdir()
    monkeypatch.setattr(of, "_BRAIN", str(d / "brain"))
    base = time.time() - 100
    (d / "paper_baseline.json").write_text(json.dumps({"ts": base, "modal": 10000.0}))
    (d / "capital.json").write_text(json.dumps({"initial_capital": 10000, "peak_equity": 10000, "last_known_equity": 10000}))
    (d / "trades.jsonl").write_text(json.dumps({"pair": "A", "pnl_quote": -50.0, "closed_at": base + 10}) + "\n" + json.dumps({"pair": "B", "pnl_quote": -999.0, "closed_at": base - 500}) + "\n")
    (d / "live" / "runtime_state.json").write_text(json.dumps({"current_equity": 9800.0, "total_unrealized_pnl_quote": -150.0, "positions": [1, 2], "cash_quote": 7000}))
    m = of.pnl_monitor()
    assert m["realized"] == -50.0 and m["n_trade"] == 1                              # trade sebelum baseline tidak dihitung
    assert m["unrealized"] == -150.0 and m["pnl"] == -200.0 and m["pnl_pct"] == -2.0 and m["status"] == "waspada"
    b = of.blok_monitor_ketua()
    assert "WASPADA" in b and "CONCERN" in b and "tidak mengalahkan pagar risiko" in b
    monkeypatch.setattr(of, "agen_keys", lambda: [])
    assert of.pantau_ketua(time.time()) is True                                      # status berubah -> Ketua bereaksi
    assert of.pantau_ketua(time.time() + 5) is False                                 # tidak spam
    ev = of.peristiwa_sejak(0, 20)
    assert any(e["jenis"] == "monitor" and "memburuk" in e["teks_a"] for e in ev)
    (d / "live" / "runtime_state.json").write_text(json.dumps({"current_equity": 9600.0, "positions": []}))
    assert of.pnl_monitor()["status"] == "bahaya" and "BAHAYA" in of.blok_monitor_ketua()
