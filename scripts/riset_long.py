"""Apakah penyaringan kandidat LONG benar? (5 Nov 2026, Pemilik: "kenapa bot tidak mau entry long baik di PC dan Mac").

Tidak menyentuh bot. Kandidat bayangan long 7 hari terakhir (data/brain/bayangan_exit_nyata.jsonl), dipisah menurut perubahan 24 jam saat
sinyal (aturan #13 memveto long dengan change_24h >= 3): label exit nyata (gross) + return polos 4/24 jam dari candle 1h (entry = open candle
berikutnya). Lalu uji 5 tahun: long semua pair saat breadth kuat (>= 70% pair naik 24 jam), dipisah change_24h pair < 3 / 3-8 / >= 8, tahan 24 jam.
"""
from __future__ import annotations

import json
import random
import sys
import time
from bisect import bisect_right
from collections import defaultdict
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))
from riset_5tahun import muat  # noqa: E402
from riset_edge import candle  # noqa: E402

BIAYA = 0.21


def ci_hari(h):
    per = defaultdict(list)
    for t, v in h:
        per[int(t // 86400)].append(v)
    hari = list(per.values())
    rnd = random.Random(1)
    b = sorted(np.mean([x for _ in hari for x in rnd.choice(hari)]) for _ in range(1000))
    return round(float(np.mean([v for _, v in h])), 2), (round(float(b[25]), 2), round(float(b[974]), 2)), len(h), len(hari)


def bagian_kandidat():
    t0 = time.time() - 7 * 86400
    grup = defaultdict(list)
    for ln in open(REPO / "data/brain/bayangan_exit_nyata.jsonl", encoding="utf-8"):
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if d.get("arah") != "long" or float(d.get("ts") or 0) < t0:
            continue
        sym, ts = str(d["pair"]).replace("/", ""), float(d["ts"])
        tss, rows = candle(sym)
        i = bisect_right(tss, ts)
        if not rows or i < 25 or i + 24 > len(rows):
            hz = None
        else:
            hz = rows[i][1]
        if not rows or i < 25:
            continue
        ch = (rows[i - 1][4] / rows[i - 25][4] - 1) * 100
        k = "naik>=3 (DIVETO #13)" if ch >= 3 else "naik<3"
        grup[k + " | label exit"].append((ts, float(d.get("gross") or 0) - BIAYA))
        if hz:
            grup[k + " | tahan 4j"].append((ts, (rows[i + 3][4] / hz - 1) * 100 - BIAYA))
            grup[k + " | tahan 24j"].append((ts, (rows[i + 23][4] / hz - 1) * 100 - BIAYA))
    print("KANDIDAT LONG 7 HARI (bersih @0,21; CI per hari)")
    for k in sorted(grup):
        print(f"  {k:36s}", ci_hari(grup[k]))


def bagian_5th():
    syms, t0, C = muat()
    n = C.shape[0]
    grup = defaultdict(list)
    for i in range(24, n - 24, 24):
        r = C[i] / C[i - 24] - 1
        f = C[i + 24] / C[i] - 1
        ok = np.isfinite(r) & np.isfinite(f)
        if ok.sum() < 15:
            continue
        kuat = (r[ok] > 0).mean() >= 0.7
        ts = t0 + i * 3600
        for j in np.where(ok)[0]:
            ch = r[j] * 100
            kel = "<3" if ch < 3 else ("3-8" if ch < 8 else ">=8")
            grup[("breadth>=70%" if kuat else "breadth lain") + " | change " + kel].append((ts, 100 * f[j] - BIAYA))
    print("LONG 5 TAHUN, tahan 24 jam (bersih @0,21; CI per hari)")
    for k in sorted(grup):
        print(f"  {k:36s}", ci_hari(grup[k]))


if __name__ == "__main__":
    bagian_kandidat()
    bagian_5th()
