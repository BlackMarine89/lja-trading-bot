"""Uji balik SKENARIO bot (core/brain/skenario.py) pada candle 1 jam historis (19 Okt 2026).

Skenario dihitung persis seperti di bot (jendela 100 candle 1H, candle terakhir dianggap belum selesai) setiap LANGKAH jam, masuk di open
candle berikutnya searah skenario, disimulasikan dengan exit bot (uji_balik.simulasi_bot) untuk dua gaya: INTRADAY (12 jam) dan
SWING_PENDEK (48 jam). Kecenderungan pasar (market breadth) tidak tersedia historis -> condong=None.
Pembanding: masuk acak di jam yang sama (long & short). Hasil ditambahkan ke data/brain/bukti_historis.json kunci "skenario".

    .venv/bin/python -m core.historis.uji_skenario --tahun 2 --langkah 2
"""
from __future__ import annotations

import argparse
import json
import math
import os
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from core.historis import gc4, unduh, uji_balik as ub

GAYA_UJI = {"intraday": ("INTRADAY", 1.8, 0.70, 12, 4.0), "swing": ("SWING_PENDEK", 2.5, 0.55, 48, 4.0)}


def _satu_pair(args) -> dict:
    sym, tahun, langkah, biaya, impas = args
    from core.brain import skenario as sk
    ub.IMPAS[:] = impas
    rows = unduh.baca(sym, "1h")
    if len(rows) < 400:
        return {}
    t_awal = time.time() - tahun * 365 * 86400
    df = gc4.hitung(gc4.dari_klines(rows))
    o, h, l, c, atr = (df[x].to_numpy(float) for x in ("open", "high", "low", "close", "atr_pct"))
    sub = df[["open", "high", "low", "close", "volume"]]
    hasil = defaultdict(list)
    for i in range(250, len(c) - 50, langkah):
        if rows[i][0] < t_awal or math.isnan(atr[i]) or atr[i] * 4.0 > 12.0:
            continue
        r = sk.nilai(sk.fitur(sub.iloc[i - 99:i + 2]))
        nama, arah_s = r.get("skenario"), r.get("arah")
        sl = min(8.0, max(4.0, atr[i] * 4.0)) / 100.0
        for gn, g in GAYA_UJI.items():
            ub.GAYA["_uji"] = g
            for an, a in (("long", 1), ("short", -1)):
                net = ub.simulasi_bot(o, h, l, c, i + 1, a, sl, "_uji")[0] - biaya
                hasil[f"{gn}|acak|{an}"].append(net)
                if arah_s == an:
                    hasil[f"{gn}|{nama}"].append(net)
                    kuat = "kuat" if r.get("skor", 0) >= 5 else "sedang"
                    hasil[f"{gn}|{nama}|{kuat}"].append(net)
                    hasil[f"{gn}|{nama}|{time.gmtime(rows[i][0]).tm_year}"].append(net)
        if nama == "TIDAK_JELAS":
            hasil["n_tidak_jelas"].append(0.0)
    return {k: v for k, v in hasil.items()}


def uji(tahun: float = 2.0, langkah: int = 2) -> dict:
    biaya = ub._biaya()
    impas = [float(os.environ.get("TRAIL_IMPAS_PICU_PCT", "2.0") or 0) / 100.0, float(os.environ.get("TRAIL_IMPAS_KUNCI_PCT", "0.5") or 0.5) / 100.0]
    gabung = defaultdict(list)
    syms = unduh.semesta()
    with ProcessPoolExecutor(max_workers=max(1, (os.cpu_count() or 2) - 1)) as ex:
        for d in ex.map(_satu_pair, [(s, tahun, langkah, biaya, impas) for s in syms]):
            for k, v in d.items():
                gabung[k] += v
    out = {"ts": time.time(), "tahun": tahun, "langkah_jam": langkah, "n_tidak_jelas": len(gabung.pop("n_tidak_jelas", [])),
           "hasil": {k: ub._ringkas(v) for k, v in gabung.items() if len(v) >= 30}}
    try:
        d = json.loads(ub.OUT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    d["skenario"] = out
    ub.OUT.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        (unduh.HISTORIS_DIR / "bukti_historis.json").write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tahun", type=float, default=2.0)
    ap.add_argument("--langkah", type=int, default=2)
    a = ap.parse_args()
    r = uji(a.tahun, a.langkah)
    for k in sorted(r["hasil"]):
        if k.count("|") == 1 or "|acak|" in k:
            print(f"{k:32s} {r['hasil'][k]}")
    print("TIDAK_JELAS:", r["n_tidak_jelas"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
