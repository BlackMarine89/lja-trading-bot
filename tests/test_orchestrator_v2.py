"""Orchestrator V2: logika gerbang (veto per pair, audit, fail-closed) dengan LLM yang di-stub."""
import time
import json

import pytest

from core.brain import orchestrator as o1
from core.brain import orchestrator_v2 as o2


def _resp(model, obj, ok=True, ms=5):
    return {"model": model, "ok": ok, "response": json.dumps(obj) if ok else "", "error": "" if ok else "timeout",
            "latency_ms": ms}


def _shortlist():
    return [
        {"pair": "AAA/USDT", "price": 1.0, "rsi": 30, "vol_ratio": 1.5, "atr_pct": 2.0, "change_24h": -2.0},
        {"pair": "BBB/USDT", "price": 2.0, "rsi": 35, "vol_ratio": 1.1, "atr_pct": 3.0, "change_24h": 1.0},
    ]


def _install(monkeypatch, *, analis=0.8, cancel=None, risk=0.3, jury=70, local_pass=True, ketua=None,
             responders=None):
    """Pasang stub. cancel: {pair: skor} untuk SEMUA penantang; responders: jumlah model yang menjawab per stage."""
    cancel = cancel or {}
    responders = responders or {}

    async def fake_cloud(session, sem, model, prompt, system, timeout=25):
        key = None
        for nm, lst in (("pasar", o2.ANALIS_PASAR), ("konteks", o2.ANALIS_KONTEKS), ("penantang", o2.PENANTANG),
                        ("risk", o2.RISK_REVIEWER), ("juri", o2.JURI)):
            names = [m["name"] for m in lst]
            if model in names:
                key = (nm, names.index(model))
                break
        if key is None:                                   # panel posisi memakai model yang sama; abaikan
            key = ("pasar", 0)
        nm, idx = key
        if idx >= responders.get(nm, 99):
            return _resp(model, None, ok=False)
        if nm == "pasar":
            if "POSISI TERBUKA" in prompt and "KANDIDAT (hanya" not in prompt:
                return _resp(model, {"pairs": [{"pair": "OPEN/USDT", "thesis_valid": True, "hint": "HOLD", "reason": "x"}]})
            return _resp(model, {"pairs": [{"pair": "AAA/USDT", "score": analis, "reason": "ok"},
                                           {"pair": "BBB/USDT", "score": None, "reason": "null"}]})
        if nm == "konteks":
            return _resp(model, {"context_score": 0.6, "label": "NEUTRAL", "reasons": ["a"], "risk_events": []})
        if nm == "penantang":
            return _resp(model, {"pairs": [{"pair": p, "cancel_score": c, "reasons": ["r"]} for p, c in cancel.items()]
                                  or [{"pair": "AAA/USDT", "cancel_score": 0.1, "reasons": []}]})
        if nm == "risk":
            return _resp(model, {"pairs": [{"pair": "AAA/USDT", "risk_score": risk, "max_loss_pct": -3, "sl_ok": True,
                                            "warnings": ["w"]}]})
        return _resp(model, {"pairs": [{"pair": "AAA/USDT", "buy_score": jury, "confidence": 0.7}]})

    async def fake_local(session, model, prompt, system, timeout=8):
        return _resp(model, {"pass": local_pass, "issues": ["x"] if not local_pass else []})

    monkeypatch.setattr(o2, "_call_cloud", fake_cloud)
    monkeypatch.setattr(o2, "_call_local", fake_local)
    monkeypatch.setattr(o2, "OLLAMA_API_KEY", "k")
    monkeypatch.setattr(o2, "_teknikal", lambda p: "EMA:UP")
    monkeypatch.setattr(o2, "_riwayat", lambda p: "")
    k = ketua if ketua is not None else {
        "entries": [{"pair": "AAA/USDT", "confidence": 0.8, "approve": True, "reason": "bagus"}],
        "exits": [], "holds": [], "analysis": "ok", "model": "Ketua (glm-5.2)"}
    monkeypatch.setattr(o1, "evaluate_master_decision", lambda *a, **kw: dict(k))


def _jalan(positions=None, **kw):
    return o2.evaluate_master_decision_v2(
        _shortlist(), {"label": "NEUTRAL", "score": 0, "summary": ""}, {"pair_scores": {}}, positions or [], 10000,
        context={"regime": "TRENDING", "fng": {"value": 50, "label": "Neutral"}, "news_items": []}, **kw)


def test_semua_setuju_entry_lolos(monkeypatch):
    _install(monkeypatch)
    d = _jalan()
    assert [e["pair"] for e in d["entries"]] == ["AAA/USDT"]
    assert d["v2"]["audit_pass"] is True
    assert d["v2"]["stages"]["analis_pasar"]["models"] == 6


def test_veto_per_pair(monkeypatch):
    _install(monkeypatch, cancel={"AAA/USDT": 0.9})
    d = _jalan()
    assert d["entries"] == []
    assert "AAA/USDT" in d["v2"]["veto_pairs"]


def test_veto_tidak_global(monkeypatch):
    """Veto satu pair tidak boleh membatalkan pair lain."""
    _install(monkeypatch, cancel={"BBB/USDT": 0.95})
    d = _jalan()
    assert [e["pair"] for e in d["entries"]] == ["AAA/USDT"]


def test_skor_null_tidak_menjatuhkan(monkeypatch):
    _install(monkeypatch)                        # BBB memakai score None di stub
    assert _jalan() is not None


def test_analis_kurang_responden_entry_ditutup(monkeypatch):
    _install(monkeypatch, responders={"pasar": 1})
    d = _jalan()
    assert d["entries"] == []
    assert d["v2"].get("entry_diblokir_panel")


def test_penantang_kurang_responden_entry_ditutup(monkeypatch):
    _install(monkeypatch, responders={"penantang": 1})
    d = _jalan()
    assert d["entries"] == []


def test_risk_reviewer_keduanya_tinggi_blok(monkeypatch):
    _install(monkeypatch, risk=0.95)
    d = _jalan()
    assert d["entries"] == []
    assert any(x["alasan"].startswith("diblokir") for x in d["v2"]["audit_dropped"])


def test_juri_rendah_hanya_informasi_untuk_ketua():
    kw = dict(cover={"AAA/USDT"}, veto={}, blok_risk={}, jury={"AAA/USDT": 10}, open_pairs=set(), n_open=0, entry_diizinkan=True)
    ketua = {"pair": "AAA/USDT", "confidence": 0.9}
    d, buang = o2.audit_deterministik({"entries": [ketua]}, **kw)
    assert d["entries"] == [ketua] and buang == []
    for jalur in ("belajar", "pola_pemenang", "mufakat"):               # jalur Python/tim tetap memakai ambangnya
        d, buang = o2.audit_deterministik({"entries": [{**ketua, jalur: True}]}, **kw)
        assert d["entries"] == [] and "juri" in buang[0]["alasan"]


def test_auditor_lokal_menolak(monkeypatch):
    monkeypatch.setenv("AUDITOR_BISA_MEMBATALKAN", "on")               # perilaku lama, hanya bila diminta
    _install(monkeypatch, local_pass=False)
    d = _jalan()
    assert d["entries"] == []
    assert any("auditor lokal" in x["alasan"] for x in d["v2"]["audit_dropped"])


def test_auditor_lokal_hanya_informasi_secara_bawaan(monkeypatch):
    monkeypatch.delenv("AUDITOR_BISA_MEMBATALKAN", raising=False)
    _install(monkeypatch, local_pass=False)
    d = _jalan()
    assert [e["pair"] for e in d["entries"]] == ["AAA/USDT"]
    assert d["v2"].get("auditor_tidak_setuju")


def test_entry_pair_di_luar_kandidat_dibuang(monkeypatch):
    k = {"entries": [{"pair": "ZZZ/USDT", "confidence": 0.9, "approve": True, "reason": "x"}], "exits": [],
         "holds": [], "analysis": "ok", "model": "Ketua (glm-5.2)"}
    _install(monkeypatch, ketua=k)
    d = _jalan()
    assert d["entries"] == []


def test_exit_bukan_posisi_dibuang_exit_posisi_lolos(monkeypatch):
    k = {"entries": [], "exits": [{"pair": "OPEN/USDT", "action": "EXIT", "reason": "x"},
                                  {"pair": "GHOST/USDT", "action": "EXIT", "reason": "y"}],
         "holds": [], "analysis": "ok", "model": "Ketua (glm-5.2)"}
    _install(monkeypatch, ketua=k)
    d = _jalan(positions=[{"pair": "OPEN/USDT", "pnl_pct": -1.0, "hold_min": 100, "current_price": 1, "stop_loss": 0.9}])
    assert [x["pair"] for x in d["exits"]] == ["OPEN/USDT"]


def test_tanpa_kunci_cloud_kembali_ke_v1(monkeypatch):
    _install(monkeypatch)
    monkeypatch.setattr(o2, "OLLAMA_API_KEY", "")
    assert _jalan() is None


def test_gerbang_risiko_entry_ditutup(monkeypatch):
    _install(monkeypatch)
    d = _jalan(gerbang_entry_tutup="COOLDOWN")
    assert d["entries"] == []


def test_slot_penuh_membatasi_entry(monkeypatch):
    k = {"entries": [{"pair": "AAA/USDT", "confidence": 0.9, "approve": True, "reason": "x"}], "exits": [],
         "holds": [], "analysis": "ok", "model": "Ketua (glm-5.2)"}
    _install(monkeypatch, ketua=k)
    pos = [{"pair": f"P{i}/USDT", "pnl_pct": 0, "hold_min": 1} for i in range(8)]
    d = _jalan(positions=pos)
    assert d["entries"] == []


def test_ketua_gagal_memakai_fallback_dan_ditandai(monkeypatch):
    k = {"entries": [], "exits": [], "holds": [], "analysis": "ok", "model": "Cloud Fast (gemma4:31b)"}
    _install(monkeypatch, ketua=k)
    d = _jalan()
    assert d["v2"].get("fallback")


def test_poll_menggabungkan_dua_jalur(tmp_path, monkeypatch):
    import json, time
    from core.experiments import orchestrator_poll as op
    f_entry, f_hold = tmp_path / "e.json", tmp_path / "h.json"
    now = time.time()
    f_entry.write_text(json.dumps({"ts": now, "entries": [{"pair": "A/USDT"}], "exits": [], "holds": [{"pair": "X/USDT"}]}))
    f_hold.write_text(json.dumps({"ts": now, "entries": [], "exits": [{"pair": "X/USDT"}], "holds": [{"pair": "Y/USDT"}]}))
    monkeypatch.setattr(op, "_DECISION_FILE", str(f_entry))
    monkeypatch.setattr(op, "_HOLD_FILE", str(f_hold))
    op._cache.update(ts=0.0, data=None); op._hold_cache.update(ts=0.0, data=None)
    d = op.get_all_decisions()
    assert [e["pair"] for e in d["entries"]] == ["A/USDT"]
    assert [x["pair"] for x in d["exits"]] == ["X/USDT"]
    assert [h["pair"] for h in d["holds"]] == ["Y/USDT"]       # exit menang atas hold untuk pair yang sama
    f_hold.write_text(json.dumps({"ts": now - 5000, "exits": [{"pair": "X/USDT"}]}))   # hold basi diabaikan
    op._cache.update(ts=0.0, data=None); op._hold_cache.update(ts=0.0, data=None)
    d = op.get_all_decisions()
    assert d["exits"] == [] and [h["pair"] for h in d["holds"]] == ["X/USDT"]


def test_shortlist_campuran_reversal_dan_momentum(monkeypatch):
    from core.brain import orchestrator as o
    monkeypatch.setattr(o, "_calc_rsi_from_ohlcv", lambda p, period=14: 55.0 + int(p[1:].split("/")[0]))
    monkeypatch.setattr(o, "_calc_vol_ratio", lambda p: 1.0)
    monkeypatch.setattr(o, "_calc_atr_pct", lambda p: 3.0)
    monkeypatch.setattr(o, "_perlu_istirahat", lambda p: p == "R2/USDT")
    md = ([{"pair": f"R{i}/USDT", "rsi": 25.0 + i, "vol_ratio": 1.0, "atr_pct": 3.0, "change_24h": -3.0} for i in range(15)]
          + [{"pair": f"M{i}/USDT", "rsi": 55.0 + i, "vol_ratio": 1.0, "atr_pct": 3.0, "change_24h": 1.0 + i} for i in range(8)])
    sl = o.filter_shortlist_pairs(md, set(), "BEAR")
    pairs = [s["pair"] for s in sl]
    assert len(sl) == 20 and len(set(pairs)) == 20
    assert "R2/USDT" not in pairs                                       # pair yang istirahat dilewati
    first8 = [s["setup"] for s in sl[:8]]
    assert first8.count("REVERSAL") == 4 and first8.count("MOMENTUM") == 4   # 8 kandidat pertama memuat keduanya
    assert sl[1]["pair"] == "M7/USDT"                                   # momentum terkuat (24j tertinggi) lebih dulu


def test_istirahat_setelah_tiga_penolakan(tmp_path, monkeypatch):
    import time
    from core.brain import orchestrator as o, v2_memory as vm
    monkeypatch.setattr(vm, "DB_PATH", str(tmp_path / "m.db"))
    for i in range(3):
        vm.catat(f"r{i}", time.time() - 600 + i, [{"fungsi": "entry", "pair": "X/USDT", "aksi": "SKIP", "harga": 1.0}])
    assert o._perlu_istirahat("X/USDT") is True
    vm.catat("r9", time.time(), [{"fungsi": "entry", "pair": "Y/USDT", "aksi": "ENTRY", "harga": 1.0}])
    assert o._perlu_istirahat("Y/USDT") is False


def test_ketua_menerima_kapasitas_modal_dan_size_pct_lolos_audit(monkeypatch):
    _install(monkeypatch, ketua={"entries": [{"pair": "AAA/USDT", "confidence": 0.8, "approve": True, "size_pct": 0.17, "reason": "kuat, porsi besar"}],
                                 "exits": [], "holds": [], "analysis": "ok", "model": "Ketua (glm-5.2)"})
    tangkap = {}

    def cegat(*a, **kw):
        tangkap["ctx"] = kw.get("panel_ctx", "")
        return {"entries": [{"pair": "AAA/USDT", "confidence": 0.8, "approve": True, "size_pct": 0.17, "reason": "kuat, porsi besar"}],
                "exits": [], "holds": [], "analysis": "ok", "model": "Ketua (glm-5.2)"}
    monkeypatch.setattr(o1, "evaluate_master_decision", cegat)
    kap = {"equity": 10000.0, "used_pct": 0.36, "n_open": 4, "slot_sisa": 4, "sisa_pct": 0.54, "rata_per_slot": 0.135, "penuh": False}
    d = o2.evaluate_master_decision_v2(_shortlist(), {"label": "NEUTRAL", "score": 0, "summary": ""}, {"pair_scores": {}}, [], 10000,
                                       context={"regime": "TRENDING", "fng": {"value": 50, "label": "Neutral"}, "news_items": [], "kapasitas": kap})
    assert "KAPASITAS MODAL" in tangkap["ctx"] and "size_pct" in tangkap["ctx"] and "36%" in tangkap["ctx"] and "13.5%" in tangkap["ctx"]
    assert d["entries"][0]["size_pct"] == 0.17                                            # pilihan Ketua tetap sampai ke eksekusi (pagar ada di main/sizer)


def test_ketua_penuh_veto_tetap_sampai_ketua_dan_tim_tidak_membuka(monkeypatch):
    monkeypatch.setenv("KETUA_PENUH", "on")
    monkeypatch.setenv("TIER_ENTRY_MODE", "enforce")
    dilihat = {}
    _install(monkeypatch, cancel={"AAA/USDT": 0.99})
    asli = o1.evaluate_master_decision

    def ketua(sl, *a, **kw):
        dilihat["pairs"] = [s.get("pair") for s in sl]
        return asli(sl, *a, **kw)
    monkeypatch.setattr(o1, "evaluate_master_decision", ketua)
    d = _jalan()
    assert "AAA/USDT" in dilihat["pairs"]                                # veto penantang hanya informasi
    assert [e["pair"] for e in d["entries"]] == ["AAA/USDT"]
    monkeypatch.setattr(o1, "evaluate_master_decision", lambda *a, **kw: {"entries": [], "exits": [], "holds": [], "analysis": "tolak semua", "model": "uji"})
    d = _jalan()
    assert d["entries"] == []                                            # Ketua menolak: mufakat dan trade belajar tidak membuka


def test_ketua_penuh_panel_gagal_tetap_sampai_ketua(monkeypatch):
    monkeypatch.setenv("KETUA_PENUH", "on")
    _install(monkeypatch, responders={"pasar": 1})
    d = _jalan()
    assert [e["pair"] for e in d["entries"]] == ["AAA/USDT"]
    assert d["v2"].get("entry_diblokir_panel")


def test_ketua_penuh_batas_waktu_panel_tetap_sampai_ketua(monkeypatch):
    import asyncio
    monkeypatch.setenv("KETUA_PENUH", "on")
    monkeypatch.setenv("PANEL_BATAS_S", "1")
    _install(monkeypatch)
    asli = o2._stage3

    async def lambat(*a, **k):
        await asyncio.sleep(30)
        return await asli(*a, **k)
    monkeypatch.setattr(o2, "_stage3", lambat)
    t = time.time()
    d = _jalan()
    assert time.time() - t < 10
    assert [e["pair"] for e in d["entries"]] == ["AAA/USDT"] and d["v2"]["entry_diblokir_panel"] == "batas waktu panel"
