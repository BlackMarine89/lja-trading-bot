import pandas as pd

from core.brain import skenario as sk


def _df(closes, vols=None, wick=0.0):
    n = len(closes)
    o = [closes[0]] + closes[:-1]
    h = [max(a, b) * (1 + 0.003 + wick) for a, b in zip(o, closes)]
    l = [min(a, b) * (1 - 0.003) for a, b in zip(o, closes)]
    return pd.DataFrame({"open": o, "high": h, "low": l, "close": closes, "volume": vols or [100.0] * n})


def test_tren_naik_bersih_rsi_tinggi_tetap_long_lanjut():
    c = [100 * (1.006 ** i) for i in range(80)]
    v = [100.0] * 76 + [180.0] * 4
    r = sk.nilai(sk.fitur(_df(c, v)))
    assert r["skenario"] == "LONG_LANJUT" and r["arah"] == "long"


def test_tren_turun_bersih_rsi_rendah_tetap_short_lanjut():
    c = [100 * (0.994 ** i) for i in range(80)]
    r = sk.nilai(sk.fitur(_df(c, [100.0] * 76 + [160.0] * 4)))
    assert r["skenario"] == "SHORT_LANJUT" and r["arah"] == "short"


def test_data_kurang_atau_campur_tidak_dipaksa():
    assert sk.nilai(None)["skenario"] == "TIDAK_ADA_DATA"
    c = [100 + (i % 4) * 0.2 for i in range(80)]
    assert sk.nilai(sk.fitur(_df(c)))["skenario"] == "TIDAK_JELAS"


def test_puncak_dengan_divergensi_dan_sumbu_atas_mengarah_short_balik():
    f = {"rsi": 78, "rsi_slope": -6, "adx": 24, "adx_slope": -3, "pdi": 25, "mdi": 15, "ema_align": 1, "jarak_ema20_atr": 3.4, "vol": 0.6, "vol3": 0.8,
         "wick_atas": 0.6, "wick_bawah": 0.05, "div_bear": True, "div_bull": False, "hl": True, "lh": True, "hh": False, "ll": False, "atr_pct": 2}
    assert sk.nilai(f)["skenario"] == "SHORT_BALIK"


def test_dasar_kapitulasi_dengan_sumbu_bawah_mengarah_long_pantul():
    f = {"rsi": 22, "rsi_slope": 6, "adx": 28, "adx_slope": -2, "pdi": 12, "mdi": 28, "ema_align": -1, "jarak_ema20_atr": -3.6, "vol": 3.0, "vol3": 1.5,
         "wick_atas": 0.05, "wick_bawah": 0.6, "div_bear": False, "div_bull": True, "hl": True, "lh": False, "hh": False, "ll": False, "atr_pct": 3}
    assert sk.nilai(f)["skenario"] == "LONG_PANTUL"


def test_rsi_rendah_tanpa_bukti_pantul_tidak_jadi_long():
    f = {"rsi": 20, "rsi_slope": -2, "adx": 35, "adx_slope": 3, "pdi": 8, "mdi": 32, "ema_align": -1, "jarak_ema20_atr": -1.5, "vol": 1.2, "vol3": 1.1,
         "wick_atas": 0.2, "wick_bawah": 0.1, "div_bear": False, "div_bull": False, "hl": False, "lh": True, "hh": False, "ll": True, "atr_pct": 3}
    r = sk.nilai(f)
    assert r["skenario"] == "SHORT_LANJUT"


def test_pantul_dan_balik_butuh_syarat_dasar_rsi():
    f = {"rsi": 76, "rsi_slope": 4, "adx": 30, "adx_slope": 1, "pdi": 30, "mdi": 10, "ema_align": 1, "jarak_ema20_atr": -3.2, "vol": 2.5, "vol3": 1.5,
         "wick_atas": 0.0, "wick_bawah": 0.6, "div_bear": False, "div_bull": True, "hl": True, "lh": False, "hh": True, "ll": False, "atr_pct": 3}
    assert sk.nilai(f)["semua"]["LONG_PANTUL"] < 0
    g = dict(f, rsi=30)
    assert sk.nilai(g)["semua"]["SHORT_BALIK"] < 0


def test_kecenderungan_pasar_jadi_satu_bukti():
    f = {"rsi": 30, "rsi_slope": -1, "adx": 30, "adx_slope": 1, "pdi": 10, "mdi": 30, "ema_align": -1, "jarak_ema20_atr": -2.0, "vol": 1.1, "vol3": 1.0,
         "wick_atas": 0.1, "wick_bawah": 0.55, "div_bear": False, "div_bull": False, "hl": False, "lh": True, "hh": False, "ll": True, "atr_pct": 3, "mom5": -3}
    netral, short = sk.nilai(f), sk.nilai(f, "SHORT")
    assert short["semua"]["SHORT_LANJUT"] == netral["semua"]["SHORT_LANJUT"] + 1
    assert short["semua"]["LONG_PANTUL"] < netral["semua"]["LONG_PANTUL"]
