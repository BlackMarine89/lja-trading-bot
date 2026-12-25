import json

import numpy as np
import pandas as pd

from core.brain import bukti_historis as bh
from core.historis import gc4, uji_balik as ub


def _df(close):
    c = np.array(close, float)
    return pd.DataFrame({"open": c, "high": c * 1.01, "low": c * 0.99, "close": c, "volume": np.ones(len(c)) * 100})


def test_gc4_tren_naik_lalu_turun():
    naik = list(np.linspace(100, 160, 260))
    turun = list(np.linspace(160, 120, 60))
    d = gc4.hitung(_df(naik + turun))
    assert d["psar"].iloc[250] < d["close"].iloc[250]           # tren naik: SAR di bawah harga
    assert d["psar"].iloc[-1] > d["close"].iloc[-1]             # tren turun: SAR di atas harga
    assert d["long_exit"].iloc[255:].any()                       # SAR berbalik merah -> EXIT long
    assert d["short_sinyal"].iloc[260:].any()                    # MA death cross -> sinyal short (cermin)
    assert set(d["long_grade"].unique()) <= {"", "A+", "A", "B"}


def test_simulasi_bot_sl_dan_tp():
    n = 30
    o = np.full(n, 100.0); h = o.copy(); l = o.copy(); c = o.copy()
    l[3] = 95.0                                                  # turun 5% -> kena SL 4%
    g, how, _ = ub.simulasi_bot(o, h, l, c, 1, 1, 0.04, "4h")
    assert how == "SL" and abs(g + 4.0) < 1e-9
    h2 = o.copy(); h2[2] = 109.0                                 # naik 9% -> tangga + TP 8%
    g2, how2, _ = ub.simulasi_bot(o, h2, o.copy(), o.copy(), 1, 1, 0.04, "4h")
    assert how2 == "TP" and g2 > 4.0


def test_teks_kandidat_dan_blok(tmp_path, monkeypatch):
    monkeypatch.setenv("HISTORIS_MODE", "on")
    b, st = tmp_path / "b.json", tmp_path / "s.json"
    b.write_text(json.dumps({"n_pair": 3, "biaya_pct": 0.21, "rentang": {"mulai": 1.76e9, "akhir": 1.79e9},
                             "exit_bot": {"4h|long|A+": {"n": 200, "menang": 0.6, "rata": 0.4, "median": 0.1, "pf": 1.2},
                                          "4h|long|semua": {"n": 900, "menang": 0.55, "rata": 0.1, "median": 0.1, "pf": 1.05}},
                             "dasar_acak": {"4h|long": {"n": 5000, "menang": 0.5, "rata": -0.3, "median": 0, "pf": 0.8}},
                             "exit_gc4": {"4h|long|semua": {"n": 900, "menang": 0.5, "rata": 0.3, "median": 0, "pf": 1.1}}, "per_pair": {}}))
    st.write_text(json.dumps({"pair": {"SOL/USDT": {"4h|long": {"grade": "A+", "jenis": "MA_GC", "konfirmasi": 4, "candle_lalu": 1}, "4h|sar": "hijau"}}}))
    monkeypatch.setattr(bh, "BERKAS", b); monkeypatch.setattr(bh, "STATUS", st)
    monkeypatch.setattr(bh, "_CACHE", {"t": 0.0, "d": None, "st_t": 0.0, "st": None})
    t = bh.teks_kandidat({"pair": "SOL/USDT"})
    assert "GC4 4h A+ long" in t and "masuk acak -0.30%" in t
    assert bh.teks_kandidat({"pair": "SOL/USDT", "arah": "short"}) == "HISTORIS: GC4 4h: sinyal LONG baru muncul (arah LAWAN) | SAR 4h hijau (melawan arah)"
    assert "BUKTI HISTORIS" in bh.blok_ketua()


def test_skenario_historis_di_teks(tmp_path, monkeypatch):
    monkeypatch.setenv("HISTORIS_MODE", "on")
    b, st = tmp_path / "b.json", tmp_path / "s.json"
    R = lambda r: {"n": 1000, "menang": 0.5, "rata": r, "median": 0, "pf": 1.0}
    b.write_text(json.dumps({"exit_bot": {"4h|long|semua": R(0.1)}, "dasar_acak": {}, "exit_gc4": {},
                             "skenario": {"hasil": {"intraday|SHORT_LANJUT": R(-0.13), "swing|SHORT_LANJUT": R(-0.04),
                                                    "intraday|acak|short": R(-0.18), "swing|acak|short": R(-0.12),
                                                    "intraday|acak|long": R(-0.25), "swing|acak|long": R(-0.31)}}}))
    st.write_text(json.dumps({"pair": {}}))
    monkeypatch.setattr(bh, "BERKAS", b); monkeypatch.setattr(bh, "STATUS", st)
    monkeypatch.setattr(bh, "_CACHE", {"t": 0.0, "d": None, "st_t": 0.0, "st": None})
    t = bh.teks_kandidat({"pair": "X/USDT", "arah": "short", "skenario": "SHORT_LANJUT"})
    assert "skenario SHORT_LANJUT historis 5 th: intraday -0.13% / swing -0.04%" in t and "vs acak -0.18% / -0.12%" in t
    assert "skenario bot (5 th" in bh.blok_ketua()
