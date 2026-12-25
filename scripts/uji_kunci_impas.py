"""Uji kunci impas lebih awal (30 Okt 2026, audit vs bot cermin): sampel kandidat bayangan disimulasikan ulang dengan aturan exit NYATA
(label_exit_nyata.simulasi: SL, lantai trailing, pembatal tesis, batas waktu, biaya) — sekali dengan lantai sekarang, lalu dengan varian
"begitu puncak >= P%, lantai minimal K%". Tidak mengubah setelan apa pun.  python scripts/uji_kunci_impas.py [hari]
"""
import json
import os
import statistics as st
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(".env", override=True)
import execution  # noqa: E402
from core.brain import label_exit_nyata as ln, v2_bayangan as vb  # noqa: E402
from core.brain.v2_autopsi import ambil_candle  # noqa: E402

HARI = float(sys.argv[1]) if len(sys.argv) > 1 else 14.0
CACHE = Path(os.environ.get("UJI_CACHE", "/tmp/uji_kunci_impas_candle.json"))
ASLI = execution.lantai_trailing
VARIAN = {"sekarang": None, "P0,3->K0": (0.3, 0.0), "P0,5->K0": (0.5, 0.0), "P0,5->K0,25": (0.5, 0.25), "P0,7->K0,25": (0.7, 0.25), "P0,3->K0,15": (0.3, 0.15)}


def lantai(p1, k1):
    def f(peak, entry, tp, gaya, arah="long"):
        b = ASLI(peak, entry, tp, gaya, arah)
        if peak >= p1 / 100.0:
            return max(b, k1 / 100.0) if b is not None else k1 / 100.0
        return b
    return f


sampel = [x for x in vb.hasil(HARI) if x.get("fitur")]
biaya = vb.biaya_putaran()
cache = json.loads(CACHE.read_text()) if CACHE.is_file() else {}
per_pair = {}
for x in sampel:
    per_pair.setdefault(str(x["pair"]), []).append(x)
for i, (pair, L) in enumerate(per_pair.items()):
    if pair in cache:
        continue
    t0 = min(float(x["ts"]) for x in L) - 42 * 3600
    t1 = min(time.time(), max(float(x["ts"]) + vb._hz(x) for x in L) + 900)
    cache[pair] = ambil_candle(pair, t0, t1)
    if i % 20 == 0:
        CACHE.write_text(json.dumps(cache))
CACHE.write_text(json.dumps(cache))
hasil = {}
for nama, v in VARIAN.items():
    execution.lantai_trailing = ASLI if v is None else lantai(*v)
    rows = []
    for pair, L in per_pair.items():
        c = cache.get(pair) or []
        if not c:
            continue
        for x in L:
            f = x.get("fitur") or {}
            sl = float(f.get("sl_pct") or x.get("sl_pct") or 4.0)
            tp = float(f.get("target_pct") or x.get("target_pct") or 2 * sl)
            h = ln.simulasi(c, float(x["ts"]), str(x.get("arah")) == "short", sl, tp, vb._hz(x), biaya)
            if h:
                rows.append({"ts": float(x["ts"]), "arah": x.get("arah"), "lolos": bool(x.get("lolos")), "net": h["gross"] - biaya, "exit": h["exit"]})
    hasil[nama] = rows
execution.lantai_trailing = ASLI


def ring(r):
    if not r:
        return "n=0"
    v = [x["net"] for x in r]
    return f"n={len(v):5d} rata {st.mean(v):+.3f}% menang {100 * sum(a > 0 for a in v) / len(v):4.1f}%"


base = {(x["ts"], x["arah"]): x["net"] for x in hasil["sekarang"]}
print(f"sampel {len(sampel)} (14 hari, bersama), biaya putaran {biaya}%")
for nama, r in hasil.items():
    r.sort(key=lambda x: x["ts"])
    h = len(r) // 2
    d = [x["net"] - base.get((x["ts"], x["arah"]), x["net"]) for x in r]
    d1 = [x["net"] - base.get((x["ts"], x["arah"]), x["net"]) for x in r[:h]]
    d2 = [x["net"] - base.get((x["ts"], x["arah"]), x["net"]) for x in r[h:]]
    print(f"{nama:12s} semua {ring(r)} | lolos {ring([x for x in r if x['lolos']])} | long {ring([x for x in r if x['arah'] == 'long'])} | "
          f"short {ring([x for x in r if x['arah'] == 'short'])} | selisih vs sekarang {st.mean(d):+.3f} (paruh {st.mean(d1):+.3f}/{st.mean(d2):+.3f})")
