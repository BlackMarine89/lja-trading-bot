#!/usr/bin/env python3
"""Nilai uji bayangan Ketua (21 Okt 2026): siapa yang memutuskan paling baik pada kasus yang SAMA?

    .venv/bin/python scripts/nilai_ketua_bayangan.py [--jam 24]

Sumber: data/brain/ketua_bayangan.jsonl (Ketua asli + calon pada prompt yang sama). Arah & harga saat keputusan diambil dari
data/brain/v2_runs.jsonl (run terdekat), arah posisi dari data/trades.jsonl. Harga sesudahnya: candle 1 jam publik Binance.
Ukuran per model (biaya 0,2%/putaran):
  entry  : hasil bersih rata-rata entry yang dipilih bila ditahan --jam jam (SL rencana / 4% dihitung lebih dulu, konservatif)
  exit   : rugi yang DIHINDARI = -(hasil posisi bila tetap ditahan --jam jam); positif = exit tepat
  json_ok: persen siklus dengan jawaban yang bisa dipakai
Keputusan baru bernilai setelah --jam jam berlalu.
"""
from __future__ import annotations

import argparse
import json
import statistics as st
import sys
import time
from collections import defaultdict
from pathlib import Path

AKAR = Path(__file__).resolve().parents[1]
BIAYA = 0.2


def _jsonl(p: Path) -> list[dict]:
    try:
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    except OSError:
        return []


def _run_terdekat(runs: list[dict], ts: float) -> dict:
    best, jarak = {}, 600.0
    for r in runs:
        d = abs(float(r.get("ts") or 0) - ts)
        if d < jarak:
            best, jarak = r, d
    return best


def _peta(x) -> dict:
    if isinstance(x, dict):
        return x
    try:
        import ast
        return ast.literal_eval(x) if isinstance(x, str) else {}
    except Exception:                                              # noqa: BLE001
        return {}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--jam", type=int, default=24)
    a = ap.parse_args()
    B = _jsonl(AKAR / "data/brain/ketua_bayangan.jsonl")
    if not B:
        print("belum ada data bayangan Ketua")
        return
    runs = _jsonl(AKAR / "data/brain/v2_runs.jsonl")
    trades = _jsonl(AKAR / "data/trades.jsonl")
    import ccxt
    ex = ccxt.binance({"enableRateLimit": True})
    cache: dict = {}

    def candle(pair: str, ts: float):
        k = (pair, int(ts // 3600))
        if k not in cache:
            try:
                cache[k] = ex.fetch_ohlcv(pair, "1h", since=int(ts * 1000), limit=a.jam + 1)
            except Exception:                                      # noqa: BLE001
                cache[k] = []
        return cache[k]

    def hasil(pair: str, ts: float, short: bool, sl: float) -> float | None:
        c = candle(pair, ts)
        if len(c) < a.jam:
            return None
        e = c[0][1]
        for k in c[:a.jam]:
            buruk = (k[2] / e - 1) if short else (1 - k[3] / e)
            if buruk >= sl:
                return -sl * 100
        akhir = c[a.jam - 1][4]
        return ((e - akhir) / e if short else (akhir - e) / e) * 100

    def arah_posisi(pair: str, ts: float) -> bool:
        for t in trades:
            if t.get("pair") == pair and float(t.get("opened_at") or 0) <= ts <= float(t.get("closed_at") or 9e12):
                return str(t.get("direction") or "long") == "short"
        return False

    skor = defaultdict(lambda: {"siklus": 0, "ok": 0, "entry": [], "exit": []})
    batas = time.time() - a.jam * 3600
    for b in B:
        if float(b["ts"]) > batas:
            continue
        run = _run_terdekat(runs, float(b["ts"]))
        sh = set(run.get("arah_short") or [])
        biaya = _peta(run.get("biaya"))
        semua = {"KETUA ASLI: " + str(b.get("ketua")): b.get("ketua_keputusan") or {}, **(b.get("calon") or {})}
        for nama, k in semua.items():
            s = skor[nama]
            s["siklus"] += 1
            if not k.get("ok"):
                continue
            s["ok"] += 1
            for e in k.get("entries") or []:
                p = e["pair"]
                sl = float((biaya.get(p) or {}).get("sl_pct") or 4.0) / 100
                r = hasil(p, float(b["ts"]), p in sh, sl)
                if r is not None:
                    s["entry"].append(r - BIAYA)
            for x in k.get("exits") or []:
                p = x["pair"]
                r = hasil(p, float(b["ts"]), arah_posisi(p, float(b["ts"])), 1.0)
                if r is not None:
                    s["exit"].append(-r)
    print(f"{len(B)} siklus terekam; dinilai yang sudah lewat {a.jam} jam\n")
    print(f"{'model':48} {'siklus':>6} {'json_ok':>7} {'entry n':>7} {'entry rata':>10} {'menang':>6} {'exit n':>6} {'dihindari':>9}")
    for nama, s in sorted(skor.items(), key=lambda kv: -(st.mean(kv[1]["entry"]) if kv[1]["entry"] else -99)):
        en, xn = s["entry"], s["exit"]
        print(f"{nama[:48]:48} {s['siklus']:6} {s['ok'] / max(1, s['siklus']) * 100:6.0f}% {len(en):7} "
              f"{(f'{st.mean(en):+.2f}%' if en else '-'):>10} {(f'{sum(1 for x in en if x > 0) / len(en) * 100:.0f}%' if en else '-'):>6} "
              f"{len(xn):6} {(f'{st.mean(xn):+.2f}%' if xn else '-'):>9}")


if __name__ == "__main__":
    sys.path.insert(0, str(AKAR))
    main()
