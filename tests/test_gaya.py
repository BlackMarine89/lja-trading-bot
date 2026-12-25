"""Gaya trading adaptif per pair/arah: pemilihan dari fitur 4H, efek ke gerbang biaya, hold, tier, bayangan, umpan balik."""
import random
import time

import pandas as pd
import pytest

from core.brain import gaya_adaptif as ga


def _df(tren=0.6, noise=0.3, n=80, rng=0.5):
    random.seed(3)
    c = [100 + i * tren + random.uniform(-noise, noise) for i in range(n)]
    return pd.DataFrame({"high": [x + rng for x in c], "low": [x - rng for x in c], "close": c})


def test_tren_naik_bersih_long_swing_panjang_short_intraday():
    f = ga.fitur_4h(_df())
    assert f["align"] == 1 and f["adx"] >= 25 and f["efisiensi"] > 0.6
    assert ga.pilih_gaya(f, "long")[0] == "SWING_PANJANG"
    g, why = ga.pilih_gaya(f, "short")
    assert g == "INTRADAY" and "melawan" in why                        # short melawan tren naik: hold singkat


def test_sideways_dan_volatil_intraday_dan_tanpa_data_bawaan():
    side = ga.fitur_4h(_df(tren=0.0, noise=1.0, rng=0.6))
    assert ga.pilih_gaya(side, "long")[0] == "INTRADAY"
    volatil = dict(ga.fitur_4h(_df()), atr_pct=9.0)
    assert ga.pilih_gaya(volatil, "long")[0] == "INTRADAY"
    assert ga.pilih_gaya(None, "long")[0] == ga.BAWAAN and ga.fitur_4h(_df(n=20)) is None


def test_tren_sedang_swing_pendek(monkeypatch):
    f = {"adx": 21.0, "align": 1, "efisiensi": 0.3, "atr_pct": 2.5, "slope_pct": 0.5}
    assert ga.pilih_gaya(f, "long")[0] == "SWING_PENDEK"
    monkeypatch.setenv("GAYA_ADX_RANGE", "23")                         # ambang bisa disetel dewan
    assert ga.pilih_gaya(f, "long")[0] == "INTRADAY"


def test_penalti_menurunkan_gaya_yang_terbukti_rugi(monkeypatch, tmp_path):
    monkeypatch.setattr(ga, "_penalti", lambda: {"SWING_PANJANG": 0.9})
    assert ga.pilih_gaya(ga.fitur_4h(_df()), "long")[0] == "SWING_PENDEK"


def test_gerbang_biaya_membawa_gaya_dan_target_mengikuti_gaya(monkeypatch):
    from core.risk import cost_gate as cg
    df = _df(tren=0.0, noise=1.0, rng=2.0)
    for k, v in {"COST_MIN_NET_RR": "1.0", "COST_HARD_SL_MIN_PCT": "4.0", "COST_HARD_SL_MAX_PCT": "8.0"}.items():
        monkeypatch.setenv(k, v)
    r = cg.hitung("X/USDT", 100.0, 4.0, df, None, "long")
    assert r["gaya"] == "INTRADAY" and "GAYA=INTRADAY" in cg.baris_llm(dict(r, net_rr=1.0, target_pct=r["target_pct"] or 1, target_source="atr", cost_R=0.3, gross_R=1.0, breakeven_move_pct=1.3))
    rt = cg.hitung("X/USDT", 100.0, 4.0, _df(), None, "long")
    assert rt["gaya"] == "SWING_PANJANG"
    # pengali ATR lebih besar untuk swing panjang (2,5 intraday < 4,0 swing panjang) pada ATR yang sama
    assert ga.PROFIL["INTRADAY"]["mult_atr"] < ga.PROFIL["SWING_PANJANG"]["mult_atr"]


def test_hold_dan_tier_mengikuti_gaya_pair(monkeypatch, tmp_path):
    monkeypatch.setattr(ga, "REGISTRI", tmp_path / "g.json")
    ga._cache.update(t=0.0, d={})
    ga.catat_gaya("A/USDT", "SWING_PANJANG", "long", "uji")
    from core.brain import hold_duration as hd
    assert hd.get_style_for_pair("A/USDT") == "SWING_PANJANG"
    assert hd.should_allow_exit("A/USDT", 100, 1.0)["allow_exit"] is False          # min hold swing panjang 240 mnt
    assert hd.should_allow_exit("B/USDT", 100, 1.0)["allow_exit"] is True           # pair tanpa gaya: bawaan (min 30 mnt)
    from core.brain import v2_tier as vt
    now = time.time()
    vt._TINJAU["A/USDT"] = {"ts": now - 200 * 60, "pnl": 1.0, "pqs": -1.0}
    base = {"pair": "A/USDT", "pnl_pct": 1.0, "retrace_from_peak": 0, "current_price": 100, "stop_loss": 92, "pqs": -1.0}
    assert vt.python_sehat(dict(base), now)[0] is False                              # tanpa gaya: >90 mnt = tinjauan berkala
    assert vt.python_sehat(dict(base, gaya="SWING_PANJANG"), now)[0] is True         # swing panjang: umur tinjauan 720 mnt


def test_bayangan_horizon_dan_statistik_per_gaya(monkeypatch, tmp_path):
    from core.brain import v2_bayangan as vb
    monkeypatch.setattr(vb, "OUT", tmp_path / "o.jsonl")
    monkeypatch.setattr(vb, "RINGKAS", tmp_path / "r.json")
    assert vb._hz({"gaya": "SWING_PANJANG"}) == 96 * 3600 and vb._hz({}) == vb.HORIZON_S
    ts = 1_000_000.0
    c = lambda i, o, h, l, cl: [int((ts + i * 900) * 1000), o, h, l, cl, 1]
    # harga mendatar 20 jam: horizon 12 j (intraday) selesai, horizon 96 j (swing panjang) belum
    candles = [c(i, 100, 100.2, 99.8, 100) for i in range(0, 90)]
    assert vb.simulasi(candles, ts, 4, 6, horizon_s=12 * 3600)["exit"] == "waktu"
    assert vb.simulasi(candles, ts, 4, 6, horizon_s=96 * 3600) is None
    (tmp_path / "o.jsonl").write_text('{"pair":"A","ts":%f,"net":2.0,"gaya":"INTRADAY","arah":"long","net_rr":2.0}\n{"pair":"B","ts":%f,"net":-3.0,"gaya":"SWING_PENDEK","arah":"long","net_rr":2.0}\n' % (time.time(), time.time()))
    r = vb.ringkas_tulis()
    assert r["per_gaya"]["INTRADAY"]["rata_net"] == 2.0 and r["per_gaya"]["SWING_PENDEK"]["n"] == 1


def test_laporan_dan_penalti_dari_hasil(monkeypatch, tmp_path):
    monkeypatch.setattr(ga, "HASIL", tmp_path / "h.jsonl")
    monkeypatch.setattr(ga, "_REPO", tmp_path)
    (tmp_path / "data/brain").mkdir(parents=True)
    class P:  # posisi minimal
        pair = "A/USDT"; gaya = "SWING_PANJANG"; direction = "long"; hold_minutes = 100; exit_reason = "X"; id = "1"; pnl = -20.0; pnl_pct = -4.0
    for _ in range(8):
        ga.catat_hasil_trade(P(), pnl_quote=-20.0)
    d = ga.perbarui_bukti()
    assert d["laporan"]["SWING_PANJANG"]["nyata"]["n"] == 8 and "SWING_PANJANG" in d["penalti"]
    assert "Swing panjang" in ga.blok_prompt()


def test_param_gaya_boleh_disetel_dewan():
    from core.brain import v2_office as of
    assert "gaya_adx_trend" in of.PARAM and of.PARAM["gaya_adx_range"]["min"] < of.PARAM["gaya_adx_range"]["max"]


def test_hold_minimum_tidak_menahan_exit_posisi_rugi(monkeypatch):
    from core.brain import hold_duration as hd
    monkeypatch.setenv("HOLD_MIN_RUGI_EXIT_PCT", "1.0")
    monkeypatch.setattr(hd, "get_hold_limits", lambda p: {"style": "SWING_PANJANG", "min_hold_min": 240, "max_hold_min": 10080, "exit_review_after_min": 720})
    assert hd.should_allow_exit("X/USDT", 100, -1.1)["allow_exit"] is True          # tesis batal & rugi melewati derau: boleh keluar
    assert hd.should_allow_exit("X/USDT", 100, -0.4)["allow_exit"] is False         # derau kecil: tetap ditahan
    assert hd.should_allow_exit("X/USDT", 100, 2.0)["allow_exit"] is False          # untung tipis: jangan ambil terlalu dini


def test_penalti_gaya_turun_bertingkat_ke_intraday(monkeypatch):
    from core.brain import gaya_adaptif as ga
    monkeypatch.setattr(ga, "_penalti", lambda: {"SWING_PANJANG": 0.65, "SWING_PENDEK": 0.65})
    f = {"adx": 45, "align": 1, "efisiensi": 0.8, "atr_pct": 2.0}
    assert ga.pilih_gaya(f, "long")[0] == "INTRADAY"
    monkeypatch.setattr(ga, "_penalti", lambda: {"SWING_PANJANG": 0.65})
    assert ga.pilih_gaya(f, "long")[0] == "SWING_PENDEK"
