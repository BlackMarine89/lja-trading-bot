"""Auditor: autopsi trade exit (profit optimal? loss tepat?) dan inspeksi sistem + pekerjaan karyawan."""
import json
import time

from core.brain import v2_autopsi as ap, v2_inspeksi as ins


def _candles(t0, harga):
    """candle 15 menit dari t0 (detik) dengan harga penutupan berurutan; high=close*1.001, low=close*0.999"""
    return [[int((t0 + i * 900) * 1000), h, h * 1.001, h * 0.999, h, 1.0] for i, h in enumerate(harga)]


def _trade(**kw):
    t = {"trade_id": "t1", "pair": "AAA/USDT", "entry_price": 100.0, "exit_price": 101.4, "opened_at": 1000.0, "closed_at": 1000.0 + 6 * 900,
         "pnl_quote": 9.0, "pnl_pct": 1.0, "pnl_pct_gross": 1.4, "hold_minutes": 90.0, "max_profit_pct": 2.0, "mae_pct": 0.0,
         "sl_pct": 0.08, "tp_pct": 0.16, "exit_reason": "PROFIT FLOOR STOP"}
    t.update(kw)
    return t


def test_profit_terlalu_dini_bila_harga_naik_lagi_sesudah_exit():
    t = _trade()
    harga = [100, 100.8, 101.5, 102.0, 101.6, 101.5, 101.4] + [102, 103.5, 104.2, 104.0, 103.8, 103.0, 102.5, 102.0] * 2   # naik lagi sampai ~104 sesudah exit
    a = ap.analisis_trade(t, _candles(1000.0, harga))
    assert a["hasil"] == "profit" and a["verdict"] == "TERLALU DINI" and a["metrik"]["pasca_max_pct"] >= 1.5
    assert any("partial" in s.lower() for s in a["saran"]) and a["counterfactual"]["tutup_di_puncak_pct"] >= 2.0


def test_profit_optimal_dan_mengembalikan_keuntungan():
    harga = [100, 101, 102, 101.5, 101.4] + [101.0, 100.9, 100.8, 100.7] * 4                      # tidak naik lagi sesudah exit
    a = ap.analisis_trade(_trade(exit_price=101.9, pnl_pct_gross=1.9, max_profit_pct=2.0), _candles(1000.0, harga))
    assert a["verdict"] == "OPTIMAL"
    b = ap.analisis_trade(_trade(exit_price=100.7, pnl_pct_gross=0.7, max_profit_pct=2.5), _candles(1000.0, harga))
    assert b["verdict"] == "MENGEMBALIKAN KEUNTUNGAN" and any("MFE" in s for s in b["saran"])


def test_loss_tepat_bila_terus_turun_dan_pulih_bila_kembali_ke_entry():
    t = _trade(pnl_quote=-50.0, pnl_pct=-5.5, pnl_pct_gross=-5.0, exit_price=95.0, max_profit_pct=0.4, hold_minutes=480.0, closed_at=1000.0 + 32 * 900,
               exit_reason="HERMES_EXIT")
    turun = [100, 99, 98, 97, 96.5, 96, 95.5] * 4 + [95, 94, 93, 92.5, 92, 91.8, 91.5, 91.0] * 2
    a = ap.analisis_trade(t, _candles(1000.0, turun))
    assert a["hasil"] == "loss" and a["verdict"].startswith("TEPAT") and a["metrik"]["pasca_min_pct"] <= -1.0
    assert any("−2%" in x for x in a["temuan"]) and a["metrik"]["pakai_jarak_sl_pct"] == round(5.0 / 8.0 * 100)
    pulih = [100, 99, 98, 97, 96, 95.5, 95] * 4 + [95, 97, 99, 100.5, 101, 101.5, 101, 100.8] * 2
    b = ap.analisis_trade(t, _candles(1000.0, pulih))
    assert "TERLALU DINI" in b["verdict"] and b["metrik"]["pulih_ke_entry"] is True


def test_tinjau_baru_menunggu_jendela_pasca_exit_dan_tidak_ganda(tmp_path, monkeypatch):
    now = 1_000_000.0
    monkeypatch.setattr(ap, "AUTOPSI_PATH", str(tmp_path / "a.jsonl"))
    monkeypatch.setattr(ap, "TRADES_PATH", str(tmp_path / "t.jsonl"))
    ts = [_trade(trade_id="lama", closed_at=now - 5 * 3600, opened_at=now - 7 * 3600), _trade(trade_id="baru", closed_at=now - 1 * 3600, opened_at=now - 3 * 3600)]
    (tmp_path / "t.jsonl").write_text("\n".join(json.dumps(x) for x in ts) + "\n")
    panggil = []
    def fake(pair, a, b):
        panggil.append(pair)
        return _candles(a, [100 + (i % 3) * 0.3 for i in range(40)])
    hasil = ap.tinjau_baru(ambil=fake, sekarang=now, simpan_catatan=False)
    assert [h["trade_id"] for h in hasil] == ["lama"]                                         # 'baru' belum 4 jam
    assert ap.tinjau_baru(ambil=fake, sekarang=now, simpan_catatan=False) == []               # sudah diautopsi
    assert [h["trade_id"] for h in ap.tinjau_baru(ambil=fake, sekarang=now + 4 * 3600, simpan_catatan=False)] == ["baru"]


def _repo(tmp_path, realized=70.0, trades_sum=75.0, posisi=None, runs=None):
    d = tmp_path / "data"; (d / "brain").mkdir(parents=True, exist_ok=True)
    (d / "trades.jsonl").write_text(json.dumps({"pnl_quote": trades_sum}) + "\n")
    (d / "paper_wallet_state.json").write_text(json.dumps({"cash_quote": 10000 + realized - 900, "realized_pnl": realized, "starting_balance": 10000}))
    (d / "paper_positions.json").write_text(json.dumps(posisi if posisi is not None else [{"pair": "P/USDT", "entry_price": 10, "qty": 90, "stop_loss": 9, "opened_at": time.time() - 3600}]))
    (d / "brain" / "v2_runs.jsonl").write_text("\n".join(json.dumps(r) for r in (runs or [])) + ("\n" if runs else ""))
    return str(tmp_path)


def test_inspeksi_menemukan_selisih_dompet_posisi_tanpa_sl_dan_unit_lemah(tmp_path):
    repo = _repo(tmp_path, posisi=[{"pair": "X/USDT", "entry_price": 10, "qty": 90, "stop_loss": 0, "opened_at": time.time() - 9 * 3600}],
                 runs=[{"jalur": "hold", "ts": time.time() - 1800, "pipeline_ms": 20000}])
    kpi = {"juri": {"calls": 70, "ok_pct": 60, "cancel_pct": 30, "p50_s": 20, "skill_rho": -0.3, "models": [{"model": "m1", "ok_pct": 50}]},
           "penantang": {"calls": 70, "ok_pct": 98, "cancel_pct": 1, "p50_s": 6, "skill_rho": 0.1, "models": []}}
    lap = ins.inspeksi(repo=repo, kpi=kpi, cek_proses=False, env={})
    ids = {x["id"]: x["tingkat"] for x in lap["temuan"]}
    assert ids["akuntansi_realized"] == "kritis" and ids["tanpa_sl"] == "kritis" and ids["hold_macet"] == "kritis"
    assert ids["unit_valid_juri"] == "perhatian" and ids["unit_batal_juri"] == "info" and ids["unit_skill_juri"] == "info" and "unit_valid_penantang" not in ids
    assert ids["posisi_tua"] == "info" and lap["status"] == "KRITIS" and "juri" in lap["rapor_unit"]


def test_inspeksi_sehat_bila_tidak_ada_masalah(tmp_path):
    repo = _repo(tmp_path, realized=70.0, trades_sum=70.0, runs=[{"jalur": "hold", "ts": time.time() - 60, "pipeline_ms": 20000},
                                                               {"jalur": "entry", "ts": time.time() - 60, "pipeline_ms": 100000}])
    lap = ins.inspeksi(repo=repo, kpi={"juri": {"calls": 70, "ok_pct": 95, "cancel_pct": 2, "p50_s": 9, "skill_rho": 0.1, "models": []}}, cek_proses=False, env={})
    assert lap["status"] == "SEHAT" and not [x for x in lap["temuan"] if x["tingkat"] != "info"]


def test_blok_prompt_ketua_memuat_autopsi_dan_pola(tmp_path, monkeypatch):
    from core.brain import v2_memory as vm, v2_auditor as va
    monkeypatch.setattr(vm, "DB_PATH", str(tmp_path / "m.db"))
    now = time.time()
    va.simpan("r", now - 7200, "audit", [{"jenis": "autopsi_profit", "tingkat": "perhatian", "pair": "A/USDT", "kunci": "a1", "catatan": "A/USDT +9 — TERLALU DINI: harga naik lagi 4%"},
                                         {"jenis": "pola_exit", "tingkat": "perhatian", "kunci": "p1", "catatan": "Pola 10 profit: 6 keluar terlalu dini"}])
    b = va.blok_prompt()
    assert "TERLALU DINI" in b and "Pola 10 profit" in b and "TIDAK MENGIKAT" in b                 # 2 jam lalu: tetap masuk (autopsi berlaku 24 jam)


def test_tick_menjalankan_autopsi_dan_inspeksi_berkala(monkeypatch, tmp_path):
    from core.brain import v2_office as of
    from core.brain import v2_memory as vm
    monkeypatch.setattr(vm, "DB_PATH", str(tmp_path / "m.db")); of._siap.clear()
    monkeypatch.setattr(of, "SCHED_PATH", str(tmp_path / "s.json")); monkeypatch.setattr(of, "OVERRIDE_PATH", str(tmp_path / "o.json"))
    monkeypatch.setattr(of, "_tenang", lambda: False); monkeypatch.setattr(of, "obrolan_pantry_baru", lambda: 0); monkeypatch.setattr(of, "perbarui_catatan_ketua", lambda: 0)
    monkeypatch.setattr(of, "kpi_unit", lambda w=0: {})
    n = {"a": 0, "i": 0}
    monkeypatch.setattr(ap, "tinjau_baru", lambda *a, **k: n.__setitem__("a", n["a"] + 1) or [])
    monkeypatch.setattr(ins, "jalankan", lambda **k: n.__setitem__("i", n["i"] + 1) or {"status": "SEHAT", "ringkas": "ok", "temuan": []})
    t = time.time()
    did = of._tick(t)
    assert "inspeksi" in did and n == {"a": 1, "i": 1}
    of._tick(t + 60)
    assert n == {"a": 1, "i": 1}                                                                 # belum jatuh tempo
    of._tick(t + 400)
    assert n["a"] == 2 and n["i"] == 1                                                           # autopsi tiap 5 menit, inspeksi tiap 3 jam


def test_inspeksi_akuntansi_hanya_sejak_baseline(tmp_path):
    import json, time
    from core.brain import v2_inspeksi as ins
    d = tmp_path / "data"
    d.mkdir()
    b = time.time() - 1000
    tr = [{"pnl_quote": -600.0, "closed_at": b - 500}, {"pnl_quote": 40.0, "closed_at": b + 10}, {"pnl_quote": 2.7, "closed_at": b + 20}]
    (d / "trades.jsonl").write_text("\n".join(json.dumps(t) for t in tr))
    (d / "paper_wallet_state.json").write_text(json.dumps({"cash_quote": 10042.7, "realized_pnl": 42.7, "starting_balance": 10000}))
    (d / "paper_positions.json").write_text("[]")
    (d / "paper_baseline.json").write_text(json.dumps({"ts": b}))
    r = ins.inspeksi(repo=str(tmp_path), cek_proses=False)
    ids = {t["id"]: t for t in r["temuan"]}
    assert "akuntansi_realized" not in ids                                    # tidak ada selisih palsu
    assert "riwayat_pra_baseline" in ids and ids["riwayat_pra_baseline"]["tingkat"] == "info" and "-600.00" in ids["riwayat_pra_baseline"]["judul"]
    (d / "paper_baseline.json").unlink()                                      # tanpa baseline: perilaku lama
    r2 = ins.inspeksi(repo=str(tmp_path), cek_proses=False)
    assert any(t["id"] == "akuntansi_realized" for t in r2["temuan"])
