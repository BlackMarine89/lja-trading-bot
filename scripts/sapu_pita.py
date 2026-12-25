#!/usr/bin/env python3
"""
SAPU PITA — berapa nilai yang dibuang oleh cap target?

═══════════════════════════════════════════════════════════════════════
KENAPA
═══════════════════════════════════════════════════════════════════════
Mungkin masalahnya bukan cuma pemilihan momen. Pita
stop 3% / target 6% bisa memotong pemenang di pasar yang sedang berlari —
melanggar paruh kedua filosofi Marcus yang jadi inti bot ini ("biarkan
yang menang berjalan") sambil menjalankan paruh pertamanya.

Skrip ini menguji beberapa pita pada KANDIDAT YANG SAMA, LILIN YANG SAMA,
HORIZON YANG SAMA. Yang berbeda hanya lebar targetnya. Jadi selisihnya
hanya bisa berasal dari pita itu sendiri.

Termasuk pita "tanpa target" (trailing murni: keluar hanya kalau stop
kena, atau di akhir horizon) — itu batas atas dari "biarkan berjalan".

═══════════════════════════════════════════════════════════════════════
YANG TETAP HARUS DIINGAT
═══════════════════════════════════════════════════════════════════════
Jendela ini pasar NAIK. Pita lebar akan selalu menang di pasar naik; itu
bukan penemuan, itu aritmatika. Hasil di sini TIDAK boleh dibaca sebagai
"lebarkan target lalu live". Ia hanya menjawab: berapa banyak yang
ditinggalkan cap 6% di rezim ini. Untuk tahu apakah pita lebar bertahan,
ia harus diuji di rezim turun — dan data itu belum kita punya.

CARA PAKAI:
  .venv/bin/python3 scripts/sapu_pita.py --dry-run
  .venv/bin/python3 scripts/sapu_pita.py --run
  .venv/bin/python3 scripts/sapu_pita.py --run --horizon 86400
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
KELUARAN = ROOT / "data" / "analytics" / "sapu_pita.jsonl"
BIAYA_PCT = float(os.getenv("KALIBRASI_BIAYA_PCT", "0.2"))

# (stop%, target%) — None = tanpa cap target
PITA = [
    (3.0, 3.0),
    (3.0, 6.0),          # yang dipakai bot sekarang
    (3.0, 9.0),
    (3.0, 12.0),
    (3.0, 20.0),
    (3.0, None),         # trailing murni: biarkan berjalan sampai horizon
    (5.0, 15.0),
    (8.0, None),         # stop lebar + biarkan berjalan
]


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
                if d.get("kind") == "candidate":
                    kandidat.append(d)
    return lp._wakil(kandidat)


def hasil_pita(lilin, ts, ref, horizon_s, stop_pct, target_pct):
    """
    Return realisasi (%) untuk satu pita.

    target_pct None -> tidak ada cap: keluar saat stop kena, kalau tidak
    ikut harga penutup di akhir horizon. Inilah "biarkan yang menang
    berjalan" dalam bentuk paling murni.
    """
    if target_pct is not None:
        r = lp.nilai_jalur(lilin, ts, ref, horizon_s, stop_pct, target_pct)
        if r is None:
            return None, None
        h = r["hasil"]
        if h == "target":
            return target_pct, h
        if h == "stop":
            return -stop_pct, h
        if h == "ambigu":
            return None, h            # tidak ditebak
        # belum resolve -> ikut harga akhir horizon
        akhir = [c for c in lilin if ts <= float(c["ts"]) <= ts + horizon_s]
        if not akhir:
            return None, "belum"
        p = float(akhir[-1].get("close") or 0.0)
        return ((p - ref) / ref * 100.0, "akhir") if p > 0 else (None, "belum")

    # tanpa cap target: hanya stop yang bisa mengeluarkan lebih awal
    harga_stop = ref * (1.0 - stop_pct / 100.0)
    dipakai = [c for c in lilin if ts <= float(c["ts"]) <= ts + horizon_s]
    if not dipakai:
        return None, None
    for c in dipakai:
        lo = float(c.get("low") or 0.0)
        if lo > 0 and lo <= harga_stop:
            return -stop_pct, "stop"
    p = float(dipakai[-1].get("close") or 0.0)
    return ((p - ref) / ref * 100.0, "akhir") if p > 0 else (None, "belum")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--horizon", type=int, default=86400)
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
    n_kand = sum(len(v) for _, v in urut)
    print(f"  kandidat      : {n_kand:,} di {len(urut)} pair")
    print(f"  pita diuji    : {len(PITA)} · horizon {a.horizon//3600}j")
    if a.dry_run or not a.run:
        print("\n  (dry-run — tidak menulis)")
        return 0
    if not urut:
        return 0

    from core.analytics.counterfactual_export import fetch_klines_range

    kumpul = {p: [] for p in PITA}
    bnh = []
    for pair, items in urut:
        lo = min(t for t, _ in items)
        hi = max(t for t, _ in items)
        lilin = lp.ambil_lilin(fetch_klines_range, pair,
                               lo - lp.LILIN_S,
                               min(hi + a.horizon + lp.LILIN_S, sekarang))
        if not lilin:
            continue
        try:
            c0 = min(lilin, key=lambda c: abs(float(c["ts"]) - lo))
            c1 = min(lilin, key=lambda c: abs(float(c["ts"]) - (hi + a.horizon)))
            p0, p1 = float(c0["close"]), float(c1["close"])
            if p0 > 0 and p1 > 0:
                bnh.append((p1 - p0) / p0 * 100.0)
        except Exception:
            pass
        for ts, ref in items:
            for pita in PITA:
                r, _h = hasil_pita(lilin, ts, ref, a.horizon, pita[0], pita[1])
                if r is not None:
                    kumpul[pita].append(r)

    KELUARAN.parent.mkdir(parents=True, exist_ok=True)
    print()
    print("=" * 78)
    print(f"SAPU PITA · horizon {a.horizon//3600}j · kandidat yang sama, "
          f"lilin yang sama")
    print("=" * 78)
    print(f"  {'pita':<16}{'n':>7}{'rata/trade':>13}{'bersih':>11}"
          f"{'menang%':>10}{'terburuk':>11}")
    print("  " + "-" * 74)
    baris = []
    for pita in PITA:
        v = kumpul[pita]
        if not v:
            continue
        rata = sum(v) / len(v)
        menang = sum(1 for x in v if x > 0) / len(v) * 100
        nama = f"{pita[0]}%/{'tanpa cap' if pita[1] is None else str(pita[1]) + '%'}"
        tanda = "  <- bot sekarang" if pita == (3.0, 6.0) else ""
        print(f"  {nama:<16}{len(v):>7}{rata:>12.3f}%{rata - BIAYA_PCT:>10.3f}%"
              f"{menang:>9.1f}%{min(v):>10.2f}%{tanda}")
        baris.append({"stop_pct": pita[0], "target_pct": pita[1], "n": len(v),
                      "rata_pct": round(rata, 4),
                      "bersih_pct": round(rata - BIAYA_PCT, 4),
                      "menang_pct": round(menang, 2),
                      "terburuk_pct": round(min(v), 4),
                      "horizon_s": a.horizon, "ts": time.time()})
    with KELUARAN.open("a", encoding="utf-8") as out:
        for b in baris:
            out.write(json.dumps(b, ensure_ascii=False) + "\n")

    if bnh:
        rata_bnh = sum(bnh) / len(bnh)
        print()
        print(f"  BELI-DAN-TAHAN sepanjang jendela: {rata_bnh:+.2f}% "
              f"({len(bnh)} pair)")
        print("  Ini tolok ukur sebenarnya. Sistem yang tidak mengalahkannya")
        print("  di pasar naik harus membayarnya dengan melindungi di pasar")
        print("  turun — kalau tidak, ia tidak punya alasan untuk ada.")

    print()
    print("  ⚠ Jendela ini pasar NAIK. Pita lebar SELALU menang di pasar naik;")
    print("    itu aritmatika, bukan penemuan. Jangan baca tabel ini sebagai")
    print("    'lebarkan target lalu live'. Ia hanya mengukur berapa yang")
    print("    ditinggalkan cap 6% di rezim ini. Rezim turun belum diuji.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
