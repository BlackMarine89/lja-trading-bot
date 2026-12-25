"""Mesin Waktu (21 Okt 2026, Pemilik: pelajari "Time Machine" — simulasikan jalannya trade SEBELUM entry).

Untuk satu kandidat (pair, arah, SL%, target%, waktu), cari momen historis yang KONDISINYA MIRIP di 67 pair x 5 tahun candle 1 jam
(SSD pusat data): gerak 24 jam, RSI 14, volatilitas ATR 14 (%). Di tiap momen itu, simulasikan entry dengan arah, SL, dan target yang sama
selama MESIN_WAKTU_JAM (72) jam: siapa yang tersentuh lebih dulu (SL dihitung lebih dulu bila sama candle = konservatif).
Hasil: peluang target dulu, peluang SL dulu, perkiraan hasil kotor rata-rata (%), jumlah momen.

Tanpa melihat masa depan: hanya momen yang selesai >= 30 hari SEBELUM waktu kandidat. Indeks dibangun sekali (cache .npz di SSD, ~1 menit),
lalu tiap simulasi < 10 ms. Tidak melempar: data/indeks tidak ada -> None.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

import numpy as np

log = logging.getLogger("mesin_waktu")
_KUNCI = threading.Lock()
_IDX: dict = {}
JAM = int(os.environ.get("MESIN_WAKTU_JAM", "72") or 72)
JEDA_AMAN = 30 * 86400
B_GERAK = np.array([-8.0, -4.5, -2.0, -0.5, 0.5, 2.0, 4.5, 8.0])          # 9 kelompok
B_RSI = np.array([25.0, 35.0, 45.0, 55.0, 65.0, 75.0])                      # 7 kelompok
B_ATR = np.array([0.6, 1.0, 1.6])                                            # 4 kelompok (ATR 1 jam, % harga)


def _rsi(c: np.ndarray, n: int = 14) -> np.ndarray:
    d = np.diff(c, prepend=c[0])
    up, dn = np.clip(d, 0, None), np.clip(-d, 0, None)
    au, ad = np.zeros_like(c), np.zeros_like(c)
    au[n], ad[n] = up[1:n + 1].mean(), dn[1:n + 1].mean()
    for i in range(n + 1, len(c)):                                          # Wilder
        au[i] = (au[i - 1] * (n - 1) + up[i]) / n
        ad[i] = (ad[i - 1] * (n - 1) + dn[i]) / n
    rs = np.divide(au, ad, out=np.full_like(c, np.inf), where=ad > 0)
    r = 100 - 100 / (1 + rs)
    r[:n + 1] = 50.0
    return r


def _atr_pct(h, l, c, n: int = 14) -> np.ndarray:
    pc = np.roll(c, 1)
    pc[0] = c[0]
    tr = np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc)))
    a = np.convolve(tr, np.ones(n) / n, mode="full")[:len(tr)]
    return a / c * 100


def sel(gerak: float, rsi: float, atr: float) -> int:
    return int(np.searchsorted(B_GERAK, gerak)) * 28 + int(np.searchsorted(B_RSI, rsi)) * 4 + int(np.searchsorted(B_ATR, atr))


def _berkas_cache() -> Path:
    from core.historis.unduh import HISTORIS_DIR
    return HISTORIS_DIR / "mesin_waktu_1h.npz"


def bangun(paksa: bool = False) -> dict | None:
    """Gabungkan semua pair 1 jam jadi satu larik + fitur per jam; simpan .npz. Dipanggil otomatis oleh indeks()."""
    f = _berkas_cache()
    if f.exists() and not paksa and time.time() - f.stat().st_mtime < 24 * 3600:
        z = np.load(f, allow_pickle=True)
        return {k: z[k] for k in z.files}
    from core.historis.unduh import HISTORIS_DIR, baca
    ts, hi, lo, cl, fit, valid, pair_id, nama = [], [], [], [], [], [], [], []
    for i, p in enumerate(sorted(x.name.replace(".csv.gz", "") for x in (HISTORIS_DIR / "klines" / "1h").glob("*.csv.gz"))):
        r = baca(p, "1h")
        if len(r) < 24 * 30:
            continue
        a = np.array([(x[0], x[2], x[3], x[4]) for x in r], dtype=float)
        t, h, l, c = a[:, 0], a[:, 1], a[:, 2], a[:, 3]
        g = np.zeros_like(c)
        g[24:] = (c[24:] / c[:-24] - 1) * 100
        s = np.vectorize(sel)(g, _rsi(c), _atr_pct(h, l, c))
        v = np.zeros(len(c), dtype=bool)
        v[24:len(c) - JAM - 1] = True                                       # cukup sejarah & cukup masa depan untuk simulasi
        ts.append(t); hi.append(h); lo.append(l); cl.append(c); fit.append(s); valid.append(v)
        pair_id.append(np.full(len(c), len(nama), dtype=np.int16)); nama.append(p)
    if not ts:
        return None
    d = {"ts": np.concatenate(ts), "hi": np.concatenate(hi), "lo": np.concatenate(lo), "cl": np.concatenate(cl),
         "sel": np.concatenate(fit).astype(np.int16), "valid": np.concatenate(valid), "pair": np.concatenate(pair_id), "nama": np.array(nama)}
    try:
        np.savez_compressed(f, **d)
    except OSError:
        pass
    return d


def indeks() -> dict | None:
    with _KUNCI:
        if _IDX.get("d") is None or time.time() - _IDX.get("t", 0) > 24 * 3600:
            d = bangun()
            if d is None:
                return None
            urut = np.argsort(d["sel"], kind="stable")
            urut = urut[d["valid"][urut]]
            d["urut"] = urut
            d["awal"] = np.searchsorted(d["sel"][urut], np.arange(253))
            _IDX.update(d=d, t=time.time())
        return _IDX["d"]


def fitur_saat(pair: str, ts: float) -> tuple[float, float, float] | None:
    """(gerak24 %, RSI, ATR %) pair pada jam terakhir sebelum ts, dari data historis."""
    d = indeks()
    if d is None:
        return None
    sym = str(pair).replace("/", "").upper()
    w = np.where(d["nama"] == sym)[0]
    if not len(w):
        return None
    m = d["pair"] == w[0]
    t = d["ts"][m]
    i = int(np.searchsorted(t, ts)) - 1
    if i < 24:
        return None
    c = d["cl"][m][:i + 1]
    h, l = d["hi"][m][:i + 1], d["lo"][m][:i + 1]
    return float((c[-1] / c[-25] - 1) * 100), float(_rsi(c[-200:])[-1]), float(_atr_pct(h[-30:], l[-30:], c[-30:])[-1])


def simulasi(arah: str, sl_pct: float, tp_pct: float, gerak: float, rsi: float, atr: float, sebelum: float | None = None,
             n: int = 600, seed: int = 7) -> dict | None:
    """Simulasi dari momen historis mirip. sl_pct/tp_pct dalam persen (mis. 4.0, 8.0)."""
    d = indeks()
    if d is None or sl_pct <= 0 or tp_pct <= 0:
        return None
    s = sel(gerak, rsi, atr)
    cand = d["urut"][d["awal"][s]:d["awal"][s + 1]]
    batas = (sebelum or time.time()) - JEDA_AMAN - JAM * 3600
    cand = cand[d["ts"][cand] < batas]
    _hari = float(os.environ.get("MESIN_WAKTU_HARI", "0") or 0)                # 0 = seluruh sejarah; >0 = hanya momen N hari terakhir (watak pasar terkini)
    if _hari > 0:
        cand = cand[d["ts"][cand] >= batas - _hari * 86400]
    if len(cand) < 80:
        return None
    rng = np.random.default_rng(seed)
    g = rng.choice(cand, size=min(n, len(cand)), replace=False)
    e = d["cl"][g]
    j = g[:, None] + np.arange(1, JAM + 1)
    H, L, C = d["hi"][j], d["lo"][j], d["cl"][j]
    if str(arah).lower() == "short":
        kena_sl, kena_tp = H >= (e * (1 + sl_pct / 100))[:, None], L <= (e * (1 - tp_pct / 100))[:, None]
        akhir = -(C[:, -1] / e - 1) * 100
    else:
        kena_sl, kena_tp = L <= (e * (1 - sl_pct / 100))[:, None], H >= (e * (1 + tp_pct / 100))[:, None]
        akhir = (C[:, -1] / e - 1) * 100
    i_sl = np.where(kena_sl.any(1), kena_sl.argmax(1), JAM + 1)
    i_tp = np.where(kena_tp.any(1), kena_tp.argmax(1), JAM + 1)
    sl_dulu = (i_sl <= i_tp) & (i_sl <= JAM)
    tp_dulu = (i_tp < i_sl) & (i_tp <= JAM)
    hasil = np.where(sl_dulu, -sl_pct, np.where(tp_dulu, tp_pct, np.clip(akhir, -sl_pct, tp_pct)))
    return {"n": int(len(g)), "p_tp": round(float(tp_dulu.mean()), 3), "p_sl": round(float(sl_dulu.mean()), 3),
            "harapan": round(float(hasil.mean()), 3), "median": round(float(np.median(hasil)), 3), "sel": s}


def untuk_kandidat(pair: str, arah: str, sl_pct: float, tp_pct: float, ts: float | None = None) -> dict | None:
    try:
        ts = ts or time.time()
        f = fitur_saat(pair, ts)
        if f is None:
            return None
        r = simulasi(arah, sl_pct, tp_pct, *f, sebelum=ts)
        if r:
            r["fitur"] = {"gerak24": round(f[0], 2), "rsi": round(f[1], 1), "atr": round(f[2], 2)}
        return r
    except Exception:                                                  # noqa: BLE001
        log.debug("[MESIN_WAKTU] gagal %s", pair, exc_info=True)
        return None
