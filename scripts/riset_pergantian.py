"""Uji offline: apakah trade belajar sebaiknya mengikuti pergantian arah? (5 Nov 2026, Pemilik: "lakukan sesuai rekomendasi").

Tidak menyentuh bot. Pergantian arah di-replay per kandidat TANPA intip masa depan: pada waktu t hanya dipakai label yang exit-nya sudah
selesai (ts + jam*3600 <= t) dan entry-nya dalam 24 jam terakhir; ambang sama dengan core/brain/pergantian_arah.py. Label: exit nyata, biaya 0,21%.

KRITERIA (ditulis sebelum dijalankan):
  A. "Larang melawan arah pergantian" dipasang bila: n searah & n lawan >= 100, >= 5 hari aktif, selisih rata (searah - lawan) >= +0,20 poin,
     batas bawah CI90 bootstrap per HARI > 0, dan selisih > 0 di kedua paruh waktu.
  B. "Skenario tren searah melewati saringan terburuk" dipasang bila: *_LANJUT searah n >= 50, rata bersih > 0, batas bawah CI90 > -0,10,
     dan rata > 0 di kedua paruh waktu. A dan B diputus terpisah.

    .venv/bin/python scripts/riset_pergantian.py
"""
from __future__ import annotations

import bisect
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(REPO / ".env")
from core.brain import ingatan_bersama as ib, label_exit_nyata as lxn, v2_bayangan as vb  # noqa: E402

BIAYA, JAM, MIN_N, MIN_RATA, SELISIH = 0.21, 24, 40, 0.1, 0.3
LANJUT = {"long": "LONG_LANJUT", "short": "SHORT_LANJUT"}
BALIK = {"long": "SHORT_BALIK", "short": "LONG_PANTUL"}


def muat_label() -> list[dict]:
    baris = {}
    for d in ib.baris(lxn.OUT.name):
        baris[ib.kunci(d)] = d
    for x in lxn.OUT.read_text(encoding="utf-8").splitlines():
        try:
            d = json.loads(x)
            baris[ib.kunci(d)] = d
        except ValueError:
            continue
    return [d for d in baris.values() if d.get("arah") in ("long", "short") and d.get("gross") is not None and d.get("ts")]


class Replay:
    def __init__(self, label: list[dict]):
        self.p = sorted((float(d["ts"]) + 3600 * float(d.get("jam") or 0), float(d["ts"]), d["arah"], float(d["gross"]) - BIAYA) for d in label)
        self.selesai = [x[0] for x in self.p]

    def arah(self, t: float) -> str | None:
        acc = {"long": [], "short": []}
        for s, ts, a, net in self.p[:bisect.bisect_right(self.selesai, t)][-6000:]:
            if ts >= t - JAM * 3600:
                acc[a].append(net)
        m = {a: (sum(v) / len(v) if v else 0.0) for a, v in acc.items()}
        for a, b in (("long", "short"), ("short", "long")):
            if len(acc[a]) < MIN_N or m[a] < MIN_RATA:
                continue
            if (len(acc[b]) >= 15 and m[a] - m[b] >= SELISIH) or (len(acc[b]) < 15 and m[b] <= 0):
                return a
        return None


def ci_hari(h: list[tuple[float, float]], b: int = 2000) -> tuple[float, float]:
    per = defaultdict(list)
    for t, v in h:
        per[int(t // 86400)].append(v)
    H = list(per.values())
    r, out = random.Random(3), []
    for _ in range(b):
        s = [v for _ in H for v in r.choice(H)]
        out.append(sum(s) / len(s))
    out.sort()
    return out[int(0.05 * b)], out[int(0.95 * b) - 1]


def rata(h) -> float:
    return sum(v for _, v in h) / len(h) if h else float("nan")


def ci_selisih(a, b, n: int = 2000) -> tuple[float, float]:
    pa, pb = defaultdict(list), defaultdict(list)
    for t, v in a:
        pa[int(t // 86400)].append(v)
    for t, v in b:
        pb[int(t // 86400)].append(v)
    hari = sorted(set(pa) | set(pb))
    r, out = random.Random(5), []
    for _ in range(n):
        s = [r.choice(hari) for _ in hari]
        xa = [v for d in s for v in pa.get(d, [])]
        xb = [v for d in s for v in pb.get(d, [])]
        if xa and xb:
            out.append(sum(xa) / len(xa) - sum(xb) / len(xb))
    out.sort()
    return out[int(0.05 * len(out))], out[int(0.95 * len(out)) - 1]


def main() -> None:
    label = muat_label()
    rp = Replay(label)
    sampel = lxn.sampel(365)
    print(f"label {len(label)} | sampel berfitur {len(sampel)}")
    grup = defaultdict(list)
    aktif_hari, tanpa = Counter(), 0
    for s in sorted(sampel, key=lambda x: float(x["ts"])):
        t = float(s["ts"])
        arah = str(s.get("arah") or (s.get("fitur") or {}).get("arah") or "long")
        d = rp.arah(t)
        if d is None:
            tanpa += 1
            grup["tanpa_pergantian|" + arah].append((t, float(s["net"])))
            continue
        aktif_hari[(int(t // 86400), d)] += 1
        sk = str((s.get("fitur") or {}).get("skenario") or "")
        k = "searah" if arah == d else "lawan"
        grup[k].append((t, float(s["net"])))
        grup[f"{k}|{d}"].append((t, float(s["net"])))
        grup[f"skenario|{d}|{sk}"].append((t, float(s["net"])))
        if sk == LANJUT[d]:
            grup["lanjut_searah"].append((t, float(s["net"])))
    print("kandidat tanpa pergantian", tanpa, "| hari aktif", len({h for h, _ in aktif_hari}), "|", Counter(d for _, d in aktif_hari))
    for k in sorted(grup):
        v = grup[k]
        lo, hi = ci_hari(v) if len({int(t // 86400) for t, _ in v}) > 1 else (float("nan"),) * 2
        print(f"{k:34s} n={len(v):5d} rata {rata(v):+.3f} menang {100 * sum(x > 0 for _, x in v) / len(v):3.0f}% CI90 {lo:+.3f}..{hi:+.3f} hari={len({int(t // 86400) for t, _ in v})}")
    S, L = grup["searah"], grup["lawan"]
    if S and L:
        tengah = sorted(t for t, _ in S + L)[len(S + L) // 2]
        sel = rata(S) - rata(L)
        lo, hi = ci_selisih(S, L)
        p1 = rata([x for x in S if x[0] < tengah]) - rata([x for x in L if x[0] < tengah])
        p2 = rata([x for x in S if x[0] >= tengah]) - rata([x for x in L if x[0] >= tengah])
        A = len(S) >= 100 and len(L) >= 100 and len({h for h, _ in aktif_hari}) >= 5 and sel >= 0.20 and lo > 0 and p1 > 0 and p2 > 0
        print(f"\nA selisih {sel:+.3f} CI90 {lo:+.3f}..{hi:+.3f} paruh {p1:+.3f}/{p2:+.3f} -> {'LOLOS' if A else 'TIDAK LOLOS'}")
    T = grup["lanjut_searah"]
    if T:
        tengah = sorted(t for t, _ in T)[len(T) // 2]
        lo, hi = ci_hari(T)
        p1, p2 = rata([x for x in T if x[0] < tengah]), rata([x for x in T if x[0] >= tengah])
        B = len(T) >= 50 and rata(T) > 0 and lo > -0.10 and p1 > 0 and p2 > 0
        print(f"B lanjut searah n={len(T)} rata {rata(T):+.3f} CI90 {lo:+.3f}..{hi:+.3f} paruh {p1:+.3f}/{p2:+.3f} -> {'LOLOS' if B else 'TIDAK LOLOS'}")


if __name__ == "__main__":
    main()
