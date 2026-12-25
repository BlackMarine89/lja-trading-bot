"""Uji balik sinyal JARVIS GC4 pada data historis (19 Okt 2026) -> bukti historis untuk otak bot.

Tiap sinyal (long asli + short cermin) disimulasikan dua cara:
  A) EXIT BOT  : aturan exit bot yang berlaku sekarang — SL (k x ATR, dijepit 4-8%, tolak > 12%), target 2 x SL, tangga keluar 30%/43%,
                 lantai trailing (arm max(gaya, 40% target), keep gaya, min 2,3%; >=3% -> 1,5%; pengaman impas >=1,2% -> 0,3%), horizon gaya.
  B) EXIT GC4  : SL yang sama, keluar di open candle berikutnya setelah label EXIT indikator (maks 60 candle).
Masuk di OPEN candle sesudah sinyal (tanpa melihat masa depan). Dalam satu candle stop diperiksa sebelum puncak diperbarui (konservatif).
Hasil bersih dikurangi biaya putaran profil aktif. Pembanding: masuk di setiap candle ke-7 dengan aturan sama (garis dasar acak).
Ringkasan per (tf, arah, grade, jenis sinyal, tren EMA200, rezim BTC) ditulis ke data/brain/bukti_historis.json dan salinan di SSD.

    .venv/bin/python -m core.historis.uji_balik --tf 1h 4h 1d
"""
from __future__ import annotations

import argparse
import json
import math
import time
from collections import defaultdict
from pathlib import Path

import numpy as np

from core.historis import gc4, unduh

_REPO = Path(__file__).resolve().parents[2]
OUT = _REPO / "data/brain/bukti_historis.json"
IMPAS = [0.012, 0.003]                                             # pengaman impas (pemicu, kunci) — diisi dari .env di uji()
GAYA = {"1h": ("INTRADAY", 1.8, 0.70, 12, 4.0), "4h": ("SWING_PENDEK", 2.5, 0.55, 12, 2.0), "1d": ("SWING_PANJANG", 3.5, 0.45, 5, 1.0)}
#        tf : (gaya, lock_arm %, keep, horizon candle, pengali ATR -> SL)


def _biaya() -> float:
    try:                                                           # profil biaya aktif dari .env (tanpa ini terbaca bawaan 1,3% dengan pajak 1%)
        from dotenv import load_dotenv
        load_dotenv(_REPO / ".env")
    except Exception:                                              # noqa: BLE001
        pass
    try:
        from core.risk import cost_profile as cp
        return float(cp.roundtrip_cost_pct())
    except Exception:                                              # noqa: BLE001
        return 0.21


def _lantai(peak: float, target: float, arm_g: float, keep: float, tangga: int) -> float | None:
    """Port execution.lantai_trailing (pecahan, mis. 0.023)."""
    arm = max(arm_g, 0.4 * target)
    f = None
    if peak >= arm:
        f = max(peak * keep, 0.023)
    elif peak >= max(0.03, 0.25 * target):
        f = 0.015
    elif IMPAS[0] > 0 and peak >= IMPAS[0]:
        f = IMPAS[1]
    if f is not None and tangga >= 2:
        f = max(f, peak * 0.75)
    return f


def simulasi_bot(o, h, l, c, i0: int, arah: int, sl: float, tf: str) -> tuple[float, str, int]:
    """Kembalikan (hasil kotor %, jenis exit, lama candle). arah +1 long / -1 short."""
    _, arm_g, keep, hz, _ = GAYA[tf]
    arm_g /= 100.0
    e = o[i0]
    target = 2.0 * sl
    t1 = max(0.015, arm_g, 0.35 * target)
    t2 = max(t1 + 0.01, 0.65 * target)
    sisa, hasil, peak, tangga = 1.0, 0.0, 0.0, 0
    for j in range(i0, min(len(c), i0 + hz)):
        ret_buka = (o[j] / e - 1) if arah > 0 else (1 - o[j] / e)
        ret_buruk = (l[j] / e - 1) if arah > 0 else (1 - h[j] / e)
        ret_baik = (h[j] / e - 1) if arah > 0 else (1 - l[j] / e)
        f = _lantai(peak, target, arm_g, keep, tangga)
        stop = max(-sl, f) if f is not None else -sl
        if ret_buruk <= stop:                                      # candle dibuka di bawah stop (gap): keluar di harga open, bukan di stop
            return hasil + sisa * min(stop, ret_buka) * 100, ("SL" if f is None or f < -sl else "LANTAI"), j - i0 + 1
        peak = max(peak, ret_baik)
        if tangga == 0 and peak >= t1:
            hasil += sisa * 0.30 * t1 * 100; sisa *= 0.70; tangga = 1
        if tangga == 1 and peak >= t2:
            hasil += sisa * 0.43 * t2 * 100; sisa *= 0.57; tangga = 2
        if peak >= target:
            return hasil + sisa * target * 100, "TP", j - i0 + 1
    j = min(len(c), i0 + hz) - 1
    akhir = (c[j] / e - 1) if arah > 0 else (1 - c[j] / e)
    return hasil + sisa * akhir * 100, "WAKTU", j - i0 + 1


def simulasi_gc4(o, h, l, c, ex, i0: int, arah: int, sl: float) -> tuple[float, str, int]:
    e = o[i0]
    for j in range(i0, min(len(c), i0 + 60)):
        if ((l[j] / e - 1) if arah > 0 else (1 - h[j] / e)) <= -sl:
            return -sl * 100, "SL", j - i0 + 1
        if ex[j] and j + 1 < len(o):
            return ((o[j + 1] / e - 1) if arah > 0 else (1 - o[j + 1] / e)) * 100, "EXIT_GC4", j - i0 + 2
    j = min(len(c), i0 + 60) - 1
    return ((c[j] / e - 1) if arah > 0 else (1 - c[j] / e)) * 100, "WAKTU", j - i0 + 1


def _ringkas(v: list[float]) -> dict:
    a = np.array(v, float)
    m, k = a[a > 0].sum(), -a[a < 0].sum()
    return {"n": int(len(a)), "menang": round(float((a > 0).mean()), 3), "rata": round(float(a.mean()), 3), "median": round(float(np.median(a)), 3),
            "pf": round(float(m / k), 2) if k > 0 else None}


def uji(tfs: list[str], syms: list[str] | None = None, tulis: bool = True) -> dict:
    import os
    biaya = _biaya()
    IMPAS[0] = float(os.environ.get("TRAIL_IMPAS_PICU_PCT", "1.2") or 0) / 100.0
    IMPAS[1] = float(os.environ.get("TRAIL_IMPAS_KUNCI_PCT", "0.3") or 0.3) / 100.0
    syms = syms or unduh.semesta()
    btc = {}
    for tf in tfs:
        rb = unduh.baca("BTCUSDT", tf)
        if rb:
            d = gc4.hitung(gc4.dari_klines(rb))
            btc[tf] = (d["close"] > d["ema200"]).to_dict()
    hasil: dict[str, list[float]] = defaultdict(list)
    hasil_gc4: dict[str, list[float]] = defaultdict(list)
    exit_n: dict[str, dict] = defaultdict(lambda: defaultdict(int))
    per_pair: dict[str, list[float]] = defaultdict(list)
    dasar: dict[str, list[float]] = defaultdict(list)
    tahun: dict[str, list[float]] = defaultdict(list)
    rentang = {}
    for tf in tfs:
        mult = GAYA[tf][4]
        for s in syms:
            rows = unduh.baca(s, tf)
            if len(rows) < 260:
                continue
            df = gc4.hitung(gc4.dari_klines(rows))
            o, h, l, c = (df[x].to_numpy(float) for x in ("open", "high", "low", "close"))
            atr = df["atr_pct"].to_numpy(float)
            rentang[f"{s}/{tf}"] = [float(rows[0][0]), float(rows[-1][0])]
            bx = btc.get(tf, {})
            for arah_n, arah in (("long", 1), ("short", -1)):
                sig, grade, jenis, ex = (df[f"{arah_n}_{x}"].to_numpy() for x in ("sinyal", "grade", "jenis", "exit"))
                tren = (c > df["ema200"].to_numpy(float)) if arah > 0 else (c < df["ema200"].to_numpy(float))
                for i in range(200, len(c) - 2):
                    acak = (i % 7 == 0)
                    if not (sig[i] or acak) or math.isnan(atr[i]):
                        continue
                    sl_raw = atr[i] * mult
                    if sl_raw > 12.0:                              # pagar: terlalu volatil -> tidak diambil
                        continue
                    sl = min(8.0, max(4.0, sl_raw)) / 100.0
                    g, how, n_c = simulasi_bot(o, h, l, c, i + 1, arah, sl, tf)
                    if acak:
                        dasar[f"{tf}|{arah_n}"].append(g - biaya)
                    if not sig[i]:
                        continue
                    net = g - biaya
                    rez = "btc_naik" if bx.get(df.index[i], True) else "btc_turun"
                    tr = "searah_ema200" if tren[i] else "lawan_ema200"
                    for kunci in (f"{tf}|{arah_n}|semua", f"{tf}|{arah_n}|{grade[i]}", f"{tf}|{arah_n}|{jenis[i]}", f"{tf}|{arah_n}|{grade[i]}|{tr}",
                                  f"{tf}|{arah_n}|{grade[i]}|{rez}", f"{tf}|{arah_n}|{tr}|{rez}"):
                        hasil[kunci].append(net)
                    tahun[f"{tf}|{arah_n}|{df.index[i].year}"].append(net)   # konsistensi lintas tahun (pasar naik & turun)
                    exit_n[f"{tf}|{arah_n}"][how] += 1
                    per_pair[f"{s}|{tf}|{arah_n}"].append(net)
                    g2, _, _ = simulasi_gc4(o, h, l, c, ex, i + 1, arah, sl)
                    hasil_gc4[f"{tf}|{arah_n}|{grade[i]}"].append(g2 - biaya)
                    hasil_gc4[f"{tf}|{arah_n}|semua"].append(g2 - biaya)
    out = {"ts": time.time(), "biaya_pct": biaya, "tf": tfs, "n_pair": len({k.split("/")[0] for k in rentang}),
           "rentang": {"mulai": min((v[0] for v in rentang.values()), default=None), "akhir": max((v[1] for v in rentang.values()), default=None)},
           "exit_bot": {k: _ringkas(v) for k, v in hasil.items() if len(v) >= 10},
           "exit_gc4": {k: _ringkas(v) for k, v in hasil_gc4.items() if len(v) >= 10},
           "dasar_acak": {k: _ringkas(v) for k, v in dasar.items()},
           "jenis_exit": {k: dict(v) for k, v in exit_n.items()},
           "per_pair": {k: _ringkas(v) for k, v in per_pair.items() if len(v) >= 8},
           "per_tahun": {k: _ringkas(v) for k, v in tahun.items() if len(v) >= 10}}
    out["impas"] = {"picu_pct": IMPAS[0] * 100, "kunci_pct": IMPAS[1] * 100}
    if not tulis:
        return out
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        (unduh.HISTORIS_DIR / "bukti_historis.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tf", nargs="+", default=["1h", "4h", "1d"])
    ap.add_argument("--pair", nargs="*")
    a = ap.parse_args()
    r = uji(a.tf, a.pair)
    for k in sorted(r["exit_bot"]):
        if k.count("|") <= 2:
            print(f"{k:32s} {r['exit_bot'][k]}")
    print("dasar acak:", r["dasar_acak"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
