import json, time
import pytest
from core.brain import v2_rekan as rk


def _t(pair, pnl, pct, ago_h=1, reason="HERMES_EXIT"):
    return {"pair": pair, "pnl_quote": pnl, "pnl_pct": pct, "exit_reason": reason, "hold_minutes": 60, "closed_at": time.time() - ago_h * 3600}


@pytest.fixture(autouse=True)
def _tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(rk, "DIR", tmp_path)
    monkeypatch.setenv("REKAN_MODE", "on")


def _simpan(trades):
    r = rk.ringkasan(trades); r["ts_tarik"] = time.time()
    (rk.DIR / "rekan_ringkasan.json").write_text(json.dumps(r))


def test_ringkasan_fakta_dan_jendela_hari():
    r = rk.ringkasan([_t("A/USDT", -10, -2), _t("A/USDT", 5, 1), _t("A/USDT", 4, 1, ago_h=24 * 30)])
    assert r["global"]["n"] == 2 and r["pair"]["A/USDT"]["n"] == 2 and r["pair"]["A/USDT"]["wr"] == 0.5


def test_blok_hanya_bila_bukti_cukup_dan_aturan_prioritas():
    _simpan([_t("A/USDT", -10, -2)] * 3 + [_t("B/USDT", 5, 1)])
    b = rk.blok_prompt(["A/USDT", "B/USDT", "C/USDT"])
    assert "A/USDT" in b and "B/USDT" not in b and "C/USDT" not in b            # B hanya 1 trade -> tidak dimuat
    assert "diutamakan" in b and "BERBEDA" in b
    assert rk.blok_prompt(["B/USDT", "C/USDT"]) == ""


def test_mati_data_basi_dan_tanpa_data_kosong(monkeypatch):
    assert rk.blok_prompt(["A/USDT"]) == ""                                      # belum ada berkas
    _simpan([_t("A/USDT", -1, -1)] * 4)
    monkeypatch.setenv("REKAN_MODE", "off")
    assert rk.blok_prompt(["A/USDT"]) == ""
    monkeypatch.setenv("REKAN_MODE", "on")
    assert rk.blok_prompt(["A/USDT"], sekarang=time.time() + 7 * 3600) == ""     # > 6 jam = basi


def test_sinkron_tanpa_jaringan_tidak_melempar(monkeypatch):
    monkeypatch.setattr(rk, "_scp", lambda a, timeout=30.0: False)
    monkeypatch.setattr(rk, "TRADES_SENDIRI", rk.DIR / "x.jsonl")
    assert rk.sinkron()["tarik"] is False
