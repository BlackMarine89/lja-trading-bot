"""Pantau putusan dua Ketua (Jev + Qwen), hanya membaca. Sumber: data/brain/ketua_ganda.jsonl, v2_runs.jsonl, log bot, candle publik Bybit.

    .venv/bin/python scripts/pantau_jev.py [jam]     (bawaan: sejak dua Ketua aktif, 5 Nov 2026 19:27)

Hasil 4 jam = harga 4 jam sesudah keputusan searah posisi, dipotong BIAYA (0,21%), tanpa SL/TP. Ini ukuran kasar penilaian, bukan PnL.
"""
from __future__ import annotations

import glob
import json
import os
import re
import sys
import time
import urllib.request
from collections import Counter, defaultdict
from core.exchange import wilayah

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AWAL = time.mktime((2026, 11, 5, 19, 27, 0, 0, 0, -1))
BIAYA = 0.21


def baca(nama: str, sejak: float) -> list[dict]:
    out = []
    try:
        for l in open(os.path.join(REPO, "data", "brain", nama), errors="replace"):
            try:
                d = json.loads(l)
            except ValueError:
                continue
            if float(d.get("ts") or 0) >= sejak:
                out.append(d)
    except OSError:
        pass
    return out


def harga_jam(pair: str) -> dict[int, float]:
    try:
        u = wilayah.rest(f"/v5/market/kline?category=linear&symbol={pair.replace('/', '')}&interval=60&limit=300")
        r = json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "jarvis-bot"}), timeout=15))
        return {int(x[0]) // 3600000: float(x[1]) for x in r["result"]["list"]}
    except Exception:                                              # noqa: BLE001
        return {}


def dibuka(sejak: float) -> dict[str, list[str]]:
    awal, out = time.strftime("%Y-%m-%d %H:%M", time.localtime(sejak)), defaultdict(list)
    for f in sorted(glob.glob(os.path.join(REPO, "logs", "trading_bot.log*")), key=os.path.getmtime)[-45:]:
        if os.path.getmtime(f) < sejak:
            continue
        for l in open(f, errors="replace"):
            if "LIVE POSITION] OPEN" in l and l[:16] >= awal:
                m = re.search(r"OPEN (LONG|SHORT) (\S+)", l)
                if m:
                    out[m.group(2)].append(l[:19])
    return out


def main() -> None:
    sejak = time.time() - float(sys.argv[1]) * 3600 if len(sys.argv) > 1 else AWAL
    g = baca("ketua_ganda.jsonl", sejak)
    print(f"Sejak {time.strftime('%d %b %H:%M', time.localtime(sejak))}: {len(g)} penilaian")
    ent, pos = [x for x in g if x.get("jenis") == "entry"], [x for x in g if x.get("jenis") == "posisi"]
    print("Entry per rute/putusan:", dict(Counter(f"{x['rute']}:{x['putusan']}" for x in ent)))
    print("Posisi per rute/putusan:", dict(Counter(f"{x['rute']}:{x['putusan']}" for x in pos)))
    print("Qwen gagal menjawab:", sum(1 for x in g if x.get("rute") == "qwen" and not x.get("qwen_jawab")))
    print("Nilai Jev entry <30/30-68/68+:", [sum(a <= x["jev"] < b for x in ent) for a, b in ((0, .3), (.3, .68), (.68, 1.01))])
    print("Trade belajar bayangan (tanpa order):", len(baca("belajar_bayangan.jsonl", sejak)))
    print("Scan Jev (tanpa order):", dict(Counter(x.get("putusan") for x in baca("jev_scan.jsonl", sejak))))
    sys.path.insert(0, REPO)
    from core.brain import jev_evaluasi as _ev
    _ev.perbarui()
    from core.brain import tren_harian as _th
    print("Pembanding tren tanpa LLM (tanpa order):", _th.ringkas_bayangan())
    print("Uji maju tren pada scan:", _ev.ringkas_tren(sejak=sejak))
    print("Rapor Jev (hasil 4 jam):")
    for x in _ev.ringkas(sejak=sejak):
        print(f"  {x['sumber']}, nilai {x['zona']}: n={x['n']}, {x['rata']:+.2f}%, menang {x['menang']}%")
    runs = baca("v2_runs.jsonl", sejak)
    buang = Counter(re.sub(r"[\d.]+", "#", str(a.get("alasan")))[:40] for d in runs for a in d.get("audit_dropped") or [] if a.get("jenis") == "entry")
    print("Dibuang sesudah Ketua:", dict(buang), "| auditor tidak setuju tapi tetap jalan:", sum(len(d.get("auditor_tidak_setuju") or []) for d in runs))
    buka = dibuka(sejak)
    harga, grup = {}, defaultdict(list)
    print("Entry disetujui:")
    for x in ent:
        if x["putusan"] != "setuju":
            continue
        t = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(x["ts"]))
        print(f"  {t[11:16]} {x['pair']} {x['arah']} oleh {x['rute']} jev={x['jev']:.2f} -> {'DIBUKA' if any(b >= t for b in buka.get(x['pair'], [])) else 'BELUM/TIDAK DIBUKA'}")
    for x in ent:
        j, p = int(x["ts"] // 3600), x["pair"]
        if x["ts"] > time.time() - 5 * 3600:
            continue
        harga.setdefault(p, harga_jam(p))
        a, b = harga[p].get(j + 1), harga[p].get(j + 5)
        if a and b:
            grup[f"{x['rute']}:{x['putusan']}"].append((b / a - 1) * 100 * (1 if x["arah"] == "long" else -1) - BIAYA)
    print("Hasil 4 jam setelah biaya (rata%, n, menang%):")
    for k, v in sorted(grup.items()):
        print(f"  {k}: {sum(v) / len(v):+.2f}%, n={len(v)}, {round(100 * sum(n > 0 for n in v) / len(v))}%")
    if not grup:
        print("  belum ada yang berumur lebih dari 5 jam")


if __name__ == "__main__":
    main()
