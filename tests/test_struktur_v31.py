import asyncio
import importlib
import json
import time

import pytest


@pytest.fixture()
def o2(monkeypatch):
    monkeypatch.setenv("ORCH_V2_STRUKTUR", "v31")
    m = importlib.reload(importlib.import_module("core.brain.orchestrator_v2"))
    yield m
    monkeypatch.setenv("ORCH_V2_STRUKTUR", "lama")
    importlib.reload(m)


def test_roster_v31_tanpa_karyawan_baru(o2):
    nama = lambda L: [m["name"] for m in L]
    assert nama(o2.ANALIS_PASAR) == ["deepseek-v4-pro:0813", "nemotron-3-ultra"] and nama(o2.ANALIS_KONTEKS) == ["glm-5.3"]
    assert nama(o2.PENANTANG) == ["gpt-oss:20b"] and nama(o2.RISK_REVIEWER) == ["glm-5.3-flash"] and o2.JURI == []
    assert nama(o2.KEUANGAN) == ["deepseek-v4-pro:0813", "mistral-large-4"]
    assert o2.BENDAHARA["name"] == "nemotron-3-super" and o2.AKUNTAN["name"] == "deepseek-v4.1-flash" and o2.PANEL_POSISI_RISK is None
    aktif = set(nama(o2.ANALIS_PASAR + o2.ANALIS_KONTEKS + o2.PENANTANG + o2.RISK_REVIEWER + o2.KEUANGAN) + [o2.BENDAHARA["name"], o2.AKUNTAN["name"], o2.KETUA["name"]])
    semua_lama = {m["name"] for L in o2._LAMA.values() for m in L}
    assert aktif <= semua_lama | {o2.KETUA["name"]}                      # tidak ada nama baru
    assert set(nama(o2.CADANGAN)) == {"qwen3:8b", "gemma4:31b", "gpt-oss:120b", "mistral-large-3:675b", "kimi-k2.6", "kimi-k3", "minimax-m3", "kimi-k2.7-code", "nemotron-3-nano:30b", "minimax-m2.7"}
    assert not (aktif & set(nama(o2.CADANGAN)))                          # cadangan tidak dipanggil


def test_rubrik_juri_python(o2):
    s1 = {"scores": {"A/USDT": [{"score": 0.9}], "B/USDT": [{"score": 0.2}]}}
    s3 = {"votes": {"A/USDT": [{"cancel": 0.1}], "B/USDT": [{"cancel": 0.8}]}}
    s4 = {"reviews": {"A/USDT": [{"risk": 0.2}], "B/USDT": [{"risk": 0.7}]}}
    o2._FAKTA.set({"A/USDT": {"batal": [], "dukung": ["x", "y"]}, "B/USDT": {"batal": ["a", "b"], "dukung": []}})
    r = o2._stage5_python(["A/USDT", "B/USDT"], s1, s3, s4)
    assert r["jury"]["A/USDT"] > 70 > 30 > r["jury"]["B/USDT"] and r["responders"] == 1


def test_status_bendahara(o2):
    assert o2._status_bendahara(10000, [], {"daily_dd_pct": 0, "consec_losses": 0})["status"] == "hijau"
    assert o2._status_bendahara(10000, [], {"daily_dd_pct": -2.0, "consec_losses": 0})["status"] == "kuning"
    assert o2._status_bendahara(10000, [], {"daily_dd_pct": 0, "consec_losses": 4})["status"] == "merah"


def test_stage_keuangan_agregasi_dan_panel_teks(o2, monkeypatch):
    async def palsu(session, sem, models, prompt_fn, system, timeout, **k):
        j = lambda v: json.dumps({"pairs": [{"pair": "A/USDT", "target_realistis": v, "veto_cost": v < 0.4, "reason": "COST: target jauh"}]})
        return [{"model": m["name"], "role": m["role"], "ok": True, "response": j(0.8 if i == 0 else 0.3), "latency_ms": 5} for i, m in enumerate(models)]
    monkeypatch.setattr(o2, "_stage_calls", palsu)
    biaya = {"A/USDT": {"sl_pct": 4.0, "target_pct": 12.0, "target_source": "resistance", "cost_R": 0.325, "gross_R": 3.0, "net_rr": 2.02, "breakeven_move_pct": 1.3, "lolos": True}}
    r = asyncio.run(o2._stage_keuangan(None, None, ["A/USDT"], biaya, "teks", None))
    d = r["fin"]["A/USDT"]
    assert r["responders"] == 2 and d["veto"] == ["komite_target"] and abs(sum(d["realistis"]) / 2 - 0.55) < 1e-9
    teks = o2._panel_ctx_teks(["A/USDT"], {"scores": {"A/USDT": [{"score": 0.7}]}}, None, {"votes": {}}, None, {"jury": {"A/USDT": 70.0}}, {}, {}, None, True,
                              biaya=biaya, fin=r["fin"], bendahara={"status": "hijau", "teks": "ok"})
    assert "BIAYA: sl_pct=4.0" in teks and "KEUANGAN: target_realistis=0.55" in teks and "VETO-BIAYA oleh komite_target" in teks and "BENDAHARA: status HIJAU" in teks


def test_keuangan_rincian_dan_laporan(tmp_path, monkeypatch):
    monkeypatch.setenv("V2_TRADES_PATH", str(tmp_path / "t.jsonl"))
    monkeypatch.setenv("V2_LAPORAN_BIAYA", str(tmp_path / "lap.json"))
    monkeypatch.setenv("V2_AKUNTAN_STATE", str(tmp_path / "st.json"))
    monkeypatch.setenv("V2_AKUNTAN_LOG", str(tmp_path / "ak.jsonl"))
    monkeypatch.setenv("COST_GATE_LOG", str(tmp_path / "g.jsonl"))
    from core.brain import v2_keuangan as vk
    vk = importlib.reload(vk)
    t = {"trade_id": "x1", "pair": "A/USDT", "notional": 1000.0, "sl_pct": 0.04, "pnl_gross_quote": 20.0, "pnl_quote": 5.0, "fee_entry_quote": 1.0, "fee_exit_quote": 1.0,
         "slippage_cost_quote": 0.5, "spread_cost_quote": 0.1, "tax_paid_quote": 10.0, "cost_profile": "v3.1-cost-aware", "closed_at": time.time(), "exit_reason": "HERMES_EXIT"}
    r = vk.rincian(t)
    assert r["total_cost_usdt"] == 12.6 and r["cost_R"] == round(12.6 / 40, 3) and r["net_R"] == round(5 / 40, 3) and r["gross_R"] == 0.5
    (tmp_path / "t.jsonl").write_text(json.dumps(t) + "\n" + json.dumps(dict(t, trade_id="x2", cost_profile="")) + "\n")
    lap = vk.laporan(equity=10000.0)
    assert lap["n_trade_bertanda_total"] == 1 and lap["pajak"] == 10.0 and lap["bersih"]["sum"] == 5.0 and lap["kotor"]["sum"] == 20.0
    assert abs(lap["biaya_pct_ekuitas"] - 0.126) < 1e-6
