#!/usr/bin/env python3
"""
VONIS Hermes Brain — ambang ditetapkan 25 Sep 2026, SEBELUM datanya ada.

    python3 scripts/vonis_hermes_brain.py

KENAPA AMBANGNYA DITULIS DI MUKA
════════════════════════════════════════════════════════════════════════
Kalau ambang ditentukan SETELAH melihat hasil, hampir semua data bisa
dibuat terlihat meyakinkan. Proyek ini sudah dua kali tertipu begitu —
banyak hipotesis yang nol lolos justru karena disiplin ini ditegakkan,
sementara gerbang stochastic dan gerbang funding lolos karena tidak.

Berkas ini ditulis saat hasilnya BELUM diketahui. Siapa pun
boleh memeriksa tanggal commit-nya.

MENGUKUR DALAM PERSEN, BUKAN UANG
────────────────────────────────────────────────────────────────────────
Ukuran posisi berubah dua kali: reset 23 Sep, lalu 18% -> 9% pada
25 Sep saat jumlah posisi digandakan. PnL dalam quote TIDAK sebanding
lintas perubahan itu.

Ini bukan soal teknis kecil. Persentase bisa POSITIF sementara uangnya
NEGATIF kalau posisi yang rugi lebih besar. Memakai satuan yang salah
membalik kesimpulan.

TIGA KEMUNGKINAN VONIS, BUKAN DUA
────────────────────────────────────────────────────────────────────────
  LOLOS          : bukti cukup, keunggulan nyata
  GAGAL          : bukti cukup, keunggulan tidak ada
  BELUM CUKUP    : sampel belum memadai untuk membedakan keduanya

Yang ketiga paling sering benar di awal, dan paling sering
disalahartikan sebagai yang kedua.
"""

from __future__ import annotations

import json
import math
import os
import statistics as s
import sys

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TRADES = os.path.join(_REPO, "data", "experiments", "hermes_brain_trades.jsonl")
_BAK = _TRADES + ".bak_reset_20260923_190800"

# ── AMBANG — DITETAPKAN 25 Sep 2026, JANGAN DIUBAH SETELAH MELIHAT DATA ──
N_MINIMUM = 100          # di bawah ini: BELUM CUKUP, apa pun hasilnya
PF_LOLOS = 1.30          # profit factor minimum
MARGIN_WR_MIN = 5.0      # WR harus >= titik impas + 5 poin
CI_HARUS_DI_ATAS_IMPAS = True   # batas bawah CI 95% > titik impas


def _muat() -> list[dict]:
    """Gabungkan pra- dan pasca-reset, dedupe by candidate_id."""
    rows = []
    for p in (_BAK, _TRADES):
        if not os.path.isfile(p):
            continue
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
    unik = {}
    for r in rows:
        k = r.get("candidate_id") or (r.get("pair"), round(float(r.get("ts") or 0), 1))
        unik[k] = r
    return sorted(unik.values(), key=lambda r: float(r.get("ts") or 0))


def _ci_proporsi(w: int, n: int) -> tuple[float, float]:
    """CI 95% Wilson — lebih jujur dari normal biasa pada n kecil."""
    if n == 0:
        return 0.0, 0.0
    p, z = w / n, 1.96
    d = 1 + z * z / n
    tengah = (p + z * z / (2 * n)) / d
    lebar = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, tengah - lebar), min(1.0, tengah + lebar)


def main() -> int:
    rows = _muat()
    pct = [float(r.get("pnl_pct") or 0) for r in rows]
    n = len(pct)

    print("\n" + "=" * 66)
    print("  VONIS HERMES BRAIN")
    print("=" * 66)
    print(f"  ambang ditetapkan : 25 Sep 2026 (sebelum data ini ada)")
    print(f"  trade terkumpul   : {n}")

    if n == 0:
        print("\n  Belum ada trade.")
        return 1

    menang = [x for x in pct if x > 0]
    rugi = [x for x in pct if x <= 0]
    wr = len(menang) / n * 100
    pf = (sum(menang) / abs(sum(rugi))) if rugi else float("inf")
    mw = s.mean(menang) if menang else 0.0
    ml = s.mean(rugi) if rugi else 0.0
    impas = (abs(ml) / (mw + abs(ml)) * 100) if (mw + abs(ml)) else 0.0
    lo, hi = _ci_proporsi(len(menang), n)

    print(f"\n  total (persen)    : {sum(pct):+.2f}%")
    print(f"  median            : {s.median(pct):+.3f}%")
    print(f"  rata2 menang/rugi : {mw:+.3f}% / {ml:+.3f}%")
    print(f"  R:R terpasang     : {abs(mw / ml):.2f} : 1" if ml else "")
    print(f"  profit factor     : {pf:.2f}")
    print(f"\n  win rate          : {wr:.1f}%  ({len(menang)}/{n})")
    print(f"  CI 95% (Wilson)   : {lo * 100:.1f}% .. {hi * 100:.1f}%")
    print(f"  titik impas       : {impas:.1f}%")

    # ── penilaian terhadap ambang ────────────────────────────────────
    print("\n" + "-" * 66)
    print("  PENILAIAN TERHADAP AMBANG YANG DITETAPKAN DI MUKA")
    print("-" * 66)

    syarat = [
        (f"n >= {N_MINIMUM}", n >= N_MINIMUM, f"{n}"),
        (f"profit factor >= {PF_LOLOS}", pf >= PF_LOLOS, f"{pf:.2f}"),
        (f"WR >= impas + {MARGIN_WR_MIN} poin",
         wr >= impas + MARGIN_WR_MIN, f"{wr:.1f}% vs {impas + MARGIN_WR_MIN:.1f}%"),
        ("batas bawah CI 95% > titik impas",
         lo * 100 > impas, f"{lo * 100:.1f}% vs {impas:.1f}%"),
    ]
    for nama, ok, nilai in syarat:
        print(f"   {'[OK] ' if ok else '[  ] '} {nama:<36} {nilai}")

    print("\n" + "=" * 66)
    if n < N_MINIMUM:
        sisa = N_MINIMUM - n
        print(f"  VONIS: BELUM CUKUP DATA  (kurang {sisa} trade)")
        print("\n  Ini BUKAN 'tidak ada edge'. Jangan ubah apa pun karena ini,")
        print("  dan jangan menurunkan ambang supaya lolos — itu persis cara")
        print("  kesimpulan palsu dibuat.")
    elif all(ok for _, ok, _ in syarat):
        print("  VONIS: LOLOS")
        print("\n  Keunggulannya bertahan pada ambang yang ditetapkan di muka.")
        print("  Langkah berikut: bandingkan dengan jalur utama pada PERIODE")
        print("  YANG SAMA sebelum mempertimbangkan pengaruh ke keputusan live.")
    else:
        gagal = [nama for nama, ok, _ in syarat if not ok]
        print("  VONIS: GAGAL")
        print(f"\n  Tidak memenuhi: {', '.join(gagal)}")
        print("  Sampel sudah cukup untuk mengatakan ini. Katakan apa adanya;")
        print("  jangan cari potongan data yang kebetulan bagus.")
    print("=" * 66)

    # ── diagnostik pendukung, tidak ikut menentukan vonis ────────────
    print("\n  [diagnostik]")
    from collections import Counter
    print("   alasan keluar :", dict(Counter(r.get("reason", "?") for r in rows)))
    pairs = Counter(r.get("pair", "?") for r in rows)
    top = pairs.most_common(1)
    if top and n:
        pair, c = top[0]
        print(f"   pair terpadat : {pair} {c}/{n} ({c / n * 100:.0f}%)")
        if c / n > 0.30:
            print("                   ^ di atas 30% — hasilnya mungkin mengukur")
            print("                     satu pair, bukan strategi")
    return 0


if __name__ == "__main__":
    sys.exit(main())
