#!/usr/bin/env python3
"""
PERIKSA GERBANG TESIS — jalankan DI MAC (butuh akses ke Bybit).

Menjawab satu pertanyaan sebelum/sesudah menyalakan gerbang:
**berapa persen pair yang akan DIBLOKIR pada ambang sekarang?**

Ini penting karena kami baru saja mematikan gerbang stochastic yang
membungkam bot 29 jam. Menyalakan gerbang baru tanpa mengukur dampaknya
adalah mengulang kesalahan yang sama dengan nama berbeda.

    python3 scripts/check_thesis_gate.py
    python3 scripts/check_thesis_gate.py --threshold 0.001

PANDUAN MEMBACA:
    diblokir <30%  -> sehat, gerbang menyaring yang benar-benar padat
    diblokir 30-60% -> ketat; masuk akal di pasar euforia, awasi laju trade
    diblokir >60%  -> TERLALU KETAT, bot akan membisu lagi. Naikkan ambang.
"""

from __future__ import annotations

import argparse
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--threshold", type=float, default=None,
                    help="override ambang funding (desimal, mis. 0.001)")
    ap.add_argument("--top", type=int, default=15)
    args = ap.parse_args()

    from core.analysis import thesis_gate as G

    thr = args.threshold if args.threshold is not None else G._max_funding_long()

    print("=" * 72)
    print("  PERIKSA GERBANG TESIS (funding rate)")
    print("=" * 72)
    print(f"  aktif      : {G.enabled()}")
    print(f"  ambang     : {thr:.6f}  ({thr * 100:.4f}% per 8 jam"
          f"  ~{thr * 3 * 365 * 100:.0f}%/tahun)")

    rates = G._refresh_bulk()
    if not rates:
        print("\n  GAGAL mengambil funding. Periksa koneksi ke Bybit.")
        print("  Gerbang FAIL-OPEN, jadi bot tetap jalan — tapi gerbang ini")
        print("  tidak akan menyaring apa pun sampai data tersedia.")
        return 1

    over = {k: v for k, v in rates.items() if v > thr}
    pct = len(over) / len(rates) * 100

    print(f"\n  pair dengan data funding : {len(rates)}")
    print(f"  akan DIBLOKIR (long)     : {len(over)}  ({pct:.1f}%)")
    print(f"  akan DIIZINKAN           : {len(rates) - len(over)}")

    print(f"\n  {args.top} pair paling padat long (funding tertinggi):")
    for sym, v in sorted(rates.items(), key=lambda x: -x[1])[:args.top]:
        tag = "  <- DIBLOKIR" if v > thr else ""
        print(f"    {sym:24s} {v * 100:+8.4f}%/8j{tag}")

    neg = sorted(rates.items(), key=lambda x: x[1])[:5]
    print("\n  5 pair paling padat SHORT (bahan bakar short-squeeze,"
          " tesis long terbaik):")
    for sym, v in neg:
        print(f"    {sym:24s} {v * 100:+8.4f}%/8j")

    print("\n  " + "-" * 60)
    if pct > 60:
        print("  >>> TERLALU KETAT. Bot akan membisu seperti gerbang stochastic.")
        print(f"      Naikkan THESIS_MAX_FUNDING_LONG di atas {thr:.4f}.")
    elif pct > 30:
        print("  >>> KETAT. Masuk akal di pasar euforia, tapi awasi laju trade.")
        print("      Kalau nol posisi dalam 12 jam, naikkan ambangnya.")
    else:
        print("  >>> SEHAT. Gerbang menyaring yang benar-benar padat saja.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
