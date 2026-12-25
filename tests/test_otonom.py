"""Otonomi penuh v3.2: dewan memutus usulan, bukti counterfactual, batas langkah/laju, rollback KPI, saklar beku."""
import json
import os
import time

import pytest

from core.brain import v2_office as of
from core.brain import v2_otonom as ot


@pytest.fixture(autouse=True)
def _tmp(tmp_path, monkeypatch):
    from core.brain import v2_memory as vm
    monkeypatch.setattr(vm, "DB_PATH", str(tmp_path / "m.db"))
    monkeypatch.setattr(of, "OVERRIDE_PATH", str(tmp_path / "ov.json"))
    monkeypatch.setattr(of, "SCHED_PATH", str(tmp_path / "sch.json"))
    for n, f in (("BUKU", "buku.jsonl"), ("STATE", "st.json"), ("BEKU", "beku"), ("TRADES", "trades.jsonl"), ("GATE_LOG", "gl.jsonl")):
        monkeypatch.setattr(ot, n, tmp_path / f)
    monkeypatch.setattr(ot, "_notif", lambda t: None)
    monkeypatch.setenv("OTONOM_MODE", "on")
    ambil = {v["src"][1]: os.environ.get(v["src"][1]) for v in of.PARAM.values() if v["src"][0] == "env"}
    for k in ambil:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("COST_MIN_NET_RR", "2.0")
    of._siap.clear()
    yield
    for k, v in ambil.items():
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


def _usul(param, baru, lama=None):
    lama = of.nilai_sekarang(param) if lama is None else lama
    of._w("INSERT INTO usulan(rapat_id,ts,param,nilai_lama,nilai_baru,judul,alasan,risiko,status) VALUES(?,?,?,?,?,?,?,?,?)",
          (1, time.time(), param, lama, baru, "t", "a", "r", "menunggu"))
    return of._q("SELECT id FROM usulan ORDER BY id DESC LIMIT 1", one=True)["id"]


def test_lantai_keselamatan_tidak_ada_di_param():
    for k in PARAM_TERLARANG:
        assert k not in of.PARAM
    assert "cost_sl_max" in of.PARAM and of.PARAM["cost_sl_max"]["max"] <= 10.0


PARAM_TERLARANG = ("max_open_positions", "stop_loss_pct", "daily_drawdown", "trading_mode", "risk_per_trade", "api_key", "cost_sl_reject")


def test_langkah_dibatasi_20_persen_dan_diterapkan_dewan():
    uid = _usul("tier_entry_min_skor", 80.0, 65.0)
    assert ot.putuskan_menunggu() == [uid]
    of.proses_keputusan_usulan()
    assert float(os.environ["TIER_ENTRY_MIN_SKOR"]) == pytest.approx(78.0)       # 65 + 20%
    st = ot._state()["pantau"][str(uid)]
    assert st["status"] == "amati" and st["lama"] == 65.0


def test_laju_satu_perubahan_per_hari():
    a = _usul("tier_entry_min_skor", 70.0, 65.0)
    b = _usul("tier_sehat_dsl_min", 3.5, 3.0)
    assert ot.putuskan_menunggu() == [a]
    assert of._q("SELECT status FROM usulan WHERE id=?", (b,), one=True)["status"] == "menunggu"
    assert ot.putuskan_menunggu(time.time() + 86400 + 5) == [b]


def test_net_rr_ditolak_tanpa_sampel_cukup():
    uid = _usul("cost_min_net_rr", 1.6, 2.0)
    assert ot.putuskan_menunggu() == []
    assert of._q("SELECT status FROM usulan WHERE id=?", (uid,), one=True)["status"] == "ditolak"


def test_bukti_net_rr_counterfactual():
    t = time.time()
    gl = [{"pair": f"P{i}/USDT", "net_rr": 1.8, "lolos": False, "ts": t - i * 4000} for i in range(30)]
    lb_baik = {f"{g['ts']:.0f}|{g['pair']}": {"f24": 6.0 + (i % 3)} for i, g in enumerate(gl)}
    lb_buruk = {k: {"f24": -3.0} for k in lb_baik}
    assert ot.bukti_net_rr(1.75, 2.0, gl, lb_baik)["ok"] is True
    assert ot.bukti_net_rr(1.75, 2.0, gl, lb_buruk)["ok"] is False
    assert ot.bukti_net_rr(2.5, 2.0, gl, lb_baik)["ok"] is False                 # kenaikan tanpa bukti


def _tulis_trades(path, rows):
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")


def test_rollback_otomatis_saat_kpi_memburuk_dan_param_dibekukan(tmp_path):
    now = time.time()
    uid = _usul("tier_entry_min_skor", 70.0, 65.0)
    _tulis_trades(ot.TRADES, [{"closed_at": now - 3600 * 10, "pnl_quote": 2.0} for _ in range(6)])
    ot.putuskan_menunggu(now)
    of.proses_keputusan_usulan()
    ts_t = of._q("SELECT ts_terap FROM usulan WHERE id=?", (uid,), one=True)["ts_terap"]
    _tulis_trades(ot.TRADES, [{"closed_at": ts_t + 60 * (i + 1), "pnl_quote": -3.0} for i in range(6)])
    assert ot.pantau(ts_t + 7200) == [(uid, "rollback")]
    of.proses_keputusan_usulan()
    assert float(os.environ["TIER_ENTRY_MIN_SKOR"]) == pytest.approx(65.0)
    assert ot._state()["beku_param"]["tier_entry_min_skor"] > now
    uid2 = _usul("tier_entry_min_skor", 70.0, 65.0)
    ot.putuskan_menunggu(now + 2 * 86400)
    assert of._q("SELECT status FROM usulan WHERE id=?", (uid2,), one=True)["status"] == "ditolak"


def test_lulus_bila_kpi_tidak_memburuk():
    now = time.time()
    uid = _usul("tier_entry_min_skor", 70.0, 65.0)
    ot.putuskan_menunggu(now)
    of.proses_keputusan_usulan()
    ts_t = of._q("SELECT ts_terap FROM usulan WHERE id=?", (uid,), one=True)["ts_terap"]
    _tulis_trades(ot.TRADES, [{"closed_at": ts_t + 60 * (i + 1), "pnl_quote": 1.0 if i % 2 else -0.5} for i in range(9)])
    assert ot.pantau(ts_t + 49 * 3600) == [(uid, "lulus")]


def test_beku_dan_kembalikan_semua():
    uid = _usul("tier_entry_min_skor", 70.0, 65.0)
    ot.putuskan_menunggu()
    of.proses_keputusan_usulan()
    assert ot.kembalikan_semua() == 1
    of.proses_keputusan_usulan()
    assert float(os.environ["TIER_ENTRY_MIN_SKOR"]) == pytest.approx(65.0)
    assert not ot.aktif() and ot.tick() == []                                      # beku -> tidak memutus apa pun
    ot.lepas_beku()
    assert ot.aktif()


def test_param_modul_tak_tersedia_ditolak():
    assert of.tersedia("gate_rsi_max") in (True, False)
    if not of.tersedia("gate_rsi_max"):
        assert of._validasi_usulan({"param": "gate_rsi_max", "nilai": 75}) is None


def test_bayangan_simulasi_dan_bukti_dua_arah():
    from core.brain import v2_bayangan as vb
    ts = 1_000_000.0
    def c(i, o, h, l, cl): return [int((ts + i * 900) * 1000), o, h, l, cl, 1]
    # TP tersentuh dulu
    assert vb.simulasi([c(0, 100, 100, 100, 100), c(1, 100, 103, 99, 102)], ts, 4, 2)["exit"] == "tp"
    # SL dan TP satu candle -> SL (konservatif)
    assert vb.simulasi([c(0, 100, 100, 100, 100), c(1, 100, 105, 90, 100)], ts, 4, 2)["exit"] == "sl"
    # belum selesai (tidak ada SL/TP dan belum 24 jam) -> None
    assert vb.simulasi([c(0, 100, 100, 100, 100), c(1, 100, 101, 99.5, 100)], ts, 4, 5) is None
    D_bagus = [{"net_rr": 1.7, "net": 2.0 + (i % 3)} for i in range(30)]
    D_buruk = [{"net_rr": 2.1, "net": -2.0 - (i % 3)} for i in range(30)]
    assert ot.bukti_net_rr(1.5, 2.0, [], {}, D_bagus)["ok"] is True                  # turunkan: pita 1.5-2 untung
    assert ot.bukti_net_rr(1.5, 2.0, [], {}, [{"net_rr": 1.7, "net": -2.0}] * 30)["ok"] is False
    assert ot.bukti_net_rr(2.25, 2.0, [], {}, D_buruk)["ok"] is True                  # naikkan: pita 2-2.25 rugi
    assert ot.bukti_net_rr(2.25, 2.0, [], {}, D_bagus)["ok"] is False
