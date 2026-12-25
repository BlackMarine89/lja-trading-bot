#!/usr/bin/env python3
"""Laporan keputusan berjenjang: apa yang AKAN diputuskan tim/Python tanpa Ketua, dibandingkan dengan keputusan Ketua dan hasil harga ke depan.

    python scripts/tier_laporan.py [--hari 3]

Baca-saja. Sumber: data/analytics/tier_shadow.jsonl, data/brain/v2_runs.jsonl, data/brain/v2_labels.json.
"""
from __future__ import annotations

import argparse
import json
import statistics as st
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

R = Path(__file__).resolve().parents[1]


def _jl(p):
    out = []
    try:
        for ln in Path(p).read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                out.append(json.loads(ln))
            except json.JSONDecodeError:
                pass
    except OSError:
        pass
    return out


def _rata(v):
    return (round(st.mean(v), 2), len(v)) if v else (None, 0)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hari", type=float, default=3.0)
    a = ap.parse_args()
    t0 = time.time() - a.hari * 86400
    sh = [r for r in _jl(R / "data/analytics/tier_shadow.jsonl") if r.get("ts", 0) >= t0]
    runs = [r for r in _jl(R / "data/brain/v2_runs.jsonl") if r.get("ts", 0) >= t0]
    try:
        labels = json.loads((R / "data/brain/v2_labels.json").read_text(encoding="utf-8"))
    except Exception:                                                  # noqa: BLE001
        labels = {}
    print(f"== Keputusan berjenjang — {a.hari:g} hari terakhir ==")
    print(f"siklus tercatat: {len(sh)}  (hold {sum(1 for r in sh if r['jalur'] == 'hold')}, entry {sum(1 for r in sh if r['jalur'] == 'entry')})")
    for j in ("hold", "entry"):
        x = [r for r in sh if r["jalur"] == j]
        if x:
            n_b = sum(1 for r in x if r.get("butuh_ketua_penuh"))
            print(f"  {j}: Ketua tetap dibutuhkan di {n_b}/{len(x)} siklus ({100 * n_b / len(x):.0f}%) -> panggilan Ketua yang bisa dihemat: {len(x) - n_b}")
    tiers = Counter()
    for r in sh:
        for v in list(r.get("posisi", {}).values()) + list(r.get("entry", {}).values()):
            tiers[v["tier"]] += 1
    print("sebaran tingkat:", dict(tiers))
    div = [d for r in sh for d in r.get("divergensi", [])]
    print(f"divergensi (Ketua berbeda dari tim): {len(div)}")
    for d in div[:15]:
        print("   -", d)
    # hasil harga ke depan per tingkat
    grp = defaultdict(lambda: defaultdict(list))
    for r in runs:
        tier = r.get("tier") or {}
        ts = f"{r['ts']:.0f}"
        for pair, t in (tier.get("entry") or {}).items():
            lb = labels.get(f"{ts}|{pair}") or {}
            for h in ("f4", "f24"):
                if lb.get(h) is not None:
                    grp[("entry", t)][h].append(lb[h])
        for pair, t in (tier.get("posisi") or {}).items():
            lb = labels.get(f"{ts}|P:{pair}") or {}
            for h in ("f4", "f24"):
                if lb.get(h) is not None:
                    grp[("posisi", t)][h].append(lb[h])
    print("hasil harga ke depan per tingkat (rata-rata %, n):")
    for (jenis, t), d in sorted(grp.items()):
        print(f"   {jenis:7s} {t:13s} f4={_rata(d['f4'])}  f24={_rata(d['f24'])}")
    # kecocokan panel posisi lokal (PC Lucky, bayangan) dengan panel cloud
    n = ok_ = 0
    for r in runs:
        pl, ph = r.get("posisi_lokal") or {}, r.get("posisi_hint") or {}
        for pair, hint in pl.items():
            toks = [str(h).split(":", 1)[-1].strip().split(" ")[0].upper() for h in (ph.get(pair) or {}).get("hint", [])]
            if toks:
                n += 1
                ok_ += 1 if (hint.startswith("EXIT")) == any(t.startswith("EXIT") for t in toks) else 0
    print(f"panel posisi lokal vs cloud: {n} perbandingan, sepakat {ok_}" + (f" ({100 * ok_ / n:.0f}%)" if n else ""))
    print("\nCatatan: entry/tim_skip dengan f4 rata-rata NEGATIF berarti tim benar menolak; posisi/tim_hold dengan f4 negatif berarti HOLD terlalu lama.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
