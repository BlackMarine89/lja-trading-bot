#!/usr/bin/env python3
"""
VONIS untuk imbalance orderbook sebagai sumber tesis (22 Sep 2026).

Dijalankan setelah perekam mengumpulkan data:

    python3 scripts/analyze_thesis_features.py

DUA PERTANYAAN, DIJAWAB BERURUTAN
════════════════════════════════════════════════════════════════════════
TAHAP 1 — APAKAH FITURNYA PUNYA VARIASI?
    Funding gugur DI SINI: 19 nilai unik, 84,8% persis di baseline bursa.
    Fitur tanpa variasi tidak bisa memisahkan apa pun, dan tidak perlu
    diuji lebih jauh. Ini pemeriksaan termurah, jadi didahulukan.

TAHAP 2 — APAKAH VARIASINYA BERHUBUNGAN DENGAN HASIL?
    Join ke trade_history lewat pair + waktu, lalu bandingkan hasil
    trade di imbalance tinggi vs rendah. Pakai Welch t-test (varians
    tidak diasumsikan sama) dan HITUNG DAYA STATISTIK.

KENAPA "TIDAK SIGNIFIKAN" TIDAK SAMA DENGAN "TIDAK ADA EDGE"
────────────────────────────────────────────────────────────────────────
Dengan n kecil, apa pun akan terlihat tidak signifikan. Skrip ini
melaporkan n minimum yang dibutuhkan untuk mendeteksi efek sebesar yang
terlihat. Kalau n sekarang jauh di bawah itu, jawabannya BUKAN "gagal"
melainkan "BELUM CUKUP DATA" — dua hal yang sangat berbeda, dan yang
kedua tidak boleh dipakai untuk membenarkan pemasangan gerbang.

YANG SENGAJA TIDAK DILAKUKAN
────────────────────────────────────────────────────────────────────────
 * Tidak menyaring trade berdasarkan hasilnya. Filter satu sisi (mis.
   "buang yang pnl<0") secara struktural hanya bisa membuang kerugian
   dan menciptakan bias ke atas. Itu sudah pernah terjadi di sini:
 * Tidak memilih ambang terbaik lalu melaporkan p-value-nya seolah
   ambang itu ditentukan di muka. Ambang diuji di train, dilaporkan di
   test.
"""

from __future__ import annotations

import json
import math
import os
import statistics
import sys
from datetime import datetime as _dt


def _to_ts(v) -> float:
    """Konversi opened_at/closed_at ke unix timestamp.
    trade_history.json: STRING '2026-09-22 13:04:42'
    trades.jsonl: FLOAT 1790057082.39
    H11 (22 Sep 2026): fix 0 terjodohkan karena float() gagal pada string.
    """
    if v is None:
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            pass
        try:
            return _dt.strptime(v, "%Y-%m-%d %H:%M:%S").timestamp()
        except Exception:
            pass
    return 0.0


_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_FEAT = os.path.join(_REPO, "data", "analytics", "thesis_features.jsonl")
_TRADES = os.path.join(_REPO, "data", "trade_history.json")

JOIN_WINDOW_S = 180.0      # kandidat dinilai -> posisi terbuka
MIN_PER_GROUP = 20


def _load_features() -> list[dict]:
    if not os.path.isfile(_FEAT):
        return []
    rows = []
    with open(_FEAT, encoding="utf-8") as fh:
        for line in fh:
            try:
                rows.append(json.loads(line))
            except Exception:
                continue
    return rows


def _load_trades() -> list[dict]:
    if not os.path.isfile(_TRADES):
        return []
    try:
        d = json.load(open(_TRADES, encoding="utf-8"))
    except Exception:
        return []
    return d if isinstance(d, list) else (d.get("trades") or [])


def _welch(a: list[float], b: list[float]) -> tuple[float, float]:
    """(t, p-dua-sisi perkiraan). Varians TIDAK diasumsikan sama."""
    if len(a) < 2 or len(b) < 2:
        return 0.0, 1.0
    ma, mb = statistics.mean(a), statistics.mean(b)
    va, vb = statistics.variance(a), statistics.variance(b)
    se = math.sqrt(va / len(a) + vb / len(b))
    if se <= 0:
        return 0.0, 1.0
    t = (ma - mb) / se
    # aproksimasi normal; cukup untuk keputusan lolos/tidak
    p = 2 * (1 - 0.5 * (1 + math.erf(abs(t) / math.sqrt(2))))
    return t, p


def _n_dibutuhkan(a: list[float], b: list[float]) -> int:
    """n per kelompok untuk daya 80% pada efek sebesar yang terlihat."""
    if len(a) < 2 or len(b) < 2:
        return 0
    ma, mb = statistics.mean(a), statistics.mean(b)
    va, vb = statistics.variance(a), statistics.variance(b)
    sp = math.sqrt((va + vb) / 2)
    if sp <= 0 or abs(ma - mb) <= 0:
        return 0
    d = abs(ma - mb) / sp
    return int(math.ceil(16 / (d * d)))        # 2*(1.96+0.84)^2 ~= 16


def tahap1(rows: list[dict]) -> bool:
    print("\n" + "=" * 68)
    print("TAHAP 1 — APAKAH FITURNYA PUNYA VARIASI?")
    print("=" * 68)
    if not rows:
        print("  belum ada data. Jalankan bot dulu, lalu ulangi.")
        return False

    v = [float(r["ob_imbalance"]) for r in rows if r.get("ob_imbalance") is not None]
    print(f"  baris terekam          : {len(rows)}")
    print(f"  punya orderbook valid  : {len(v)}  ({len(v)/max(len(rows),1)*100:.1f}%)")
    print(f"  pair unik              : {len({r.get('pair') for r in rows})}")

    if len(v) < MIN_PER_GROUP:
        print(f"\n  BELUM CUKUP (perlu >= {MIN_PER_GROUP}). Bukan gagal — belum selesai.")
        return False

    unik = len({round(x, 4) for x in v})
    q = statistics.quantiles(v, n=10)
    print(f"\n  nilai unik             : {unik}")
    print(f"  p10 / median / p90     : {q[0]:.3f} / {statistics.median(v):.3f} / {q[8]:.3f}")
    print(f"  tekanan beli (>1,2)    : {sum(1 for x in v if x > 1.2)/len(v)*100:.1f}%")
    print(f"  seimbang (0,8–1,2)     : {sum(1 for x in v if 0.8 <= x <= 1.2)/len(v)*100:.1f}%")
    print(f"  tekanan jual (<0,8)    : {sum(1 for x in v if x < 0.8)/len(v)*100:.1f}%")

    # Pembanding langsung ke funding, yang gugur di tahap ini.
    fv = [float(r["funding"]) for r in rows if r.get("funding") is not None]
    if fv:
        print(f"\n  [pembanding] funding unik: {len({round(x,8) for x in fv})} "
              f"dari {len(fv)}  <- yang ini gugur di tahap 1")

    rentang = q[8] - q[0]
    if unik < 20 or rentang < 0.1:
        print("\n  VONIS: DATAR. Fitur ini tidak memisahkan apa pun — sama seperti")
        print("         funding. Jangan dijadikan gerbang. Matikan perekamnya.")
        return False
    print("\n  VONIS: BERVARIASI. Lanjut ke tahap 2.")
    return True


def tahap2(rows: list[dict], trades: list[dict]) -> None:
    print("\n" + "=" * 68)
    print("TAHAP 2 — APAKAH VARIASINYA BERHUBUNGAN DENGAN HASIL?")
    print("=" * 68)

    if not trades:
        print("  trade_history kosong. Tidak ada hasil untuk dijodohkan.")
        return

    # index fitur per pair
    per_pair: dict[str, list[dict]] = {}
    for r in rows:
        if r.get("ob_imbalance") is None:
            continue
        per_pair.setdefault(str(r.get("pair") or ""), []).append(r)

    joined: list[tuple[float, float]] = []     # (imbalance, pnl_pct)
    for t in trades:
        pair = str(t.get("pair") or "")
        op = t.get("opened_at")
        pnl = t.get("pnl_pct")
        if not pair or op is None or pnl is None:
            continue
        # H11 (22 Sep 2026): opened_at bisa STRING atau FLOAT
        op = _to_ts(op)
        try:
            pnl = float(pnl)
        except (TypeError, ValueError):
            continue
        if op <= 0:
            continue
        best, bestdt = None, 1e18
        for r in per_pair.get(pair, []):
            dt = abs(float(r.get("ts") or 0) - op)
            if dt < bestdt:
                best, bestdt = r, dt
        if best is not None and bestdt <= JOIN_WINDOW_S:
            joined.append((float(best["ob_imbalance"]), pnl))

    print(f"  trade selesai          : {len(trades)}")
    print(f"  berhasil dijodohkan    : {len(joined)}  (jendela {JOIN_WINDOW_S:.0f} detik)")

    if len(joined) < MIN_PER_GROUP * 2:
        print(f"\n  BELUM CUKUP untuk divonis (perlu >= {MIN_PER_GROUP*2} trade terjodoh).")
        print("  Ini BUKAN 'tidak ada edge'. Ini 'belum ada data'. Biarkan bot jalan.")
        return

    med = statistics.median(x for x, _ in joined)
    tinggi = [p for x, p in joined if x > med]
    rendah = [p for x, p in joined if x <= med]

    if len(tinggi) < MIN_PER_GROUP or len(rendah) < MIN_PER_GROUP:
        print("\n  Pembagian timpang; belum layak divonis.")
        return

    t_stat, p = _welch(tinggi, rendah)
    print(f"\n  imbalance TINGGI (>{med:.3f}) : n={len(tinggi):4d}  "
          f"rata2 pnl {statistics.mean(tinggi):+.3f}%  "
          f"menang {sum(1 for x in tinggi if x > 0)/len(tinggi)*100:.1f}%")
    print(f"  imbalance RENDAH (<={med:.3f}): n={len(rendah):4d}  "
          f"rata2 pnl {statistics.mean(rendah):+.3f}%  "
          f"menang {sum(1 for x in rendah if x > 0)/len(rendah)*100:.1f}%")
    print(f"\n  Welch t = {t_stat:+.3f}   p = {p:.4f}")

    butuh = _n_dibutuhkan(tinggi, rendah)
    print(f"  n per kelompok untuk daya 80% pada efek ini: {butuh}")
    print(f"  n sekarang: {min(len(tinggi), len(rendah))}")

    if p < 0.05:
        print("\n  VONIS: SIGNIFIKAN pada sampel ini.")
        print("  JANGAN langsung pasang gerbang. Ini satu tes pada satu periode;")
        print("  ulangi di potongan waktu terpisah dulu (train/test), dan ingat")
        print("  bahwa fee sudah memakan ~0,11% per putaran.")
    elif butuh and min(len(tinggi), len(rendah)) < butuh:
        print("\n  VONIS: BELUM BISA DIPUTUSKAN — sampel masih di bawah ambang daya.")
        print("  Biarkan bot mengumpulkan data. Jangan ubah apa pun karena ini.")
    else:
        print("\n  VONIS: TIDAK ADA HUBUNGAN, dan sampel sudah cukup untuk bilang begitu.")
        print("  Imbalance orderbook bukan sumber tesis. Katakan apa adanya dan")
        print("  jangan bangun gerbang di atasnya.")


def main() -> int:
    rows = _load_features()
    print("\nVONIS FITUR TESIS — imbalance orderbook")
    print(f"sumber: {_FEAT}")
    if tahap1(rows):
        tahap2(rows, _load_trades())
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
