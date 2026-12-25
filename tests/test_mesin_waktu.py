"""Mesin waktu: simulasi SL/target dari momen historis mirip (data sintetis)."""
import numpy as np

from core.historis import mesin_waktu as mw


def _indeks_sintetis(monkeypatch, langkah):
    n = 400
    c = 100 * np.cumprod(np.full(n, 1 + langkah))
    d = {"ts": np.arange(n, dtype=float) * 3600, "hi": c * 1.001, "lo": c * 0.999, "cl": c,
         "sel": np.full(n, mw.sel(0.0, 50.0, 0.8), dtype=np.int16), "valid": np.r_[np.zeros(24, bool), np.ones(n - 24 - mw.JAM - 1, bool), np.zeros(mw.JAM + 1, bool)],
         "pair": np.zeros(n, dtype=np.int16), "nama": np.array(["XUSDT"])}
    urut = np.argsort(d["sel"], kind="stable")
    d["urut"] = urut[d["valid"][urut]]
    d["awal"] = np.searchsorted(d["sel"][d["urut"]], np.arange(253))
    monkeypatch.setattr(mw, "indeks", lambda: d)


def test_harga_naik_long_target_dulu_short_sl_dulu(monkeypatch):
    _indeks_sintetis(monkeypatch, 0.004)                                   # naik 0,4%/jam
    sebelum = 400 * 3600 + mw.JEDA_AMAN + mw.JAM * 3600
    rl = mw.simulasi("long", 4.0, 8.0, 0.0, 50.0, 0.8, sebelum=sebelum)
    rs = mw.simulasi("short", 4.0, 8.0, 0.0, 50.0, 0.8, sebelum=sebelum)
    assert rl["p_tp"] == 1.0 and rl["harapan"] == 8.0
    assert rs["p_sl"] == 1.0 and rs["harapan"] == -4.0


def test_tanpa_melihat_masa_depan(monkeypatch):
    _indeks_sintetis(monkeypatch, 0.004)
    assert mw.simulasi("long", 4.0, 8.0, 0.0, 50.0, 0.8, sebelum=10 * 3600) is None   # semua momen sesudah batas aman -> tidak dipakai
