#!/usr/bin/env python3
"""
SAPU KUNCI-PROFIT — berapa banyak dari puncak yang sebenarnya bisa ditahan?

═══════════════════════════════════════════════════════════════════════
LATAR BELAKANG
═══════════════════════════════════════════════════════════════════════
Untung yang sudah terjadi bisa berbalik jadi rugi tanpa satu pun tindakan.

Pertanyaannya BUKAN "berapa ambang yang bagus" — itu tebakan, dan pemilik
sudah benar melarangnya. Pertanyaannya:

    Seandainya profit dikunci setelah harga menyentuh X%, berapa
    ekspektasi akhirnya — untuk SETIAP X?

Itu bisa dihitung dari jalur harga nyata. Skrip ini menghitungnya untuk
sebuah grid X, lalu menampilkan BENTUK kurvanya. Angka yang dipakai nanti
datang dari kurva itu, bukan dari intuisi siapa pun.

═══════════════════════════════════════════════════════════════════════
CARA SIMULASINYA
═══════════════════════════════════════════════════════════════════════
Per kandidat, telusuri lilin 15 menit sejak entry:
  * stop awal di -S%
  * begitu harga menyentuh +X% (pemicu), stop dinaikkan ke +X*f%
    (f = --kunci-frac; 0 berarti kunci di impas)
  * keluar saat stop kena, atau di harga penutup akhir horizon

Baris "tanpa kunci" adalah pembanding: stop tetap di -S% sepanjang hidup
posisi. Selisih terhadap baris itulah nilai sesungguhnya dari mengunci.

KEJUJURAN GRANULARITAS: kalau satu lilin MENYENTUH pemicu DAN menembus
stop sekaligus, urutannya tidak diketahui. Kasus itu ditandai ambigu dan
DIBUANG — bukan ditebak. Lilin seperti itu yang paling bergejolak, dan
menebaknya akan mencemari justru sampel yang paling menentukan.

CARA PAKAI:
  .venv/bin/python3 scripts/sapu_kunci_profit.py --dry-run
  .venv/bin/python3 scripts/sapu_kunci_profit.py --run
  .venv/bin/python3 scripts/sapu_kunci_profit.py --run --stop 3 --kunci-frac 0.5
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

_SRC = ROOT / "scripts" / "label_path_kandidat.py"
_spec = importlib.util.spec_from_file_location("label_path_kandidat", _SRC)
lp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lp)          # type: ignore[union-attr]

JOURNAL = ROOT / "data" / "ai_journal" / "candidates.jsonl"
KELUARAN = ROOT / "data" / "analytics" / "sapu_kunci_profit.jsonl"
BIAYA_PCT = float(os.getenv("KALIBRASI_BIAYA_PCT", "0.2"))

# Grid pemicu (%). Sengaja lebar supaya BENTUK kurvanya terlihat —
# satu angka "terbaik" tanpa kurvanya tidak bisa dibedakan dari kebetulan.
PEMICU = [1.0, 1.5, 2.0, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0]


def _wakil():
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
                if isinstance(d, dict) and d.get("kind", "candidate") == "candidate":
                    kandidat.append(d)
    return lp._wakil(kandidat)


def jalankan(lilin, ts, ref, horizon_s, stop_pct, pemicu_pct, kunci_frac):
    """
    Return (hasil_pct, status). status: 'stop' | 'kunci' | 'akhir' | 'ambigu'.

    pemicu_pct None -> tanpa kunci (stop tetap di -stop_pct).
    """
    if ref <= 0:
        return None, None
    stop_harga = ref * (1.0 - stop_pct / 100.0)
    pemicu_harga = None if pemicu_pct is None else ref * (1.0 + pemicu_pct / 100.0)
    terkunci = False

    dipakai = [c for c in lilin if ts <= float(c.get("ts") or 0) <= ts + horizon_s]
    if not dipakai:
        return None, None

    for c in dipakai:
        hi = float(c.get("high") or 0.0)
        lo = float(c.get("low") or 0.0)
        if hi <= 0 or lo <= 0:
            continue
        kena_stop = lo <= stop_harga
        kena_pemicu = (pemicu_harga is not None and not terkunci and hi >= pemicu_harga)

        if kena_stop and kena_pemicu:
            # Urutan tak diketahui di dalam satu lilin. Jangan menebak.
            return None, "ambigu"
        if kena_stop:
            return (stop_harga - ref) / ref * 100.0, ("kunci" if terkunci else "stop")
        if kena_pemicu:
            terkunci = True
            stop_harga = ref * (1.0 + pemicu_pct * kunci_frac / 100.0)

    p = float(dipakai[-1].get("close") or 0.0)
    if p <= 0:
        return None, None
    return (p - ref) / ref * 100.0, "akhir"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--stop", type=float, default=3.0)
    ap.add_argument("--horizon", type=int, default=86400)
    ap.add_argument("--kunci-frac", type=float, default=0.5,
                    help="kunci di pemicu x frac (0 = impas, 0.5 = separuh)")
    ap.add_argument("--maks-pair", type=int, default=25)
    a = ap.parse_args()

    sekarang = time.time()
    per_pair = defaultdict(list)
    for d in _wakil():
        pr = str(d.get("pair") or "")
        try:
            ts, ref = float(d.get("ts") or 0), float(d.get("entry_price") or 0)
        except Exception:
            continue
        if pr and ts > 0 and ref > 0 and sekarang >= ts + a.horizon:
            per_pair[pr].append((ts, ref))

    urut = sorted(per_pair.items(), key=lambda kv: -len(kv[1]))[:a.maks_pair]
    n = sum(len(v) for _, v in urut)
    print(f"  kandidat   : {n:,} di {len(urut)} pair")
    print(f"  stop awal  : {a.stop}% · kunci di pemicu x {a.kunci_frac}")
    print(f"  horizon    : {a.horizon // 3600} jam · lilin {lp.INTERVAL}m")
    if a.dry_run or not a.run:
        print("\n  (dry-run — tidak menulis)")
        return 0
    if not urut:
        return 0

    from core.analytics.counterfactual_export import fetch_klines_range

    varian = [None] + PEMICU
    kumpul = {v: [] for v in varian}
    ambigu = {v: 0 for v in varian}

    for pair, items in urut:
        lo = min(t for t, _ in items)
        hi = max(t for t, _ in items)
        lilin = lp.ambil_lilin(fetch_klines_range, pair, lo - lp.LILIN_S,
                               min(hi + a.horizon + lp.LILIN_S, sekarang))
        if not lilin:
            continue
        for ts, ref in items:
            for v in varian:
                r, st = jalankan(lilin, ts, ref, a.horizon, a.stop, v, a.kunci_frac)
                if st == "ambigu":
                    ambigu[v] += 1
                elif r is not None:
                    kumpul[v].append(r)

    print()
    print("=" * 78)
    print(f"SAPU KUNCI-PROFIT · stop {a.stop}% · kunci di pemicu x {a.kunci_frac}")
    print("=" * 78)
    print(f"  {'pemicu':<12}{'n':>7}{'rata/trade':>13}{'bersih':>11}"
          f"{'menang%':>10}{'terburuk':>11}")
    print("  " + "-" * 74)

    dasar = None
    baris = []
    for v in varian:
        vals = kumpul[v]
        if not vals:
            continue
        rata = sum(vals) / len(vals)
        menang = sum(1 for x in vals if x > 0) / len(vals) * 100
        nama = "tanpa kunci" if v is None else f"+{v}%"
        if v is None:
            dasar = rata
        delta = "" if dasar is None or v is None else f"  ({rata - dasar:+.3f})"
        print(f"  {nama:<12}{len(vals):>7}{rata:>12.3f}%{rata - BIAYA_PCT:>10.3f}%"
              f"{menang:>9.1f}%{min(vals):>10.2f}%{delta}")
        baris.append({"pemicu_pct": v, "stop_pct": a.stop,
                      "kunci_frac": a.kunci_frac, "n": len(vals),
                      "rata_pct": round(rata, 4),
                      "bersih_pct": round(rata - BIAYA_PCT, 4),
                      "menang_pct": round(menang, 2),
                      "terburuk_pct": round(min(vals), 4),
                      "ambigu": ambigu[v], "horizon_s": a.horizon,
                      "ts": time.time()})

    KELUARAN.parent.mkdir(parents=True, exist_ok=True)
    with KELUARAN.open("a", encoding="utf-8") as out:
        for b in baris:
            out.write(json.dumps(b, ensure_ascii=False) + "\n")

    tot_amb = sum(ambigu.values())
    if tot_amb:
        print()
        print(f"  dibuang ambigu: {tot_amb:,} (pemicu & stop di lilin yang "
              f"sama — urutan tak diketahui, tidak ditebak)")

    print()
    print("  CARA MEMBACA")
    print("  Angka dalam kurung = selisih terhadap 'tanpa kunci'. Itulah nilai")
    print("  sesungguhnya dari mengunci profit; tanda positifnya yang penting,")
    print("  bukan besar ekspektasinya.")
    print()
    print("  ⚠ Kunci profit SELALU menurunkan rata-rata di pasar naik (ia")
    print("    memotong pemenang) dan menaikkannya saat pasar berbalik.")
    print("    Jalankan ini di jendela NAIK dan TURUN, lalu pilih pemicu yang")
    print("    bertahan di keduanya — bukan yang menang di salah satunya.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
