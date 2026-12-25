"""JARVIS GC v4 versi Python (19 Okt 2026) — terjemahan setia dari Pine `Trading view asistant/tradingview-mcp/scripts/current.pine`.

Sinyal LONG (asli):  stochGC (Stoch %K memotong %D ke atas, keduanya < 20) ATAU maGC (MA9 memotong MA20 ke atas >= 0,15%, MA9 naik, sep <= 6%).
Grade: A+ (MA9>=MA20 dan konfirmasi >= 4/5), A (MA9>=MA20 dan >= 2/5), B (lainnya). Konfirmasi: MA9>=MA20, close>=EMA200, RVOL>=0,8, RSI 40-70, MACD hist>0.
EXIT LONG: SAR berbalik merah ATAU Stoch dead cross di atas 80.
Sinyal SHORT (CERMIN, tambahan bot — bukan bagian indikator asli): kebalikan tiap syarat (dead cross Stoch > 80 / MA death cross;
konfirmasi MA9<=MA20, close<=EMA200, RVOL>=0,8, RSI 30-60, MACD hist<0; EXIT: SAR berbalik hijau ATAU Stoch golden cross di bawah 20).
Semua dari candle yang sudah tutup (tidak repaint). Fungsi menerima DataFrame kolom open/high/low/close/volume.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

P = dict(ma_fast=9, ma_slow=20, ema_trend=200, stoch=14, smooth_k=3, smooth_d=3, oversold=20, coiled_zone=25, coiled_gap=5,
         min_sep=0.15, near_gap=1.5, rvol_len=20, min_rvol=0.8, sar_start=0.02, sar_inc=0.02, sar_max=0.2)


def _ema(x: pd.Series, n: int) -> pd.Series:
    """ta.ema: diawali SMA n, lalu alpha = 2/(n+1)."""
    a = 2.0 / (n + 1)
    v = x.to_numpy(float)
    out = np.full(len(v), np.nan)
    if len(v) >= n:
        out[n - 1] = np.nanmean(v[:n])
        for i in range(n, len(v)):
            out[i] = a * v[i] + (1 - a) * out[i - 1]
    return pd.Series(out, index=x.index)


def _rma(x: pd.Series, n: int) -> pd.Series:
    """ta.rma (Wilder): diawali SMA n, alpha = 1/n."""
    v = x.to_numpy(float)
    out = np.full(len(v), np.nan)
    st = np.argmax(~np.isnan(v))
    if len(v) - st >= n:
        out[st + n - 1] = np.mean(v[st:st + n])
        for i in range(st + n, len(v)):
            out[i] = (v[i] + (n - 1) * out[i - 1]) / n
    return pd.Series(out, index=x.index)


def _rsi(c: pd.Series, n: int = 14) -> pd.Series:
    d = c.diff()
    up, dn = _rma(d.clip(lower=0), n), _rma((-d).clip(lower=0), n)
    return 100 - 100 / (1 + up / dn)


def _sar(h: np.ndarray, l: np.ndarray, c: np.ndarray, start: float, inc: float, mx: float) -> np.ndarray:
    """ta.sar persis implementasi rujukan Pine."""
    n = len(c)
    out = np.full(n, np.nan)
    if n < 3:
        return out
    res = mm = acc = 0.0
    below = True
    for i in range(1, n):
        first = False
        if i == 1:
            if c[1] > c[0]:
                below, mm, res = True, h[1], l[0]
            else:
                below, mm, res = False, l[1], h[0]
            first, acc = True, start
        res = res + acc * (mm - res)
        if below:
            if res > l[i]:
                first, below, res, mm, acc = True, False, max(h[i], mm), l[i], start
        else:
            if res < h[i]:
                first, below, res, mm, acc = True, True, min(l[i], mm), h[i], start
        if not first:
            if below:
                if h[i] > mm:
                    mm, acc = h[i], min(acc + inc, mx)
            else:
                if l[i] < mm:
                    mm, acc = l[i], min(acc + inc, mx)
        if below:
            res = min(res, l[i - 1])
            if i > 1:
                res = min(res, l[i - 2])
        else:
            res = max(res, h[i - 1])
            if i > 1:
                res = max(res, h[i - 2])
        out[i] = res
    return out


def hitung(df: pd.DataFrame, p: dict | None = None) -> pd.DataFrame:
    """Tambahkan kolom indikator & sinyal GC4 (long asli + short cermin)."""
    p = {**P, **(p or {})}
    o = df.copy()
    c, h, l, v = o["close"], o["high"], o["low"], o["volume"]
    ma9, ma20 = c.rolling(p["ma_fast"]).mean(), c.rolling(p["ma_slow"]).mean()
    sep = (ma9 - ma20) / ma20 * 100
    sep1 = sep.shift(1)
    lo, hi = l.rolling(p["stoch"]).min(), h.rolling(p["stoch"]).max()
    raw = 100 * (c - lo) / (hi - lo)
    k = raw.rolling(p["smooth_k"]).mean()
    d = k.rolling(p["smooth_d"]).mean()
    k1, d1 = k.shift(1), d.shift(1)
    rvol = v / v.rolling(p["rvol_len"]).mean()
    ema200 = _ema(c, p["ema_trend"])
    psar = pd.Series(_sar(h.to_numpy(float), l.to_numpy(float), c.to_numpy(float), p["sar_start"], p["sar_inc"], p["sar_max"]), index=o.index)
    rsi = _rsi(c, 14)
    macd = _ema(c, 12) - _ema(c, 26)
    hist = macd - _ema(macd.dropna(), 9).reindex(o.index)
    ma_naik, ma_turun = ma9 > ma9.shift(1), ma9 < ma9.shift(1)

    stoch_gc = (k1 <= d1) & (k > d) & (k < p["oversold"]) & (d < p["oversold"])
    ma_gc = (sep >= p["min_sep"]) & (sep1 < p["min_sep"]) & ma_naik & (sep <= 6)
    o["long_sinyal"] = stoch_gc | ma_gc
    o["long_jenis"] = np.where(ma_gc, "MA_GC", np.where(stoch_gc, "STOCH_GC", ""))
    cl = (ma9 >= ma20).astype(int) + (c >= ema200).astype(int) + (rvol >= p["min_rvol"]).astype(int) + ((rsi >= 40) & (rsi <= 70)).astype(int) + (hist > 0).astype(int)
    o["long_konfirmasi"] = cl
    o["long_grade"] = np.where(~o["long_sinyal"], "", np.where((ma9 >= ma20) & (cl >= 4), "A+", np.where((ma9 >= ma20) & (cl >= 2), "A", "B")))
    o["long_exit"] = ((psar > c) & (psar.shift(1) <= c.shift(1))) | ((k1 >= d1) & (k < d) & (k1 > 80) & (d1 > 80))

    ob = 100 - p["oversold"]
    stoch_dc = (k1 >= d1) & (k < d) & (k > ob) & (d > ob)
    ma_dc = (sep <= -p["min_sep"]) & (sep1 > -p["min_sep"]) & ma_turun & (sep >= -6)
    o["short_sinyal"] = stoch_dc | ma_dc
    o["short_jenis"] = np.where(ma_dc, "MA_DC", np.where(stoch_dc, "STOCH_DC", ""))
    cs = (ma9 <= ma20).astype(int) + (c <= ema200).astype(int) + (rvol >= p["min_rvol"]).astype(int) + ((rsi >= 30) & (rsi <= 60)).astype(int) + (hist < 0).astype(int)
    o["short_konfirmasi"] = cs
    o["short_grade"] = np.where(~o["short_sinyal"], "", np.where((ma9 <= ma20) & (cs >= 4), "A+", np.where((ma9 <= ma20) & (cs >= 2), "A", "B")))
    o["short_exit"] = ((psar < c) & (psar.shift(1) >= c.shift(1))) | ((k1 <= d1) & (k > d) & (k1 < p["oversold"]) & (d1 < p["oversold"]))

    o["k"], o["d"], o["sep"], o["rvol"], o["rsi"], o["hist"], o["psar"], o["ema200"] = k, d, sep, rvol, rsi, hist, psar, ema200
    o["atr_pct"] = (pd.concat([h - l, (h - c.shift(1)).abs(), (l - c.shift(1)).abs()], axis=1).max(axis=1)).pipe(lambda tr: _rma(tr, 14)) / c * 100
    return o


def dari_klines(rows: list[tuple]) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])
    df.index = pd.to_datetime(df["ts"], unit="s", utc=True)
    return df
