"""Memori keputusan tim orkestra (v2_memory), jejak percakapan (v2_live), dan integrasinya di V2."""
import json
import time

from core.brain import orchestrator as o1
from core.brain import orchestrator_v2 as o2
from core.brain import v2_live as live
from core.brain import v2_memory as mem


def test_catat_riwayat_dan_urutan():
    t = time.time()
    mem.catat("r1", t - 7200, [{"fungsi": "entry", "pair": "A/USDT", "aksi": "SKIP", "harga": 10.0, "alasan": "lemah"}])
    mem.catat("r2", t - 600, [{"fungsi": "hold", "pair": "A/USDT", "aksi": "HOLD", "harga": 11.0, "alasan": "tesis utuh",
                               "panel": {"x": 1}}])
    r = mem.riwayat("A/USDT")
    assert [x["aksi"] for x in r] == ["HOLD", "SKIP"]          # terbaru dulu
    assert r[0]["panel"] == {"x": 1}
    assert mem.riwayat("A/USDT", fungsi="entry")[0]["aksi"] == "SKIP"
    assert mem.riwayat("TIDAK/ADA") == []


def test_konteks_prompt_membandingkan_harga_dan_meminta_alasan_baru():
    t = time.time()
    mem.catat("r1", t - 3600, [{"fungsi": "hold", "pair": "A/USDT", "aksi": "HOLD", "harga": 10.0, "alasan": "tesis utuh"}])
    teks = mem.konteks_prompt([], {"A/USDT": 11.0}, posisi=[{"pair": "A/USDT"}])
    assert "A/USDT" in teks and "hold/HOLD" in teks and "+10.00%" in teks
    assert "ALASAN BARU" in teks
    assert mem.konteks_prompt(["B/USDT"], {}) == ""            # tanpa riwayat -> tidak menyisipkan apa pun


def test_ringkas():
    mem.catat("r1", time.time(), [{"fungsi": "exit", "pair": "Z/USDT", "aksi": "EXIT", "alasan": "x"},
                                  {"fungsi": "entry", "pair": "Y/USDT", "aksi": "VETO", "alasan": "y"}])
    r = mem.ringkas()
    assert r["total"] == 2 and r["per"]["exit/EXIT"] == 1 and r["pair_unik"] == 2


def test_live_dan_arsip_percakapan(tmp_path):
    live.mulai("run1", {"n": 1})
    live.event("analis_pasar", "m1", "working")
    live.event("analis_pasar", "m1", "ok", ms=1200, teks="Terbaik A 0.8")
    a = live.baca_live()
    assert a["status"] == "berjalan" and a["agen"]["analis_pasar|m1"]["state"] == "ok"
    assert a["agen"]["analis_pasar|m1"]["teks"] == "Terbaik A 0.8"
    live.selesai({"entry": [], "hold": [], "exit": []}, {"model": "x"})
    b = live.baca_live()
    assert b["status"] == "selesai"
    chat = live.baca_chat(1)[0]
    assert chat["run_id"] == "run1" and any(m["teks"] == "Terbaik A 0.8" for m in chat["pesan"])


def _stub(monkeypatch, capture):
    async def fake_cloud(session, sem, model, prompt, system, timeout=25):
        for nm, lst in (("pasar", o2.ANALIS_PASAR), ("konteks", o2.ANALIS_KONTEKS), ("penantang", o2.PENANTANG),
                        ("risk", o2.RISK_REVIEWER), ("juri", o2.JURI)):
            if model in [m["name"] for m in lst]:
                key = nm
                break
        else:
            key = "pasar"
        ok = lambda o: {"model": model, "ok": True, "response": json.dumps(o), "latency_ms": 5}
        if key == "pasar":
            return ok({"pairs": [{"pair": "AAA/USDT", "score": 0.7, "reason": "baik"}]})
        if key == "konteks":
            return ok({"context_score": 0.6, "label": "NEUTRAL", "reasons": ["a"], "risk_events": []})
        if key == "penantang":
            return ok({"pairs": [{"pair": "AAA/USDT", "cancel_score": 0.2, "reasons": []}]})
        if key == "risk":
            return ok({"pairs": [{"pair": "AAA/USDT", "risk_score": 0.3, "max_loss_pct": -3, "sl_ok": True, "warnings": []}]})
        return ok({"pairs": [{"pair": "AAA/USDT", "buy_score": 70, "confidence": 0.7}]})

    async def fake_local(session, model, prompt, system, timeout=8):
        return {"model": model, "ok": True, "response": json.dumps({"pass": True, "issues": []}), "latency_ms": 3}

    def fake_master(*a, **kw):
        capture.append(kw.get("panel_ctx", ""))
        return {"entries": [{"pair": "AAA/USDT", "confidence": 0.8, "approve": True, "reason": "bagus"}],
                "exits": [{"pair": "OPEN/USDT", "action": "EXIT", "reason": "tesis batal"}],
                "holds": [{"pair": "H/USDT", "reason": "utuh"}], "analysis": "ok", "model": "Ketua (glm-5.2)"}

    monkeypatch.setattr(o2, "_call_cloud", fake_cloud)
    monkeypatch.setattr(o2, "_call_local", fake_local)
    monkeypatch.setattr(o2, "OLLAMA_API_KEY", "k")
    monkeypatch.setattr(o2, "_teknikal", lambda p: "EMA:UP")
    monkeypatch.setattr(o2, "_riwayat", lambda p: "")
    monkeypatch.setattr(o1, "evaluate_master_decision", fake_master)


def _jalan():
    sl = [{"pair": "AAA/USDT", "price": 1.0, "rsi": 30, "vol_ratio": 1.5, "atr_pct": 2.0}]
    pos = [{"pair": "OPEN/USDT", "pnl_pct": -1.0, "hold_min": 100, "current_price": 5.0, "stop_loss": 4.0},
           {"pair": "H/USDT", "pnl_pct": 0.5, "hold_min": 50, "current_price": 2.0, "stop_loss": 1.5}]
    return o2.evaluate_master_decision_v2(sl, {"label": "N", "score": 0, "summary": ""}, {"pair_scores": {}}, pos, 10000,
                                          context={"regime": "TRENDING", "fng": {}, "news_items": []})


def test_siklus_v2_mencatat_tiga_fungsi_dan_percakapan(monkeypatch):
    cap = []
    _stub(monkeypatch, cap)
    d = _jalan()
    f = d["v2"]["fungsi"]
    assert [x["aksi"] for x in f["entry"]] == ["ENTRY"] and [x["pair"] for x in f["exit"]] == ["OPEN/USDT"]
    assert [x["pair"] for x in f["hold"]] == ["H/USDT"]
    aksi = {(r["fungsi"], r["pair"]): r["aksi"] for r in mem.ringkas(50)["terbaru"]}
    assert aksi[("entry", "AAA/USDT")] == "ENTRY" and aksi[("exit", "OPEN/USDT")] == "EXIT" and aksi[("hold", "H/USDT")] == "HOLD"
    chat = live.baca_chat(1)[0]
    stages = {m["stage"] for m in chat["pesan"]}
    assert {"analis_pasar", "penantang", "juri", "ketua"} <= stages
    assert chat["keputusan"]["entry"][0]["pair"] == "AAA/USDT"


def test_siklus_kedua_membaca_keputusan_sebelumnya(monkeypatch):
    cap = []
    _stub(monkeypatch, cap)
    _jalan()
    _jalan()
    assert "RIWAYAT KEPUTUSAN TIM SEBELUMNYA" not in cap[0]      # siklus pertama: belum ada ingatan
    assert "RIWAYAT KEPUTUSAN TIM SEBELUMNYA" in cap[1]
    assert "OPEN/USDT" in cap[1] and "exit/EXIT" in cap[1]


def test_pengalaman_menilai_keputusan_kontrafaktual(tmp_path, monkeypatch):
    import json, time
    from core.brain import llm_team_stats as lts, v2_experience as x, v2_memory as vm
    runs, labels = tmp_path / "r.jsonl", tmp_path / "l.json"
    monkeypatch.setattr(lts, "RUNS_PATH", str(runs)); monkeypatch.setattr(lts, "LABELS_PATH", str(labels))
    monkeypatch.setattr(vm, "DB_PATH", str(tmp_path / "m.db")); monkeypatch.setattr(x, "OUT_PATH", str(tmp_path / "x.json"))
    t = time.time() - 20000
    runs.write_text("\n".join(json.dumps({"run_id": f"r{i}", "ts": t + i}) for i in range(10)) + "\n")
    lab, rows = {}, []
    for i in range(10):
        lab[f"{t + i:.0f}|A/USDT"] = {"f1": 0.1, "f4": 1.5 if i < 4 else -1.0}       # 4 naik (SKIP salah), 6 turun (SKIP benar)
        rows.append({"fungsi": "entry", "pair": "A/USDT", "aksi": "SKIP", "harga": 1.0, "alasan": "x"})
        vm.catat(f"r{i}", t + i, rows[-1:])
    labels.write_text(json.dumps(lab))
    d = x.build()
    s = d["stat"]["entry/SKIP"]
    assert s["n"] == 10 and s["benar_pct"] == 60 and s["n_4j"] == 10
    assert d["terlewat"] and d["terlewat"][0]["ret"] == 1.5
    x._cache.update(ts=0.0, data=None)
    assert "entry/SKIP" in x.prompt_block()
