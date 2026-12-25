"""Riset keunggulan OFFLINE (1 Nov 2026, Pemilik: "lakukan sesuai rekomendasi kamu" -> langkah 3 & 4 rencana kelanjutan).

Tidak menyentuh bot live. Pertanyaan:
  H1 (sinyal dibaca terbalik): apakah arah pilihan bot / kandidat bayangan punya nilai prediksi — searah ATAU berlawanan —
     bila exit-nya simetris dan netral (bukan exit bot yang asimetris)?
  H2 (biaya): seberapa besar hasil berubah bila biaya putaran turun dari 0,21% (taker + slip) ke 0,10% (entry maker).

Sinyal:  (a) trade live sejak titik nol 22 Okt (data/trades.jsonl), (b) kandidat bayangan berlabel exit nyata
         (data/brain/bayangan_exit_nyata.jsonl), (c) kontrol: waktu & pair yang sama dengan arah acak.
Harga:   candle 1h Binance di SSD (core.historis.unduh.baca). Entry = open candle SETELAH sinyal (tanpa intip masa depan).
Exit:    braket simetris TP = SL = x% (x = 1, 2, 3), tahan maks 24 jam; bila TP & SL tersentuh di candle yang sama -> SL (konservatif,
         berlaku sama untuk searah maupun terbalik). Juga return polos pada horizon 4/12/24 jam.

KRITERIA (ditulis sebelum dijalankan): sebuah varian "layak diuji maju di paper" hanya bila pada set (b) rata bersih @0,21% > 0,

    .venv/bin/python scripts/riset_edge.py
"""
from __future__ import annotations

import json
import random
import sys
import time
from bisect import bisect_right
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from core.historis.unduh import baca  # noqa: E402

T0 = time.mktime(time.strptime("2026-10-22 10:19", "%Y-%m-%d %H:%M"))
BIAYA = (0.21, 0.10)
BRAKET = (1.0, 2.0, 3.0)
HORIZON = (4, 12, 24)
_CANDLE: dict[str, tuple[list, list]] = {}


def candle(sym: str):
    if sym not in _CANDLE:
        rows = baca(sym, "1h")
        _CANDLE[sym] = ([r[0] for r in rows], rows)
    return _CANDLE[sym]


def sinyal() -> dict[str, list[tuple[str, float, str]]]:
    out: dict[str, list] = {"live": [], "bayangan": []}
    for ln in open(REPO / "data" / "trades.jsonl", encoding="utf-8"):
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if (d.get("trading_mode") == "live" and d.get("closed_at") and d.get("trade_outcome_class") != "system_failure"
                and float(d.get("opened_at") or 0) >= T0):
            out["live"].append((str(d["pair"]).replace("/", ""), float(d["opened_at"]), str(d.get("direction") or "long")))
    for ln in open(REPO / "data" / "brain" / "bayangan_exit_nyata.jsonl", encoding="utf-8"):
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if d.get("arah") in ("long", "short"):
            out["bayangan"].append((str(d["pair"]).replace("/", ""), float(d["ts"]), d["arah"]))
    rnd = random.Random(7)
    out["acak"] = [(p, t, rnd.choice(("long", "short"))) for p, t, _ in out["bayangan"]]
    return out


def jalur(sym: str, ts: float, jam: int = 24):
    """(entry, [(high, low, close)...]) mulai candle setelah sinyal; None bila data kurang."""
    tss, rows = candle(sym)
    i = bisect_right(tss, ts)                       # candle pertama yang BUKA setelah sinyal
    if not rows or i + jam > len(rows):
        return None
    return rows[i][1], [(r[2], r[3], r[4]) for r in rows[i:i + jam]]


def braket(entry: float, bar: list, arah: int, x: float) -> float:
    tp, sl = x / 100, -x / 100
    for h, l, _ in bar:
        lo = (l / entry - 1) * arah if arah > 0 else (h / entry - 1) * arah
        hi = (h / entry - 1) * arah if arah > 0 else (l / entry - 1) * arah
        if lo <= sl:
            return sl * 100
        if hi >= tp:
            return tp * 100
    return (bar[-1][2] / entry - 1) * arah * 100


def ringkas(hasil: list[tuple[float, float]], biaya: float) -> dict:
    """hasil = [(ts, gross%)]."""
    if not hasil:
        return {"n": 0}
    net = [(t, g - biaya) for t, g in hasil]
    per_hari = defaultdict(list)
    for t, v in net:
        per_hari[int(t // 86400)].append(v)
    hari = list(per_hari.values())
    rnd = random.Random(1)
    boot = []
    for _ in range(2000):
        s = [v for _ in hari for v in rnd.choice(hari)]
        boot.append(sum(s) / len(s))
    boot.sort()
    net.sort()
    tengah = len(net) // 2
    p1 = [v for _, v in net[:tengah]]
    p2 = [v for _, v in net[tengah:]]
    vals = [v for _, v in net]
    return {"n": len(vals), "rata": round(sum(vals) / len(vals), 3), "ci95": (round(boot[50], 3), round(boot[1949], 3)),
            "menang": round(100 * sum(v > 0 for v in vals) / len(vals)), "paruh": (round(sum(p1) / len(p1), 3), round(sum(p2) / len(p2), 3))}


def main() -> None:
    S = sinyal()
    laporan = {"dibuat": time.strftime("%Y-%m-%d %H:%M"), "set": {}}
    for nama, daftar in S.items():
        hasil = defaultdict(list)                   # kunci varian -> [(ts, gross)]
        lewat = 0
        for sym, ts, a in daftar:
            j = jalur(sym, ts)
            if j is None:
                lewat += 1
                continue
            entry, bar = j
            for mode, tanda in (("ikut", 1), ("balik", -1)):
                arah = (1 if a == "long" else -1) * tanda
                for x in BRAKET:
                    hasil[f"{mode}|braket{x:g}%"].append((ts, braket(entry, bar, arah, x)))
                for hz in HORIZON:
                    hasil[f"{mode}|tahan{hz}j"].append((ts, (bar[hz - 1][2] / entry - 1) * arah * 100))
        laporan["set"][nama] = {"n_sinyal": len(daftar), "tanpa_data": lewat,
                                "varian": {k: {f"biaya{b}": ringkas(v, b) for b in BIAYA} | {"kotor": ringkas(v, 0.0)} for k, v in sorted(hasil.items())}}
    out = REPO / "data" / "analytics" / "riset_edge.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(laporan, indent=1), encoding="utf-8")
    for nama, s in laporan["set"].items():
        print(f"\n== {nama}: {s['n_sinyal']} sinyal, {s['tanpa_data']} tanpa data")
        print(f"{'varian':22s} {'kotor':>7s} | {'@0.21 rata':>10s} {'CI95':>18s} {'menang':>6s} {'paruh':>16s} | {'@0.10':>7s}")
        for k, v in s["varian"].items():
            a, b, g = v["biaya0.21"], v["biaya0.1"], v["kotor"]
            print(f"{k:22s} {g['rata']:+7.3f} | {a['rata']:+10.3f} {str(a['ci95']):>18s} {a['menang']:5d}% {str(a['paruh']):>16s} | {b['rata']:+7.3f}  n={a['n']}")
    print(f"\n-> {out}")


if __name__ == "__main__":
    main()
