"""Riset keunggulan 5 tahun (1 Nov 2026, lanjutan scripts/riset_edge.py).

riset_edge.py: kandidat bot 17 hari (14–31 Okt) tidak punya nilai prediksi yang andal — searah rugi, terbalik tidak signifikan,
dan "terbalik" sebagian besar efek pasar turun pada kandidat long. 17 hari terlalu pendek; di sini diuji aturan SEDERHANA dari
bahan yang sama dengan fitur bot (perubahan 24 jam / 7 hari) di candle 1h Binance ±5 tahun, ±97 pair (SSD).

Varian (ditetapkan sebelum dijalankan, tidak dicari-cari):
  XS_MOM_24 / XS_REV_24 : tiap 00:00 UTC, urutkan pair menurut return 24 jam; long 5 teratas & short 5 terbawah (MOM) atau sebaliknya (REV).
  XS_MOM_7H / XS_REV_7H : sama, return 7 hari.
  TS_FADE_8 / TS_IKUT_8 : per pair, cek tiap 4 jam; bila |return 24 jam| >= 8% -> lawan (FADE) atau ikuti (IKUT) gerakannya.
  Semua ditahan 24 jam (exit polos di close), tidak tumpang-tindih per pair.
Batasan: semesta = pair yang ada SEKARANG (bias penyintas: koin yang mati tidak ikut), harga spot Binance, funding tidak dihitung.

    .venv/bin/python scripts/riset_5tahun.py
"""
from __future__ import annotations

import json
import os
import random
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from core.historis.unduh import HISTORIS_DIR, baca  # noqa: E402

BIAYA = (0.21, 0.10)
K = 5
TAHAN = 24
_ABAIKAN = {"USDCUSDT", "FDUSDUSDT", "TUSDUSDT", "WBTCUSDT", "XAUTUSDT", "PAXGUSDT", "USD1USDT", "RLUSDUSDT", "XUSDUSDT", "DAIUSDT"}


def muat():
    syms = sorted(f[:-7] for f in os.listdir(HISTORIS_DIR / "klines" / "1h") if f.endswith(".csv.gz") and f[:-7] not in _ABAIKAN)
    data = {s: baca(s, "1h") for s in syms}
    data = {s: r for s, r in data.items() if len(r) > 24 * 60}
    t_min = min(r[0][0] for r in data.values())
    t_max = max(r[-1][0] for r in data.values())
    n = int((t_max - t_min) // 3600) + 1
    close = np.full((n, len(data)), np.nan)
    for j, (s, rows) in enumerate(data.items()):
        a = np.array(rows)
        idx = ((a[:, 0] - t_min) // 3600).astype(int)
        close[idx, j] = a[:, 4]
    return list(data), t_min, close


def trades(nama: str, syms, t0, C) -> list[tuple[float, float]]:
    """[(ts, gross%)]."""
    out = []
    n = C.shape[0]
    if nama.startswith("XS"):
        lb = 24 if nama.endswith("24") else 24 * 7
        mom = "MOM" in nama
        start = int(((86400 - t0 % 86400) % 86400) // 3600)                      # jam pertama yang 00:00 UTC
        for i in range(max(start, lb), n - TAHAN, 24):
            r = C[i] / C[i - lb] - 1
            f = C[i + TAHAN] / C[i] - 1
            ok = np.isfinite(r) & np.isfinite(f)
            if ok.sum() < 3 * K:
                continue
            ids = np.where(ok)[0]
            urut = ids[np.argsort(r[ids])]
            atas, bawah = urut[-K:], urut[:K]
            longs, shorts = (atas, bawah) if mom else (bawah, atas)
            ts = t0 + i * 3600
            out += [(ts, 100 * f[j]) for j in longs] + [(ts, -100 * f[j]) for j in shorts]
    else:
        fade = "FADE" in nama
        for j in range(C.shape[1]):
            c = C[:, j]
            i = 24
            while i < n - TAHAN:
                r = c[i] / c[i - 24] - 1
                f = c[i + TAHAN] / c[i] - 1
                if np.isfinite(r) and np.isfinite(f) and abs(r) >= 0.08:
                    arah = (-1 if r > 0 else 1) if fade else (1 if r > 0 else -1)
                    out.append((t0 + i * 3600, 100 * arah * f))
                    i += TAHAN
                else:
                    i += 4
    return out


def ringkas(h: list[tuple[float, float]], biaya: float) -> dict:
    net = [(t, g - biaya) for t, g in h]
    per_hari = defaultdict(list)
    per_th = defaultdict(list)
    for t, v in net:
        per_hari[int(t // 86400)].append(v)
        per_th[time.gmtime(t).tm_year].append(v)
    hari = list(per_hari.values())
    rnd = random.Random(1)
    boot = sorted(np.mean([v for _ in range(len(hari)) for v in rnd.choice(hari)]) for _ in range(1000))
    vals = [v for _, v in net]
    return {"n": len(vals), "rata": round(float(np.mean(vals)), 3), "ci95": (round(float(boot[25]), 3), round(float(boot[974]), 3)),
            "menang": round(100 * float(np.mean([v > 0 for v in vals]))),
            "per_tahun": {y: round(float(np.mean(v)), 2) for y, v in sorted(per_th.items())}}


def main() -> None:
    syms, t0, C = muat()
    print(f"{len(syms)} pair, {C.shape[0]} jam ({time.strftime('%Y-%m-%d', time.gmtime(t0))} s/d {time.strftime('%Y-%m-%d', time.gmtime(t0 + C.shape[0] * 3600))})")
    lap = {"dibuat": time.strftime("%Y-%m-%d %H:%M"), "pair": len(syms), "varian": {}}
    for nama in ("XS_MOM_24", "XS_REV_24", "XS_MOM_7H", "XS_REV_7H", "TS_FADE_8", "TS_IKUT_8"):
        h = trades(nama, syms, t0, C)
        g = ringkas(h, 0.0)
        a = ringkas(h, 0.21)
        b = ringkas(h, 0.10)
        th = a["per_tahun"]
        lolos = a["rata"] > 0 and a["ci95"][0] > 0 and sum(v > 0 for y, v in th.items() if 2022 <= y <= 2026) >= 4
        lap["varian"][nama] = {"kotor": g, "biaya0.21": a, "biaya0.10": b, "kandidat": lolos}
        print(f"{nama:10s} n={a['n']:6d} kotor {g['rata']:+.3f} | @0.21 {a['rata']:+.3f} CI95 {a['ci95']} menang {a['menang']}% | @0.10 {b['rata']:+.3f}"
              f" | per tahun @0.21 {th} {'<- KANDIDAT' if lolos else ''}")
    out = REPO / "data" / "analytics" / "riset_5tahun.json"
    out.write_text(json.dumps(lap, indent=1), encoding="utf-8")
    print(f"-> {out}")


if __name__ == "__main__":
    main()
