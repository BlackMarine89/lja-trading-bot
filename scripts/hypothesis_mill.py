#!/usr/bin/env python3
"""
PABRIK HIPOTESIS (2026-08-22) — pencarian edge sistematis, bukan tebak satu-satu.

Latar: dua bulan kami menguji hipotesis satu per satu (golden cross, final_edge,
short) — semuanya gugur, tiap uji makan berhari-hari. Skrip ini mengenumerasi
RATUSAN aturan sekaligus, menguji tiap aturan dengan disiplin yang sama, lalu
hanya melaporkan yang lolos SEMUA syarat.

Substrat data: data/analytics/missed_edge.jsonl — tiap baris berisi fitur saat
keputusan + jalur harga forward (px0/high_px/low_px dalam horizon_s), jadi hasil
tiap aturan bisa disimulasikan dengan bracket order + fee.

DISIPLIN YANG DITEGAKKAN (semua wajib lolos):
  1. Split waktu train/test — aturan dirancang di train, dinilai di test
  2. Ekspektansi POSITIF di train DAN test (bukan salah satu)
  3. Sampel cukup di kedua sisi
  4. Stabil: mayoritas minggu positif (bukan ditarik satu outlier)
  5. Mengalahkan baseline (semua kandidat) di test
  6. Lolos koreksi multiple-comparison (Benjamini-Hochberg FDR)

Poin 6 krusial: menguji 500 aturan acak pada data acak akan menghasilkan ~25
"pemenang" pada p<0,05 murni karena kebetulan. Tanpa koreksi, pabrik ini justru
mesin penghasil ilusi.

    python3 scripts/hypothesis_mill.py
    python3 scripts/hypothesis_mill.py --side short --min-n 300
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
from collections import defaultdict
from datetime import datetime
from typing import Callable

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(REPO, "data", "analytics", "missed_edge.jsonl")
FEE = 0.002

# bracket (stop, target) yang diuji — tiap aturan dinilai di semua bracket
BRACKETS = ((0.015, 0.02), (0.02, 0.03), (0.03, 0.04), (0.03, 0.06))


# ── data ─────────────────────────────────────────────────────────────────────

def load(since: str | None) -> list[dict]:
    cut = datetime.fromisoformat(since).timestamp() if since else 0
    out = []
    with open(DATA) as fh:
        for line in fh:
            try:
                d = json.loads(line)
            except Exception:
                continue
            if d.get("timestamp", 0) < cut:
                continue
            if not all(d.get(k) for k in ("px0", "high_px", "low_px")):
                continue
            out.append(d)
    out.sort(key=lambda x: x["timestamp"])
    return out


def bracket_return(r: dict, stop: float, tgt: float, side: str) -> float:
    """Net setelah fee. Pesimis: bila stop & target sama-sama tersentuh -> stop."""
    px0 = float(r["px0"])
    hi = float(r["high_px"])
    lo = float(r["low_px"])
    if side == "long":
        hs, ht = lo <= px0 * (1 - stop), hi >= px0 * (1 + tgt)
    else:
        hs, ht = hi >= px0 * (1 + stop), lo <= px0 * (1 - tgt)
    if hs:
        return -stop - FEE
    if ht:
        return tgt - FEE
    return -FEE


# ── enumerasi hipotesis ──────────────────────────────────────────────────────

# ⚠️ HANYA fitur yang DIKETAHUI SAAT KEPUTUSAN boleh dipakai.
# Field berikut dihitung DARI jalur harga setelah entry — memakainya sebagai
# fitur = kebocoran target (look-ahead). Ini bukan teori: percobaan pertama
# 2026-08-22 memakai `mfe_frac` dan SEMUA "pemenang" mengandungnya dengan
# test +1,3% — ilusi sempurna. `missed_score` & `would_have_rallied` sama:
# keduanya diturunkan dari hasil, bukan kondisi saat entry.
LEAKED = ("mfe_frac", "would_have_rallied", "missed_score", "high_px", "low_px",
          "evaluated_at")


def rules_from_spec(path: str) -> list[tuple[str, Callable[[dict], bool]]]:
    """
    Bangun SATU aturan dari spesifikasi deklaratif usulan luar.

    Spesifikasi tidak pernah berisi kode — hanya nama fitur, operator, dan
    ambang. Validasi diulang di sini (bukan hanya di pengirim) supaya skrip
    ini tetap aman dipanggil langsung dari CLI oleh siapa pun.
    """
    allowed = ("final_edge", "predictive_confidence", "structure_penalty",
               "expansion_state", "veto_reason", "horizon_s")
    ops = {
        ">=": lambda a, b: a >= b, ">": lambda a, b: a > b,
        "<=": lambda a, b: a <= b, "<": lambda a, b: a < b,
        "==": lambda a, b: a == b,
    }
    doc = json.load(open(path))
    spec = doc.get("spec") if isinstance(doc, dict) and "spec" in doc else doc
    conds = spec.get("conditions") or []
    if not conds:
        raise SystemExit("spec tidak punya conditions")

    tests: list[Callable[[dict], bool]] = []
    labels: list[str] = []
    for c in conds:
        feat, op, val = c.get("feature"), c.get("op"), c.get("value")
        if feat in LEAKED:
            raise SystemExit(f"DITOLAK: '{feat}' kebocoran target (turunan harga pasca-entry)")
        if feat not in allowed:
            raise SystemExit(f"DITOLAK: fitur '{feat}' di luar daftar putih {allowed}")
        if op not in ops:
            raise SystemExit(f"DITOLAK: operator '{op}' tidak diizinkan")
        fn = ops[op]

        def _t(r: dict, f=feat, o=fn, v=val) -> bool:
            x = r.get(f)
            if isinstance(v, (int, float)):
                return isinstance(x, (int, float)) and o(float(x), float(v))
            return o(str(x), str(v))

        tests.append(_t)
        labels.append(f"{feat}{op}{val}")

    name = str(spec.get("name") or " & ".join(labels))[:80]
    return [(f"{name} [{' & '.join(labels)}]",
             lambda r, ts=tuple(tests): all(t(r) for t in ts))]


def build_rules(rows: list[dict]) -> list[tuple[str, Callable[[dict], bool]]]:
    """Ambang numerik pada persentil + kategori + kombinasi 2-arah."""
    rules: list[tuple[str, Callable[[dict], bool]]] = []
    numeric = ("final_edge", "predictive_confidence", "structure_penalty")
    assert not (set(numeric) & set(LEAKED)), "fitur bocor masuk daftar numerik"
    for feat in numeric:
        vals = sorted(float(r[feat]) for r in rows if isinstance(r.get(feat), (int, float)))
        if len(vals) < 200:
            continue
        for q in (10, 20, 30, 40, 50, 60, 70, 80, 90):
            thr = vals[int(len(vals) * q / 100)]
            rules.append((f"{feat}>=p{q}({thr:.4g})",
                          lambda r, f=feat, t=thr: isinstance(r.get(f), (int, float)) and r[f] >= t))
            rules.append((f"{feat}<p{q}({thr:.4g})",
                          lambda r, f=feat, t=thr: isinstance(r.get(f), (int, float)) and r[f] < t))
    for feat in ("expansion_state", "veto_reason", "horizon_s"):
        assert feat not in LEAKED
        vals = {r.get(feat) for r in rows if r.get(feat) not in (None, "")}
        if len(vals) > 12:
            continue
        for v in vals:
            rules.append((f"{feat}={v}", lambda r, f=feat, x=v: r.get(f) == x))
    for lo, hi in ((0, 6), (6, 12), (12, 18), (18, 24)):
        rules.append((f"jam{lo}-{hi}",
                      lambda r, a=lo, b=hi: a <= datetime.fromtimestamp(r["timestamp"]).hour < b))

    # kombinasi 2-arah dari aturan tunggal yang cukup selektif (hindari ledakan)
    singles = [(n, f) for n, f in rules if 0.05 <= sum(1 for r in rows if f(r)) / len(rows) <= 0.6]
    combos: list[tuple[str, Callable[[dict], bool]]] = []
    for i in range(len(singles)):
        for j in range(i + 1, len(singles)):
            n1, f1 = singles[i]
            n2, f2 = singles[j]
            if n1.split(">=")[0].split("<")[0].split("=")[0] == n2.split(">=")[0].split("<")[0].split("=")[0]:
                continue                      # jangan gabungkan fitur yang sama
            combos.append((f"{n1} & {n2}", lambda r, a=f1, b=f2: a(r) and b(r)))
    return rules + combos


# ── statistik ────────────────────────────────────────────────────────────────

def t_stat(xs: list[float]) -> float:
    if len(xs) < 3:
        return 0.0
    sd = statistics.stdev(xs)
    return 0.0 if sd == 0 else statistics.mean(xs) / (sd / math.sqrt(len(xs)))


def p_one_sided(t: float, n: int) -> float:
    """Aproksimasi normal — cukup untuk penyaringan (n besar)."""
    if n < 3:
        return 1.0
    return 0.5 * math.erfc(t / math.sqrt(2))


def benjamini_hochberg(pvals: list[float], q: float) -> float:
    """Ambang p tertinggi yang lolos FDR q. 0 = tak ada yang lolos."""
    if not pvals:
        return 0.0
    m = len(pvals)
    thr = 0.0
    for i, p in enumerate(sorted(pvals), start=1):
        if p <= q * i / m:
            thr = p
    return thr


# ── mesin ────────────────────────────────────────────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--side", choices=("long", "short", "both"), default="both")
    ap.add_argument("--min-n", type=int, default=200, help="sampel minimum di train & test")
    ap.add_argument("--fdr", type=float, default=0.10, help="target false discovery rate")
    ap.add_argument("--since", default="2026-07-01")
    ap.add_argument("--top", type=int, default=15)
    # Pemisah regime: data sebelum tanggal ini = pasar turun, sesudah = pasar naik.
    # Wajib ada karena dataset 99% bear -> aturan short APA PUN akan tampak menang
    # (baseline short saja sudah +0,166%). Tanpa ini pabrik jadi mesin beta.
    ap.add_argument("--regime-split", default="2026-08-19",
                    help="tanggal pergantian regime pasar (bear -> bull)")
    # Usulan dari luar (mis. Hermes lewat dashboard/hermes_hypothesis.py).
    # Spesifikasinya DEKLARATIF — fitur & operator sudah divalidasi terhadap
    # daftar putih di pengirim; di sini divalidasi ULANG supaya skrip ini tetap
    # aman dipanggil langsung dari CLI.
    ap.add_argument("--rules-file", default="",
                    help="JSON berisi spec hipotesis usulan (bukan kode)")
    args = ap.parse_args()

    rows = load(args.since)
    if len(rows) < 1000:
        print(f"data terlalu sedikit: {len(rows)} baris")
        return 1
    split = int(len(rows) * 0.7)
    train, test = rows[:split], rows[split:]
    print("=" * 74)
    print("  PABRIK HIPOTESIS")
    print("=" * 74)
    print(f"data   : {len(rows)} baris  ({datetime.fromtimestamp(rows[0]['timestamp']):%d/%m} "
          f"-> {datetime.fromtimestamp(rows[-1]['timestamp']):%d/%m})")
    print(f"split  : train {len(train)} / test {len(test)}   fee {FEE*100:.1f}%/trade")

    rules = rules_from_spec(args.rules_file) if args.rules_file else build_rules(rows)
    if args.rules_file:
        print(f"sumber : usulan eksternal ({os.path.basename(args.rules_file)})")
    sides = ("long", "short") if args.side == "both" else (args.side,)
    print(f"hipotesis: {len(rules)} aturan x {len(BRACKETS)} bracket x {len(sides)} sisi "
          f"= {len(rules)*len(BRACKETS)*len(sides):,} uji\n")

    # pra-hitung return per baris per (bracket, sisi) — hipotesis tinggal masking
    ret_cache: dict[tuple, list[float]] = {}
    for side in sides:
        for br in BRACKETS:
            ret_cache[(side, br, "train")] = [bracket_return(r, br[0], br[1], side) for r in train]
            ret_cache[(side, br, "test")] = [bracket_return(r, br[0], br[1], side) for r in test]

    week_of = [datetime.fromtimestamp(r["timestamp"]).strftime("%Y-W%W") for r in rows]
    results = []
    for name, fn in rules:
        mtr = [i for i, r in enumerate(train) if fn(r)]
        if len(mtr) < args.min_n:
            continue
        mte = [i for i, r in enumerate(test) if fn(r)]
        if len(mte) < args.min_n:
            continue
        for side in sides:
            for br in BRACKETS:
                rtr = [ret_cache[(side, br, "train")][i] for i in mtr]
                rte = [ret_cache[(side, br, "test")][i] for i in mte]
                etr, ete = statistics.mean(rtr), statistics.mean(rte)
                if etr <= 0 or ete <= 0:            # syarat 2: positif di KEDUA sisi
                    continue
                base = statistics.mean(ret_cache[(side, br, "test")])
                if ete <= base:                      # syarat 5: kalahkan baseline
                    continue
                t = t_stat(rte)
                results.append({
                    "rule": name, "side": side, "bracket": f"{br[0]*100:.1f}/{br[1]*100:.1f}",
                    "n_tr": len(mtr), "n_te": len(mte), "exp_tr": etr * 100, "exp_te": ete * 100,
                    "base_te": base * 100, "t": t, "p": p_one_sided(t, len(rte)),
                    "fn": fn, "side_": side, "br_": br,
                })

    print(f"lolos syarat dasar (positif train+test, kalahkan baseline): {len(results)}")
    if not results:
        print("\n>>> TIDAK ADA hipotesis yang lolos. Ruang pencarian ini kosong. <<<")
        return 0

    # syarat 6: koreksi multiple-comparison atas SELURUH uji yang dijalankan
    n_tests = len(rules) * len(BRACKETS) * len(sides)
    pvals = [r["p"] for r in results] + [1.0] * (n_tests - len(results))
    thr = benjamini_hochberg(pvals, args.fdr)
    survivors = [r for r in results if r["p"] <= thr] if thr > 0 else []

    # syarat 4: stabilitas mingguan
    def weekly_ok(r) -> tuple[bool, str]:
        buckets = defaultdict(list)
        for i, row in enumerate(rows):
            if r["fn"](row):
                buckets[week_of[i]].append(bracket_return(row, r["br_"][0], r["br_"][1], r["side_"]))
        weeks = [(w, statistics.mean(v)) for w, v in buckets.items() if len(v) >= 30]
        if len(weeks) < 3:
            return False, "minggu<3"
        pos = sum(1 for _, m in weeks if m > 0)
        return pos > len(weeks) / 2, f"{pos}/{len(weeks)} minggu positif"

    print(f"lolos koreksi FDR q={args.fdr} (ambang p<={thr:.5f}): {len(survivors)}")
    final = []
    for r in survivors:
        ok, note = weekly_ok(r)
        r["stability"] = note
        if ok:
            final.append(r)

    # syarat 7: uji lintas regime — edge harus bertahan di pasar naik DAN turun
    reg_ts = datetime.fromisoformat(args.regime_split).timestamp()
    bear = [r for r in rows if r["timestamp"] < reg_ts]
    bull = [r for r in rows if r["timestamp"] >= reg_ts]
    print(f"regime  : bear {len(bear)} baris | bull {len(bull)} baris "
          f"(pemisah {args.regime_split})")
    for r in final:
        for label, subset in (("bear", bear), ("bull", bull)):
            vals = [bracket_return(x, r["br_"][0], r["br_"][1], r["side_"])
                    for x in subset if r["fn"](x)]
            r[f"exp_{label}"] = statistics.mean(vals) * 100 if vals else None
            r[f"n_{label}"] = len(vals)
    MIN_REGIME_N = 30
    robust, fragile = [], []
    for r in final:
        if (r["n_bull"] or 0) < MIN_REGIME_N:
            r["regime_note"] = f"BELUM TERUJI DI BULL (n={r['n_bull']})"
            fragile.append(r)
        elif (r["exp_bull"] or 0) <= 0:
            r["regime_note"] = f"GAGAL DI BULL ({r['exp_bull']:+.3f}%) — beta bear"
            fragile.append(r)
        else:
            r["regime_note"] = f"bear {r['exp_bear']:+.3f}% / bull {r['exp_bull']:+.3f}%"
            robust.append(r)
    print(f"lolos stabilitas mingguan: {len(final)}")
    print(f"lolos uji lintas regime  : {len(robust)}  (gugur/belum teruji: {len(fragile)})\n")
    final = robust
    if fragile and not robust:
        print("Kandidat yang lolos statistik TAPI gugur di uji regime:")
        for r in sorted(fragile, key=lambda x: -x["exp_te"])[:6]:
            print(f"  {r['rule'][:44]:46s} {r['side']:5s} {r['bracket']:8s} {r['regime_note']}")
        print()

    print("-" * 74)
    if not final:
        print(">>> TIDAK ADA hipotesis yang lolos SEMUA syarat. <<<")
        print("Artinya: dari", f"{n_tests:,}", "uji, tak satu pun edge bertahan setelah")
        print("koreksi kebetulan + uji stabilitas. Ruang pencarian ini kosong.")
        if results:
            print("\n(Kandidat terkuat yang GAGAL — untuk referensi saja, JANGAN dipakai:)")
            for r in sorted(results, key=lambda x: -x["exp_te"])[:5]:
                print(f"  {r['rule'][:46]:48s} {r['side']:5s} {r['bracket']:8s} "
                      f"test={r['exp_te']:+.3f}% p={r['p']:.4f}")
        return 0

    print("KANDIDAT LOLOS SEMUA SYARAT:\n")
    for r in sorted(final, key=lambda x: -x["exp_te"])[:args.top]:
        print(f"  {r['rule']}")
        print(f"    sisi={r['side']} bracket={r['bracket']}  "
              f"train={r['exp_tr']:+.3f}% (n={r['n_tr']})  test={r['exp_te']:+.3f}% (n={r['n_te']})")
        print(f"    baseline test={r['base_te']:+.3f}%  p={r['p']:.5f}  {r['stability']}")
        print(f"    regime: {r.get('regime_note','-')}\n")
    print("LANGKAH BERIKUT: uji kandidat di shadow lane forward — data historis")
    print("hanya menyaring, tidak membuktikan.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
