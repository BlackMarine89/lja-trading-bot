#!/usr/bin/env python3
"""
PELABEL KONTRAFAKTUAL — "seandainya diambil, apa yang terjadi?"

═══════════════════════════════════════════════════════════════════════
KENAPA INI SYARAT, BUKAN PELENGKAP
═══════════════════════════════════════════════════════════════════════
Sebagian besar kandidat DITOLAK — oleh gerbang, oleh pagar, oleh Hermes
sendiri. Kalau yang berlabel hanya kandidat yang dieksekusi, maka Hermes
belajar semata dari keputusan yang sudah ia setujui.

Itu bias seleksi, dan bentuknya persis sama dengan kebuntuan melingkar
yang baru kita perbaiki 27 Sep: otak menilai dirinya memakai cermin yang
ia pegang sendiri. Model yang dilatih begitu akan terlihat makin akurat
sambil makin buta — ia tidak pernah tahu berapa banyak peluang bagus yang
ia tolak, karena yang ditolak tidak pernah punya hasil.

Label kontrafaktual menutup celah itu: SETIAP kandidat memperoleh
"seandainya diambil" pada 1 jam, 4 jam, dan 24 jam — tak peduli apakah ia
jadi posisi. Itu satu-satunya cara mengukur biaya penolakan.

Efek sampingnya bagus: kandidat jauh lebih banyak daripada trade, jadi
data terkumpul berlipat lebih cepat daripada menunggu trade tutup.

═══════════════════════════════════════════════════════════════════════
YANG SENGAJA TIDAK DILAKUKAN
═══════════════════════════════════════════════════════════════════════
* TIDAK melabeli semua baris. Bot menulis pair yang sama tiap ~8 detik;
  melabeli semuanya berarti menghitung satu pengamatan ratusan kali dan
  membuat n palsu. Hanya SATU wakil per dedup_key yang dilabeli.
* TIDAK menebak harga. Kalau kline tidak tersedia untuk rentang itu,
  kandidat dilewati dan dicoba lagi nanti. Label karangan lebih buruk
  daripada tidak ada label.
* TIDAK memboroskan kuota. Satu panggilan kline per pair melayani semua
  horizon dan semua kandidat pair itu, dengan batas pair per jalan.

CARA PAKAI:
  .venv/bin/python3 scripts/label_kandidat.py --dry-run
  .venv/bin/python3 scripts/label_kandidat.py --run
  .venv/bin/python3 scripts/label_kandidat.py --status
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

# Horizon default; ditimpa oleh config jurnal kalau tersedia.
HORIZON_DEFAULT = (3600, 14400, 86400)

# Pair per jalan. Kline adalah endpoint publik, tapi tetap ada batasnya —
# dan pelabelan tidak pernah mendesak.
MAKS_PAIR = int(os.getenv("LABEL_MAKS_PAIR", "25"))

# Jangan melabeli kandidat yang sangat tua: harga jauh ke belakang butuh
# banyak panggilan dan nilainya untuk belajar kecil.
MAKS_UMUR_S = float(os.getenv("LABEL_MAKS_UMUR_S", str(7 * 86400)))

# Toleransi pencocokan waktu. Kline 1 jam; kalau lilin terdekat lebih jauh
# dari ini dari waktu horizon, kita tidak punya harga yang sah.
TOLERANSI_S = float(os.getenv("LABEL_TOLERANSI_S", "5400"))


def _horizons() -> tuple[int, ...]:
    try:
        from core.ai_journal.ai_journal_config import AIJournalConfig

        h = tuple(int(x) for x in AIJournalConfig().label_horizons_s if int(x) > 0)
        return h or HORIZON_DEFAULT
    except Exception:
        return HORIZON_DEFAULT


def _baca_jurnal() -> tuple[list[dict], set[tuple[str, int]]]:
    """Kembalikan (kandidat, label_yang_sudah_ada)."""
    kandidat: list[dict] = []
    sudah: set[tuple[str, int]] = set()
    if not JOURNAL.is_file():
        return kandidat, sudah
    with JOURNAL.open(encoding="utf-8", errors="replace") as fh:
        for baris in fh:
            baris = baris.strip()
            if not baris:
                continue
            try:
                d = json.loads(baris)
            except Exception:
                continue
            kind = d.get("kind")
            if kind == "candidate":
                kandidat.append(d)
            elif kind == "label":
                cid = str(d.get("candidate_id") or "")
                try:
                    hz = int(d.get("horizon_s") or 0)
                except Exception:
                    hz = 0
                if cid and hz:
                    sudah.add((cid, hz))
    return kandidat, sudah


def _wakil(kandidat: list[dict]) -> list[dict]:
    """Satu kandidat per dedup_key — pengamatan, bukan pengulangan."""
    terpilih: dict[str, dict] = {}
    for d in kandidat:
        kunci = str(d.get("dedup_key") or "")
        if not kunci:
            # Baris lama (sebelum dedup_key ada). Jatuh ke kunci kasar
            # supaya data historis tetap terpakai tanpa menggelembung.
            try:
                ember = int(float(d.get("ts") or 0.0) // 900)
            except Exception:
                ember = 0
            kunci = f"{d.get('pair')}|{d.get('direction')}|{ember}"
        # ambil yang paling awal di ember: paling dekat ke momen sinyal
        lama = terpilih.get(kunci)
        if lama is None or float(d.get("ts") or 0) < float(lama.get("ts") or 0):
            terpilih[kunci] = d
    return list(terpilih.values())


def _harga_pada(lilin: list[dict], target_ts: float) -> float | None:
    """Harga close lilin terdekat dengan target, atau None kalau terlalu jauh."""
    terdekat = None
    jarak_min = None
    for c in lilin:
        jarak = abs(float(c.get("ts") or 0.0) - target_ts)
        if jarak_min is None or jarak < jarak_min:
            jarak_min, terdekat = jarak, c
    if terdekat is None or jarak_min is None or jarak_min > TOLERANSI_S:
        return None
    harga = float(terdekat.get("close") or 0.0)
    return harga if harga > 0 else None


def forward_return_pct(ref: float, harga: float, direction: str) -> float | None:
    """
    Return kontrafaktual, sudah disesuaikan arah.

    Short menang saat harga TURUN. Tanpa koreksi ini label untuk short
    terbalik tandanya, dan model akan diajari justru kebalikan dari yang
    benar — kesalahan yang tidak akan terlihat di angka agregat mana pun.
    """
    try:
        ref = float(ref)
        harga = float(harga)
    except Exception:
        return None
    if ref <= 0 or harga <= 0:
        return None
    fwd = (harga - ref) / ref * 100.0
    if str(direction or "").lower().startswith("short"):
        fwd = -fwd
    return round(fwd, 4)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args()

    horizons = _horizons()
    sekarang = time.time()
    kandidat, sudah = _baca_jurnal()
    wakil = _wakil(kandidat)

    if a.status:
        print(f"  jurnal        : {len(kandidat)} kandidat")
        print(f"  wakil (dedupe): {len(wakil)}")
        print(f"  label ada     : {len(sudah)}")
        print(f"  horizon       : {horizons}")
        if kandidat:
            umur = (sekarang - float(kandidat[-1].get('ts') or 0)) / 60.0
            print(f"  kandidat baru : {umur:.0f} menit lalu")
        return 0

    # ── Kumpulkan pekerjaan: (kandidat, horizon) yang sudah matang ──
    tugas: list[tuple[dict, int]] = []
    for d in wakil:
        cid = str(d.get("candidate_id") or "")
        try:
            ts = float(d.get("ts") or 0.0)
            ref = float(d.get("entry_price") or 0.0)
        except Exception:
            continue
        if not cid or ts <= 0 or ref <= 0:
            continue
        if sekarang - ts > MAKS_UMUR_S:
            continue
        for hz in horizons:
            if (cid, hz) in sudah:
                continue
            if sekarang < ts + hz:
                continue          # horizonnya belum lewat — belum ada jawaban
            tugas.append((d, hz))

    if not tugas:
        print("  tidak ada kandidat yang matang untuk dilabeli.")
        return 0

    per_pair: dict[str, list[tuple[dict, int]]] = defaultdict(list)
    for d, hz in tugas:
        per_pair[str(d.get("pair") or "")].append((d, hz))
    per_pair.pop("", None)

    urut = sorted(per_pair.items(), key=lambda kv: -len(kv[1]))[:MAKS_PAIR]
    print(f"  tugas         : {len(tugas)} label · {len(per_pair)} pair "
          f"(diproses {len(urut)} pair)")

    if a.dry_run or not a.run:
        for pair, items in urut[:10]:
            print(f"    {pair:14} {len(items)} label menunggu")
        print("\n  (dry-run — tidak menulis)")
        return 0

    from core.ai_journal import get_ai_journal
    from core.analytics.counterfactual_export import fetch_klines_range

    aj = get_ai_journal()
    if not aj.enabled:
        print("  AI_JOURNAL_ENABLED=0 — tidak menulis apa pun.")
        return 1

    ditulis = 0
    dilewati = 0
    for pair, items in urut:
        awal = min(float(d.get("ts") or 0) for d, _ in items)
        akhir = max(float(d.get("ts") or 0) + hz for d, hz in items)
        lilin = fetch_klines_range(pair, awal - 3600, min(akhir + 3600, sekarang))
        if not lilin:
            dilewati += len(items)
            continue
        for d, hz in items:
            ts = float(d.get("ts") or 0.0)
            ref = float(d.get("entry_price") or 0.0)
            harga = _harga_pada(lilin, ts + hz)
            fwd = None if harga is None else forward_return_pct(
                ref, harga, str(d.get("direction") or "")
            )
            if fwd is None:
                dilewati += 1
                continue
            ok = aj.on_label(
                candidate_id=str(d.get("candidate_id")),
                horizon_s=int(hz),
                fwd_return_pct=fwd,
                price_at_horizon=harga,
                reference_price=ref,
                note="kontrafaktual: hasil seandainya kandidat diambil",
            )
            ditulis += int(bool(ok))
        time.sleep(0.15)          # sopan ke endpoint publik

    print(f"\n  ditulis  : {ditulis} label")
    print(f"  dilewati : {dilewati} (harga tidak tersedia — dicoba lagi nanti)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
