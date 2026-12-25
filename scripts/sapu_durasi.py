#!/usr/bin/env python3
"""
SAPU DURASI — apakah bot rugi karena terlalu sering keluar-masuk?

═══════════════════════════════════════════════════════════════════════
KOREKSI YANG MEMICU SKRIP INI
═══════════════════════════════════════════════════════════════════════
Return beli-dan-tahan sepanjang jendela tidak setara dengan return per
trade berdurasi 24 jam. Seperti membandingkan gaji sebulan dengan gaji
sehari.

Skrip ini menormalkan semuanya ke RETURN PER HARI, lalu menyapu durasi
tahan — bukan lebar pita.

═══════════════════════════════════════════════════════════════════════
PERTANYAAN YANG DIJAWAB
═══════════════════════════════════════════════════════════════════════
Bot memegang posisi berjam-jam lalu keluar. Beli-dan-tahan tidak pernah
keluar. Di antara keduanya ada seluruh spektrum durasi.

    Untuk kandidat yang sama, berapa return PER HARI kalau ditahan
    6 jam / 12 jam / 1 hari / 2 hari / 3 hari / 7 hari?

Kalau kurvanya naik seiring durasi, maka masalahnya memang "terlalu sering
keluar" dan obatnya lebih sedikit trade dengan holding lebih panjang.
Kalau datar atau turun, hipotesis itu gugur — dan saya salah.

Stop tetap dipasang di setiap varian; ini menguji DURASI, bukan
menghilangkan manajemen risiko.

═══════════════════════════════════════════════════════════════════════
YANG TETAP HARUS DIINGAT
═══════════════════════════════════════════════════════════════════════
Jendela sampel ini pasar NAIK. Durasi panjang akan SELALU menang di pasar
naik — itu aritmatika, bukan penemuan. Kurva ini hanya berarti kalau
dibandingkan dengan kurva yang sama di rezim turun.

CARA PAKAI:
  .venv/bin/python3 scripts/sapu_durasi.py --dry-run
  .venv/bin/python3 scripts/sapu_durasi.py --run
  .venv/bin/python3 scripts/sapu_durasi.py --run --stop 5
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
KELUARAN = ROOT / "data" / "analytics" / "sapu_durasi.jsonl"
BIAYA_PCT = float(os.getenv("KALIBRASI_BIAYA_PCT", "0.2"))

# Durasi tahan (jam). Dari lebih pendek dari bot sekarang sampai sepekan.
DURASI_JAM = [6, 12, 24, 48, 72, 168]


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


def tahan(lilin, ts, ref, horizon_s, stop_pct):
    """
    Tahan posisi sampai stop kena atau horizon habis.

    Return (hasil_pct, jam_tertahan) — jam_tertahan penting karena posisi
    yang kena stop lebih awal TIDAK memakai seluruh horizonnya, dan
    menormalkan pakai horizon penuh akan melebih-lebihkan return hariannya.
    """
    if ref <= 0:
        return None, None
    stop_harga = ref * (1.0 - stop_pct / 100.0)
    dipakai = [c for c in lilin if ts <= float(c.get("ts") or 0) <= ts + horizon_s]
    if not dipakai:
        return None, None
    for c in dipakai:
        lo = float(c.get("low") or 0.0)
        if lo > 0 and lo <= stop_harga:
            jam = max(0.25, (float(c["ts"]) - ts) / 3600.0)
            return -stop_pct, jam
    p = float(dipakai[-1].get("close") or 0.0)
    if p <= 0:
        return None, None
    jam = max(0.25, (float(dipakai[-1]["ts"]) - ts) / 3600.0)
    return (p - ref) / ref * 100.0, jam


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--stop", type=float, default=3.0)
    ap.add_argument("--maks-pair", type=int, default=25)
    a = ap.parse_args()

    sekarang = time.time()
    maks_h = max(DURASI_JAM) * 3600
    per_pair = defaultdict(list)
    for d in _wakil():
        pr = str(d.get("pair") or "")
        try:
            ts, ref = float(d.get("ts") or 0), float(d.get("entry_price") or 0)
        except Exception:
            continue
        if pr and ts > 0 and ref > 0 and sekarang >= ts + maks_h:
            per_pair[pr].append((ts, ref))

    urut = sorted(per_pair.items(), key=lambda kv: -len(kv[1]))[:a.maks_pair]
    n = sum(len(v) for _, v in urut)
    print(f"  kandidat  : {n:,} di {len(urut)} pair")
    print(f"  stop      : {a.stop}% · durasi diuji: {DURASI_JAM} jam")
    print(f"  (hanya kandidat berumur >= {max(DURASI_JAM)} jam yang dipakai)")
    if a.dry_run or not a.run:
        print("\n  (dry-run — tidak menulis)")
        return 0
    if not urut:
        print("\n  Tidak ada kandidat cukup tua. Butuh umur >= 7 hari.")
        return 0

    from core.analytics.counterfactual_export import fetch_klines_range

    kumpul = {h: [] for h in DURASI_JAM}
    bnh_harian = []

    for pair, items in urut:
        lo = min(t for t, _ in items)
        hi = max(t for t, _ in items)
        lilin = lp.ambil_lilin(fetch_klines_range, pair, lo - lp.LILIN_S,
                               min(hi + maks_h + lp.LILIN_S, sekarang))
        if not lilin:
            continue
        # beli-dan-tahan pair ini, dinormalkan per hari
        try:
            c0 = min(lilin, key=lambda c: abs(float(c["ts"]) - lo))
            c1 = min(lilin, key=lambda c: abs(float(c["ts"]) - (hi + maks_h)))
            p0, p1 = float(c0["close"]), float(c1["close"])
            hari = max(0.5, (float(c1["ts"]) - float(c0["ts"])) / 86400.0)
            if p0 > 0 and p1 > 0:
                bnh_harian.append(((p1 - p0) / p0 * 100.0) / hari)
        except Exception:
            pass
        for ts, ref in items:
            for h in DURASI_JAM:
                r, jam = tahan(lilin, ts, ref, h * 3600, a.stop)
                if r is not None and jam:
                    kumpul[h].append((r, jam))

    print()
    print("=" * 78)
    print(f"SAPU DURASI · stop {a.stop}% · SEMUA DINORMALKAN PER HARI")
    print("=" * 78)
    print(f"  {'durasi':<10}{'n':>7}{'per trade':>12}{'rata jam':>11}"
          f"{'/hari*':>11}{'median':>11}{'menang%':>9}")
    print("  " + "-" * 74)

    baris = []
    for h in DURASI_JAM:
        v = kumpul[h]
        if not v:
            continue
        rata = sum(x for x, _ in v) / len(v)
        jam_rata = sum(j for _, j in v) / len(v)

        # ── NORMALISASI: RASIO JUMLAH, BUKAN RATA-RATA RASIO ─────────
        #
        # Versi pertama menghitung mean((x_i / j_i) * 24). Itu SALAH, dan
        # salahnya menghasilkan angka yang terlihat masuk akal:
        #
        #   trade kena stop -3% dalam 15 menit
        #     -> (-3 / 0,25) * 24 = -288% per hari
        #
        # Satu trade seperti itu menenggelamkan rata-rata puluhan trade
        # lain. Dan makin panjang horizonnya makin banyak yang kena stop
        # (win% 60% -> 40%), jadi kolomnya makin negatif seiring durasi.
        # Seluruh pola "makin panjang makin buruk" ternyata artefak
        # ekstrapolasi, bukan temuan pasar.
        #
        # Gejalanya mencolok kalau diperiksa: per-trade POSITIF sementara
        # per-hari NEGATIF. Return positif dibagi waktu positif tidak
        # mungkin negatif — itu tanda rumusnya, bukan datanya.
        #
        # Yang benar: jumlahkan return, jumlahkan waktu, baru bagi.
        # (mean of ratios != ratio of means; untuk data seperti ini yang
        # kedua yang punya arti.)
        total_r = sum(x for x, _ in v)
        total_j = sum(j for _, j in v)
        harian = (total_r / total_j * 24.0) if total_j > 0 else 0.0

        # Median dari return per-hari per trade sebagai pemeriksa ketahanan:
        # kalau ia jauh dari nilai agregat, distribusinya berekor berat dan
        # angka mana pun harus dibaca hati-hati.
        _per = sorted((x / j) * 24.0 for x, j in v if j > 0)
        med = _per[len(_per) // 2] if _per else 0.0

        menang = sum(1 for x, _ in v if x > 0) / len(v) * 100
        print(f"  {str(h)+' jam':<10}{len(v):>7}{rata:>11.3f}%{jam_rata:>10.1f}j"
              f"{harian:>10.3f}%{med:>10.3f}%{menang:>8.1f}%")
        baris.append({"durasi_jam": h, "stop_pct": a.stop, "n": len(v),
                      "per_trade_pct": round(rata, 4),
                      "jam_rata": round(jam_rata, 2),
                      "per_hari_pct": round(harian, 4),
                      "median_per_hari_pct": round(med, 4),
                      "menang_pct": round(menang, 2), "ts": time.time()})
        # Penjaga aritmatika: tanda per-trade dan per-hari WAJIB sama.
        # Kalau tidak, rumusnya rusak — bukan pasarnya.
        if rata * harian < 0:
            print(f"    ⚠ TANDA BERBEDA pada {h} jam — rumus normalisasi "
                  f"rusak, jangan percayai baris ini.")

    KELUARAN.parent.mkdir(parents=True, exist_ok=True)
    with KELUARAN.open("a", encoding="utf-8") as out:
        for b in baris:
            out.write(json.dumps(b, ensure_ascii=False) + "\n")

    print()
    print("  * /hari = laju SAAT MODAL DIPEGANG, bukan per hari kalender.")
    print("    Trade 6 jam yang menghasilkan +1,4% dalam 5 jam memang tumbuh")
    print("    dengan laju ~6,6%/hari — TAPI hanya selama 5 jam itu. Sisa")
    print("    19 jam modalnya menganggur dan menghasilkan NOL.")

    if bnh_harian:
        bnh = sum(bnh_harian) / len(bnh_harian)
        print()
        print(f"  BELI-DAN-TAHAN: {bnh:+.3f}% per hari KALENDER "
              f"({len(bnh_harian)} pair)")
        print("  Ia dipegang 100% waktu, jadi laju dan kalendernya sama.")
        print()
        print("  ⚠ JANGAN bandingkan kolom /hari dengan angka ini secara")
        print("    langsung. Untuk setara, kalikan dulu dengan fraksi waktu")
        print("    modal benar-benar terpakai:")
        print()
        print(f"    {'durasi':<10}{'/hari*':>10}{'x50% aktif':>13}"
              f"{'x80% aktif':>13}{'vs B&H(80%)':>13}")
        for b in baris:
            h = b["per_hari_pct"]
            print(f"    {str(b['durasi_jam'])+' jam':<10}{h:>9.2f}%"
                  f"{h*0.5:>12.2f}%{h*0.8:>12.2f}%"
                  f"{(h*0.8-bnh):>+12.2f}%")
        print()
        print("    Fraksi aktif bot bisa tinggi (util modal),")
        print("    TAPI itu saat buku penuh. Durasi 6 jam menuntut ~4 entri")
        print("    baru per slot per hari; bot ini sering menghasilkan NOL")
        print("    kandidat seharian. Fraksi aktif yang realistis untuk")
        print("    strategi 6 jam belum pernah diukur — dan tanpa itu,")
        print("    keunggulannya tidak bisa diklaim.")

    print()
    print("  ⚠ Jendela ini pasar NAIK. Durasi panjang SELALU menang di pasar")
    print("    naik — aritmatika, bukan penemuan. Kurva ini baru berarti kalau")
    print("    dibandingkan dengan kurva yang sama di rezim turun.")
    print()
    print("  Biaya bolak-balik belum dikurangkan dari kolom PER HARI: trade")
    print(f"  pendek membayar {BIAYA_PCT}% lebih sering, jadi keunggulan durasi")
    print("  panjang di dunia nyata LEBIH besar dari yang tertulis di sini.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
