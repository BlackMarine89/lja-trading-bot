#!/usr/bin/env python3
"""
Laporan kalibrasi — apakah skor yang dipakai bot jujur soal keyakinannya?

CARA PAKAI:
  .venv/bin/python3 scripts/kalibrasi_laporan.py
  .venv/bin/python3 scripts/kalibrasi_laporan.py --horizon 3600
  .venv/bin/python3 scripts/kalibrasi_laporan.py --penilai llm
  .venv/bin/python3 scripts/kalibrasi_laporan.py --ambang 0.2   # perkiraan biaya
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from core.ai_journal import kalibrasi as K  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--horizon", type=int, default=14400)
    ap.add_argument("--penilai", default="rule_engine_edge",
                    choices=sorted(K.PENILAI))
    ap.add_argument("--ambang", type=float, default=K.AMBANG_PCT)
    ap.add_argument("--target", default="horizon", choices=("horizon", "jalur"),
                    help="horizon = return > ambang pada jam ke-N; "
                         "jalur = target kena sebelum stop")
    ap.add_argument("--stop", type=float, default=None,
                    help="pita stop%% (target=jalur). Wajib bersama --target-pct "
                         "agar uji kontrol pita tidak tercampur.")
    ap.add_argument("--target-pct", type=float, default=None)
    a = ap.parse_args()

    pita = None
    if a.stop is not None and a.target_pct is not None:
        pita = (round(a.stop, 4), round(a.target_pct, 4))

    r = K.laporan(horizon_s=a.horizon, penilai=a.penilai, ambang_pct=a.ambang,
                  target=a.target, pita=pita)

    if r.get("error"):
        print(f"  ERROR: {r['error']}")
        return 1

    print("=" * 78)
    print(f"KALIBRASI · {r['penilai']} · horizon {r['horizon_s']//3600} jam")
    print("=" * 78)
    print(f"  target        : {r['target']}")
    print()
    print(f"  baris jurnal  : {r['kandidat_baris']:,}")
    print(f"  unik (dedupe) : {r['pengamatan_unik']:,}   "
          f"[replikasi {r['rasio_replikasi']}x]")
    print(f"  terpakai      : {r['n_terpakai']:,}   "
          f"(tanpa skor {r['tanpa_skor']:,} · tanpa label {r['tanpa_label']:,})")
    if r.get("dibuang_ambigu"):
        print(f"  dibuang ambigu: {r['dibuang_ambigu']:,}  "
              f"(urutan target/stop tak diketahui — tidak ditebak)")
    if r.get("belum_resolve"):
        print(f"  belum resolve : {r['belum_resolve']:,}")
    if r.get("peringatan_ambigu"):
        print(f"\n  ⚠ {r['peringatan_ambigu']}")

    if not r.get("n_terpakai"):
        print()
        print(f"  {r.get('catatan','')}")
        return 0

    if r.get("peringatan_n"):
        print()
        print("  " + "!" * 74)
        print(f"  {r['peringatan_n']}")
        print("  " + "!" * 74)

    print()
    print(f"  base rate     : {r['base_rate']:.1%}")
    print(f"  Brier         : {r['brier']:.5f}")
    print(f"  Brier baseline: {r['brier_baseline']:.5f}  (selalu tebak base rate)")
    skill = r.get("skill")
    if skill is not None:
        if not r.get("cukup_untuk_menyimpulkan", True):
            tanda = "BELUM BISA DISIMPULKAN (n kurang)"
        elif skill > 0:
            tanda = "LEBIH BAIK dari menebak"
        else:
            tanda = "TIDAK lebih baik dari menebak"
        print(f"  skill         : {skill:+.4f}   -> {tanda}")

    print()
    print("  RELIABILITY (prediksi vs kenyataan)")
    print("  " + "-" * 74)
    print(f"  {'rentang':<12}{'n':>6}  {'prediksi':>9}  {'realisasi':>10}  "
          f"{'CI95':>16}  status")
    for e in r.get("reliability", []):
        ci = f"[{e['ci95'][0]:.2f},{e['ci95'][1]:.2f}]"
        if not e["cukup_sampel"]:
            status = "sampel kurang"
        elif e["terkalibrasi"]:
            status = "terkalibrasi"
        else:
            status = "MELESET"
        print(f"  {e['rentang']:<12}{e['n']:>6}  {e['rerata_prediksi']:>9.3f}  "
              f"{e['realisasi']:>10.3f}  {ci:>16}  {status}")

    print()
    print(f"  ember layak   : {r['ember_layak']} "
          f"(terkalibrasi {r['ember_terkalibrasi']})")

    if r.get("ekspektasi_pct_per_trade") is not None:
        print()
        print("  EKSPEKTASI — ini yang menentukan, bukan win rate")
        print("  " + "-" * 74)
        print(f"  per trade     : {r['ekspektasi_pct_per_trade']:+.3f}%  "
              f"(setelah biaya {r['ekspektasi_setelah_biaya_pct']:+.3f}%)")
        print(f"  {r['arti_ekspektasi']}")

    if r.get("peringatan_arah_pasar"):
        print()
        print(f"  ⚠ {r['peringatan_arah_pasar']}")
    print()
    print(f"  {r.get('catatan','')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
