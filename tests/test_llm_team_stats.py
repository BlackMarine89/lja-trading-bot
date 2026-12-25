"""Statistik kinerja tim LLM: metrik operasional, korelasi disesuaikan arah, penjaga data kurang."""
import random

from core.brain import llm_team_stats as S


def _pm(stage, model, ok=True, ms=1000, err=""):
    return {"stage": stage, "model": model, "ok": ok, "ms": ms, "error": err}


def test_operasional_klasifikasi_timeout_dibatalkan_dan_persentil():
    runs = [{"ts": 1.0, "per_model": [
        _pm("analis_pasar", "m1", True, 1000), _pm("analis_pasar", "m1", True, 3000),
        _pm("analis_pasar", "m1", False, 40000, "timeout 40s"),
        _pm("analis_pasar", "m1", False, 40000, "dibatalkan (kuorum tercapai)"),
        _pm("analis_pasar", "m1", False, 100, "bukan JSON/struktur")]}]
    m = S.ops_metrics(runs)["analis_pasar|m1"]
    assert (m["calls"], m["ok"], m["timeout"], m["cancelled"], m["bad"]) == (5, 2, 1, 1, 1)
    assert m["ok_pct"] == 50.0                       # dibatalkan tidak dihitung sebagai kegagalan model
    assert m["p50_ms"] in (1000.0, 3000.0)


def test_spearman_dasar():
    assert abs(S.spearman([1, 2, 3, 4], [10, 20, 30, 40]) - 1) < 1e-9
    assert abs(S.spearman([1, 2, 3, 4], [4, 3, 2, 1]) + 1) < 1e-9
    assert S.spearman([1, 1, 1], [1, 2, 3]) is None


def _runs_dan_label(arah_benar: bool, n_siklus=12, per_siklus=6, jenis="analis", noise=0.5, acak=False):
    rnd = random.Random(7)
    runs, labels = [], {}
    for i in range(n_siklus):
        ts = 1000.0 + i * 600
        skor, peta = {}, {}
        for j in range(per_siklus):
            pair = f"P{j}/USDT"
            x = rnd.random()
            f4 = rnd.uniform(-3, 3) if acak else ((x - 0.5) * 6 * (1 if arah_benar else -1) + rnd.gauss(0, noise))
            if jenis in ("penantang", "risk"):                       # skor tinggi -> harga turun = benar
                f4 = -f4
            skor[pair] = x
            labels[f"{ts:.0f}|{pair}"] = {"f1": None, "f4": f4}
        runs.append({"ts": ts, "skor_model": {jenis: {"mdl": skor}}})
    return runs, labels


def test_analis_berketerampilan_skill_positif():
    runs, labels = _runs_dan_label(True)
    q = S.quality_metrics(runs, labels)["models"]["analis_pasar|mdl"]
    assert q["cukup"] and q["skill_rho"] > 0.5


def test_analis_terbalik_skill_negatif():
    runs, labels = _runs_dan_label(False)
    q = S.quality_metrics(runs, labels)["models"]["analis_pasar|mdl"]
    assert q["skill_rho"] < -0.5


def test_penantang_disesuaikan_arah():
    runs, labels = _runs_dan_label(True, jenis="penantang")
    q = S.quality_metrics(runs, labels)["models"]["penantang|mdl"]
    assert q["skill_rho"] > 0.5                         # cancel tinggi memang diikuti harga turun


def test_acak_hampir_nol():
    runs, labels = _runs_dan_label(True, acak=True, n_siklus=40)
    q = S.quality_metrics(runs, labels)["models"]["analis_pasar|mdl"]
    assert abs(q["skill_rho"]) < 0.25


def test_data_kurang_tidak_menampilkan_angka():
    runs, labels = _runs_dan_label(True, n_siklus=2, per_siklus=3)
    q = S.quality_metrics(runs, labels)["models"]["analis_pasar|mdl"]
    assert q["cukup"] is False and q["skill_rho"] is None


def test_append_dan_report(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "RUNS_PATH", str(tmp_path / "runs.jsonl"))
    monkeypatch.setattr(S, "QUALITY_PATH", str(tmp_path / "q.json"))
    monkeypatch.setattr(S, "_maybe_refresh_quality", lambda: None)
    import time
    S.append_run({"ts": time.time(), "pipeline_ms": 5000, "n_cand": 3,
                  "stages": {"analis_pasar": {"models": 5, "dikirim": 6, "latency_ms": 9000}},
                  "per_model": [_pm("analis_pasar", "deepseek-v4.1-flash", True, 1200)],
                  "ketua": {"model": "Ketua (glm-5.2)", "entries": [], "exits": ["2Z/USDT"], "holds": ["A", "B"],
                            "analysis": "x"}, "veto": ["LINK/USDT"], "audit_dropped": []})
    r = S.get_report()
    assert r["summary"]["runs_24h"] == 1 and r["summary"]["keputusan_24h"]["exits"] == 1
    assert r["summary"]["veto_24h"] == 1
    assert "analis_pasar|deepseek-v4.1-flash" in r["models"]
    assert any(s["key"] == "ketua" for s in r["roster"])
    assert len([m for st in r["roster"] for m in st["models"]]) >= 19
