#!/usr/bin/env python3
"""
LABEL JALUR — "target kena dulu, atau stop dulu?"

═══════════════════════════════════════════════════════════════════════
KENAPA INI TERPISAH DARI label_kandidat.py
═══════════════════════════════════════════════════════════════════════
Label horizon menjawab: berapa return pada jam ke-N.
Label jalur menjawab:   mana yang tersentuh lebih dulu, target atau stop.

Keduanya BEDA, dan skor bisa berguna untuk satu tapi tidak untuk yang lain.
Skor rule engine gagal total pada target horizon (skill -0,24; realisasi
datar ~50% di semua ember). Sebelum menyimpulkan skor itu mati, ia harus
diuji pada pertanyaan yang memang ingin dijawabnya — yaitu pertanyaan
jalur, yang persis dijanjikan prompt di ai_journal_scorer.py.

═══════════════════════════════════════════════════════════════════════
KEJUJURAN GRANULARITAS
═══════════════════════════════════════════════════════════════════════
Kita pakai lilin 15 menit, bukan 1 jam. Tetap ada kasus di mana target dan
stop berada di dalam SATU lilin yang sama — di situ kita tidak tahu mana
yang lebih dulu.

Kasus seperti itu ditandai "ambigu" dan DIKELUARKAN dari metrik, bukan
ditebak 50/50 dan bukan diam-diam dihitung sebagai menang. Menebak akan
mencemari justru sampel yang paling volatil — yaitu sampel yang paling
menentukan hasil.

Asumsi stop/target: 3% / 6%, sama dengan yang benar-benar dikeluarkan
Hermes di seluruh log. Kandidat di jurnal punya sl/tp = null, jadi tidak
ada nilai per-kandidat yang bisa dipakai. Bisa diubah lewat argumen.

CARA PAKAI:
  .venv/bin/python3 scripts/label_path_kandidat.py --dry-run
  .venv/bin/python3 scripts/label_path_kandidat.py --run
  .venv/bin/python3 scripts/label_path_kandidat.py --run --stop 3 --target 6
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

JOURNAL = ROOT / "data" / "ai_journal" / "candidates.jsonl"
KELUARAN = ROOT / "data" / "analytics" / "kandidat_path.jsonl"

# Lilin 15 menit. Lebih halus = lebih sedikit kasus ambigu, tapi rentang
# yang tercakup satu panggilan jadi lebih pendek (200 lilin = 50 jam).
INTERVAL = os.getenv("PATH_INTERVAL", "15")
LILIN_S = int(INTERVAL) * 60
MAKS_RENTANG_S = 200 * LILIN_S

MAKS_PAIR = int(os.getenv("PATH_MAKS_PAIR", "25"))

# 24 jam, bukan 4. Pada 4 jam, 85% kandidat tidak pernah menyentuh pita
# -3%/+6% sama sekali ("belum resolve") — jendelanya terlalu sempit untuk
# pitanya, jadi yang terukur cuma segelintir kasus paling bergejolak. Itu
# sampel yang bias, bukan sampel yang kecil.
HORIZON_S = int(os.getenv("PATH_HORIZON_S", "86400"))

# Maksimum panggilan kline per pair. Satu panggilan = 200 lilin; pada 15
# menit itu hanya 50 jam, sementara sejarah jurnal jauh lebih panjang.
# Tanpa paginasi, 1.134 dari 1.174 wakil tak terjangkau.
MAKS_HALAMAN = int(os.getenv("PATH_MAKS_HALAMAN", "12"))


def _muat():
    kandidat, sudah = [], set()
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
    if KELUARAN.is_file():
        with KELUARAN.open(encoding="utf-8", errors="replace") as fh:
            for b in fh:
                b = b.strip()
                if not b:
                    continue
                try:
                    d = json.loads(b)
                except Exception:
                    continue
                # PITA IKUT KE DALAM KUNCI (27 Sep 2026).
                # Tanpa stop/target di kunci, menjalankan ulang dengan pita
                # berbeda akan melewati SEMUA kandidat karena (id, horizon)
                # sudah ada — dan diam-diam mustahil melakukan uji kontrol
                # pita simetris, yaitu satu-satunya cara membedakan skor
                # yang benar-benar terbalik dari artefak pita asimetris.
                sudah.add(_kunci(d))
    return kandidat, sudah


def _kunci(d):
    return (
        str(d.get("candidate_id")),
        int(d.get("horizon_s") or 0),
        round(float(d.get("stop_pct") or 0), 4),
        round(float(d.get("target_pct") or 0), 4),
    )


def _wakil(kandidat):
    terpilih = {}
    for d in kandidat:
        k = str(d.get("dedup_key") or "")
        if not k:
            try:
                ember = int(float(d.get("ts") or 0.0) // 900)
            except Exception:
                ember = 0
            k = f"{d.get('pair')}|{d.get('direction')}|{ember}"
        lama = terpilih.get(k)
        if lama is None or float(d.get("ts") or 0) < float(lama.get("ts") or 0):
            terpilih[k] = d
    return list(terpilih.values())


def ambil_lilin(fetch, pair, awal, akhir, *, maks_halaman=None, jeda=0.15):
    """
    Ambil lilin sepanjang rentang, berapa pun panjangnya.

    fetch_klines_range mengembalikan maksimum 200 lilin per panggilan. Untuk
    rentang yang lebih panjang ia diam-diam memotong — dan pemotongan itu
    tidak terlihat sebagai error, hanya sebagai kandidat yang "tidak punya
    harga". Karena itu kita paginasi eksplisit dan berhenti hanya saat
    memang tidak ada data lagi.

    Dedupe per timestamp: rentang halaman sengaja bertumpang sedikit supaya
    tidak ada lilin yang terlewat di sambungannya.
    """
    maks_halaman = MAKS_HALAMAN if maks_halaman is None else maks_halaman
    lebar = 200 * LILIN_S
    keluar: dict[float, dict] = {}
    mulai = awal
    for _ in range(max(1, maks_halaman)):
        if mulai >= akhir:
            break
        potong = fetch(pair, mulai, min(mulai + lebar, akhir), interval=INTERVAL)
        if not potong:
            break
        for c in potong:
            try:
                keluar[float(c.get("ts") or 0.0)] = c
            except Exception:
                continue
        ts_maks = max(float(c.get("ts") or 0.0) for c in potong)
        if ts_maks <= mulai:
            break                      # tidak maju — hentikan, jangan berputar
        mulai = ts_maks + LILIN_S / 2   # tumpang sedikit
        if jeda:
            time.sleep(jeda)
    return [keluar[k] for k in sorted(keluar)]


def nilai_jalur(lilin, ts, ref, horizon_s, stop_pct, target_pct, short=False):
    """
    Telusuri lilin dari ts sampai ts+horizon.

    Kembalikan dict, atau None kalau tidak ada lilin yang menutupi rentang.
    hasil: "target" | "stop" | "ambigu" | "belum"
    """
    if ref <= 0:
        return None
    if short:
        harga_target = ref * (1.0 - target_pct / 100.0)
        harga_stop = ref * (1.0 + stop_pct / 100.0)
    else:
        harga_target = ref * (1.0 + target_pct / 100.0)
        harga_stop = ref * (1.0 - stop_pct / 100.0)

    dipakai = [c for c in lilin
               if ts <= float(c.get("ts") or 0) <= ts + horizon_s]
    if not dipakai:
        return None

    mfe = mae = 0.0
    hasil = "belum"
    for c in dipakai:
        hi = float(c.get("high") or 0.0)
        lo = float(c.get("low") or 0.0)
        if hi <= 0 or lo <= 0:
            continue
        up = (hi - ref) / ref * 100.0
        dn = (lo - ref) / ref * 100.0
        if short:
            up, dn = -dn, -up
        mfe = max(mfe, up)
        mae = min(mae, dn)

        kena_target = (lo <= harga_target <= hi) or (
            harga_target > ref and hi >= harga_target) or (
            harga_target < ref and lo <= harga_target)
        kena_stop = (lo <= harga_stop <= hi) or (
            harga_stop < ref and lo <= harga_stop) or (
            harga_stop > ref and hi >= harga_stop)

        if kena_target and kena_stop:
            # Dua-duanya di dalam satu lilin: urutannya tidak diketahui.
            # Jangan menebak — justru lilin seperti ini yang paling volatil
            # dan paling menentukan.
            hasil = "ambigu"
            break
        if kena_target:
            hasil = "target"
            break
        if kena_stop:
            hasil = "stop"
            break

    return {"hasil": hasil, "mfe_pct": round(mfe, 4), "mae_pct": round(mae, 4),
            "n_lilin": len(dipakai)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--stop", type=float, default=3.0)
    ap.add_argument("--target", type=float, default=6.0)
    ap.add_argument("--horizon", type=int, default=HORIZON_S)
    a = ap.parse_args()

    sekarang = time.time()
    kandidat, sudah = _muat()
    wakil = _wakil(kandidat)

    tugas = []
    for d in wakil:
        cid = str(d.get("candidate_id") or "")
        try:
            ts = float(d.get("ts") or 0.0)
            ref = float(d.get("entry_price") or 0.0)
        except Exception:
            continue
        if not cid or ts <= 0 or ref <= 0:
            continue
        if (cid, int(a.horizon), round(a.stop, 4), round(a.target, 4)) in sudah:
            continue
        if sekarang < ts + a.horizon:
            continue
        # Paginasi menangani rentang panjang, jadi batasnya sekarang
        # MAKS_HALAMAN halaman, bukan satu panggilan.
        if sekarang - ts > MAKS_RENTANG_S * MAKS_HALAMAN:
            continue
        tugas.append(d)

    per_pair = defaultdict(list)
    for d in tugas:
        per_pair[str(d.get("pair") or "")].append(d)
    per_pair.pop("", None)
    urut = sorted(per_pair.items(), key=lambda kv: -len(kv[1]))[:MAKS_PAIR]

    print(f"  wakil         : {len(wakil):,}")
    print(f"  tugas jalur   : {len(tugas):,} · {len(per_pair)} pair "
          f"(diproses {len(urut)})")
    print(f"  asumsi        : stop {a.stop}% / target {a.target}% · "
          f"horizon {a.horizon//3600}j · lilin {INTERVAL}m")

    if a.dry_run or not a.run:
        print("\n  (dry-run — tidak menulis)")
        return 0
    if not urut:
        return 0

    from core.analytics.counterfactual_export import fetch_klines_range

    KELUARAN.parent.mkdir(parents=True, exist_ok=True)
    n_tulis = 0
    ringkas = defaultdict(int)
    with KELUARAN.open("a", encoding="utf-8") as out:
        for pair, items in urut:
            awal = min(float(d.get("ts") or 0) for d in items)
            akhir = min(max(float(d.get("ts") or 0) for d in items) + a.horizon,
                        sekarang)
            lilin = ambil_lilin(fetch_klines_range, pair,
                                awal - LILIN_S, akhir + LILIN_S)
            if not lilin:
                continue
            for d in items:
                r = nilai_jalur(
                    lilin, float(d["ts"]), float(d["entry_price"]), a.horizon,
                    a.stop, a.target,
                    short=str(d.get("direction") or "").lower().startswith("short"),
                )
                if r is None:
                    continue
                rec = {
                    "candidate_id": str(d.get("candidate_id")),
                    "pair": pair,
                    "ts": float(d["ts"]),
                    "horizon_s": int(a.horizon),
                    "stop_pct": a.stop,
                    "target_pct": a.target,
                    "interval": INTERVAL,
                    **r,
                }
                out.write(json.dumps(rec, ensure_ascii=False) + "\n")
                n_tulis += 1
                ringkas[r["hasil"]] += 1
        print(f"\n  ditulis  : {n_tulis}")
    for k in ("target", "stop", "ambigu", "belum"):
        if ringkas.get(k):
            print(f"    {k:8}: {ringkas[k]:,}")
    if ringkas.get("ambigu"):
        print("\n  'ambigu' = target dan stop di dalam lilin yang sama. "
              "Dikeluarkan dari metrik, tidak ditebak.")
    resolve = ringkas.get("target", 0) + ringkas.get("stop", 0)
    if n_tulis and resolve / n_tulis < 0.25:
        print(f"\n  ⚠ hanya {resolve}/{n_tulis} yang resolve. Pita "
              f"{a.stop}%/{a.target}% terlalu lebar untuk horizon "
              f"{a.horizon//3600}j — yang terukur jadi condong ke kasus "
              f"paling bergejolak. Perpanjang horizon atau persempit pita.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
