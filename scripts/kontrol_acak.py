#!/usr/bin/env python3
"""
UJI NULL — apakah bot memilih MOMEN yang lebih baik daripada acak?

═══════════════════════════════════════════════════════════════════════
PERTANYAAN YANG DIJAWAB
═══════════════════════════════════════════════════════════════════════
Label kontrafaktual memberi satu angka ekspektasi per trade
untuk SEMUA kandidat — termasuk yang bot tolak. Angka itu punya dua
tafsir yang sangat berbeda:

  (a) titik-titik yang dipilih bot memang bagus, atau
  (b) pasar kebetulan naik selama jendela sampel, sehingga masuk KAPAN
      SAJA di pair itu juga menghasilkan angka serupa.

Kalau (b) benar, seluruh ekspektasi itu mengukur drift, bukan keterampilan
— dan membawanya ke live berarti mempertaruhkan uang pada arah pasar yang
kebetulan lewat.

Tidak ada cara membedakan keduanya dari data kandidat saja. Butuh
pembanding: masuk di pair YANG SAMA, di jendela waktu YANG SAMA, tapi pada
momen ACAK.

═══════════════════════════════════════════════════════════════════════
DESAIN NULL
═══════════════════════════════════════════════════════════════════════
Untuk setiap kandidat nyata, kita tarik K entri acak pada pair yang sama,
dengan waktu ditarik seragam dari rentang waktu kandidat pair itu.

Yang DIKONTROL (sengaja dibuat identik):
  * komposisi pair          -> bukan membandingkan pair volatil vs tenang
  * jendela waktu           -> rezim pasar yang sama
  * pita stop/target        -> mekanika yang sama
  * horizon                 -> jendela resolusi yang sama
  * cara menilai jalur      -> fungsi nilai_jalur yang sama persis

Yang DIBIARKAN BEDA: hanya MOMEN masuknya.

Jadi kalau ekspektasi acak setara dengan ekspektasi kandidat, satu-satunya
kesimpulan yang tersisa adalah: pemilihan momen oleh bot tidak menambah
apa pun. Itu hasil yang pahit tapi jauh lebih murah diketahui sekarang.

CATATAN: ini menguji pemilihan MOMEN. Ia TIDAK menguji pemilihan PAIR,
karena komposisi pair sengaja disamakan. Uji pair butuh null terpisah
(pair acak dari watchlist, momen sama) dan belum dibangun.

CARA PAKAI:
  .venv/bin/python3 scripts/kontrol_acak.py --dry-run
  .venv/bin/python3 scripts/kontrol_acak.py --run
  .venv/bin/python3 scripts/kontrol_acak.py --run --stop 3 --target 6 --k 3
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import random
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

# Pakai ulang fungsi penilaian jalur yang SAMA PERSIS dengan pelabel nyata.
# Menyalinnya akan membuat dua implementasi yang bisa menyimpang diam-diam,
# dan perbandingan jadi tidak sah tanpa ada yang menyadarinya.
_SRC = ROOT / "scripts" / "label_path_kandidat.py"
_spec = importlib.util.spec_from_file_location("label_path_kandidat", _SRC)
lp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lp)          # type: ignore[union-attr]

JOURNAL = ROOT / "data" / "ai_journal" / "candidates.jsonl"
KELUARAN = ROOT / "data" / "analytics" / "kontrol_acak.jsonl"

BIAYA_PCT = float(os.getenv("KALIBRASI_BIAYA_PCT", "0.2"))


def _kandidat_wakil():
    kandidat = []
    if JOURNAL.is_file():
        with JOURNAL.open(encoding="utf-8", errors="replace") as fh:
            for b in fh:
                b = b.strip()
                if not b:
                    continue
                try:
                    d = json.loads(b)
                except Exception:
                    continue
                if d.get("kind") == "candidate":
                    kandidat.append(d)
    return lp._wakil(kandidat)


def ringkas(hasil_list, stop_pct, target_pct):
    """Base rate + ekspektasi, dengan ambigu & belum dibuang."""
    resolve = [h for h in hasil_list if h in ("target", "stop")]
    n = len(resolve)
    if not n:
        return {"n": 0}
    menang = sum(1 for h in resolve if h == "target")
    p = menang / n
    ev = p * target_pct - (1 - p) * stop_pct
    return {
        "n": n,
        "menang": menang,
        "base_rate": round(p, 4),
        "ekspektasi_pct": round(ev, 4),
        "ekspektasi_bersih_pct": round(ev - BIAYA_PCT, 4),
        "dibuang_ambigu": sum(1 for h in hasil_list if h == "ambigu"),
        "belum": sum(1 for h in hasil_list if h == "belum"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--stop", type=float, default=3.0)
    ap.add_argument("--target", type=float, default=6.0)
    ap.add_argument("--horizon", type=int, default=86400)
    ap.add_argument("--k", type=int, default=3,
                    help="entri acak per kandidat nyata")
    ap.add_argument("--maks-pair", type=int, default=25)
    ap.add_argument("--seed", type=int, default=20260927,
                    help="tetap, supaya hasilnya bisa direproduksi")
    a = ap.parse_args()

    random.seed(a.seed)
    sekarang = time.time()
    wakil = _kandidat_wakil()

    per_pair = defaultdict(list)
    for d in wakil:
        pr = str(d.get("pair") or "")
        try:
            ts = float(d.get("ts") or 0.0)
        except Exception:
            continue
        if pr and ts > 0 and sekarang >= ts + a.horizon:
            per_pair[pr].append(ts)

    urut = sorted(per_pair.items(), key=lambda kv: -len(kv[1]))[:a.maks_pair]
    total_acak = sum(len(v) * a.k for _, v in urut)

    print(f"  pair          : {len(per_pair)} (diproses {len(urut)})")
    print(f"  kandidat nyata: {sum(len(v) for _, v in urut):,}")
    print(f"  entri acak    : {total_acak:,}  ({a.k} per kandidat)")
    print(f"  pita          : stop {a.stop}% / target {a.target}% · "
          f"horizon {a.horizon//3600}j · seed {a.seed}")

    if a.dry_run or not a.run:
        print("\n  (dry-run — tidak menulis)")
        return 0
    if not urut:
        return 0

    from core.analytics.counterfactual_export import fetch_klines_range

    KELUARAN.parent.mkdir(parents=True, exist_ok=True)
    hasil_acak: list[str] = []
    bnh: list[float] = []          # beli-dan-tahan per pair
    with KELUARAN.open("a", encoding="utf-8") as out:
        for pair, ts_list in urut:
            lo, hi = min(ts_list), max(ts_list)
            # Rentang harus menutupi entri acak TERAKHIR plus horizonnya.
            lilin = lp.ambil_lilin(
                fetch_klines_range, pair,
                lo - lp.LILIN_S, min(hi + a.horizon + lp.LILIN_S, sekarang),
            )
            if not lilin:
                continue
            # Beli-dan-tahan di pair ini sepanjang jendela yang sama.
            # Kalau ini saja sudah menjelaskan ekspektasi acak MAUPUN
            # kandidat, maka tidak ada satu pun keputusan bot yang berkontribusi
            # — yang kita ukur cuma pasar yang kebetulan naik.
            try:
                c0 = min(lilin, key=lambda c: abs(float(c["ts"]) - lo))
                c1 = min(lilin, key=lambda c: abs(float(c["ts"]) - (hi + a.horizon)))
                p0, p1 = float(c0["close"]), float(c1["close"])
                if p0 > 0 and p1 > 0:
                    bnh.append((p1 - p0) / p0 * 100.0)
            except Exception:
                pass
            for _ in range(len(ts_list) * a.k):
                # Momen acak di jendela yang sama persis.
                t = random.uniform(lo, hi)
                ref_c = min(lilin, key=lambda c: abs(float(c["ts"]) - t))
                ref = float(ref_c.get("close") or 0.0)
                if ref <= 0:
                    continue
                r = lp.nilai_jalur(lilin, float(ref_c["ts"]), ref,
                                   a.horizon, a.stop, a.target)
                if r is None:
                    continue
                hasil_acak.append(r["hasil"])
                out.write(json.dumps({
                    "pair": pair, "ts": float(ref_c["ts"]), "ref": ref,
                    "horizon_s": a.horizon, "stop_pct": a.stop,
                    "target_pct": a.target, "seed": a.seed, **r,
                }, ensure_ascii=False) + "\n")

    rk = ringkas(hasil_acak, a.stop, a.target)
    print()
    print("=" * 74)
    print("NULL — masuk di pair yang sama, jendela yang sama, MOMEN ACAK")
    print("=" * 74)
    if not rk.get("n"):
        print("  tidak ada entri acak yang resolve.")
        return 0
    print(f"  n resolve     : {rk['n']:,}  "
          f"(ambigu {rk['dibuang_ambigu']:,} · belum {rk['belum']:,})")
    print(f"  base rate     : {rk['base_rate']:.1%}")
    print(f"  ekspektasi    : {rk['ekspektasi_pct']:+.3f}%  "
          f"(bersih {rk['ekspektasi_bersih_pct']:+.3f}%)")
    if bnh:
        rata = sum(bnh) / len(bnh)
        naik = sum(1 for x in bnh if x > 0)
        print()
        print(f"  BELI-DAN-TAHAN: {rata:+.2f}% rata-rata di {len(bnh)} pair "
              f"({naik}/{len(bnh)} naik)")
        if rata > 0.5:
            print("  ⚠ Jendela sampel ini pasar NAIK. Ekspektasi positif mana pun")
            print("    di atas — acak maupun kandidat — sebagian besar adalah")
            print("    drift, bukan keterampilan. Edge hanya bisa diklaim dari")
            print("    SELISIH terhadap null, bukan dari tanda positifnya.")

    print()
    print("  CATATAN n EFEKTIF: entri acak saling tumpang tindih (3 tarikan")
    print("  per kandidat, jendela 24j di pair yang sama), jadi n efektifnya")
    print("  jauh di bawah jumlah barisnya. Perlakukan selisih kecil sebagai")
    print("  belum tentu nyata.")
    print()
    print("  Bandingkan dengan angka kandidat pada pita yang sama:")
    print("    scripts/kalibrasi_laporan.py --target jalur "
          f"--horizon {a.horizon} --stop {a.stop} --target-pct {a.target}")
    print()
    print("  Kalau keduanya setara -> pemilihan MOMEN oleh bot tidak")
    print("  menambah apa pun, dan ekspektasi itu adalah arah pasar.")
    print("  Kalau kandidat jelas lebih tinggi -> ada keterampilan waktu")
    print("  yang nyata, dan itu fondasi yang sah untuk dibangun.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
