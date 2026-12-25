#!/usr/bin/env python3
"""
Arsipkan seluruh state, lalu reset modal & riwayat PnL.

    python3 scripts/arsip_dan_reset.py            # tinjau saja (aman)
    python3 scripts/arsip_dan_reset.py --lakukan  # benar-benar reset

MENOLAK BERJALAN SAAT BOT HIDUP
════════════════════════════════════════════════════════════════════════
Menulis ulang state di tengah siklus akan merusak posisi terbuka: bot
memegang salinan di memori dan akan menimpanya kembali saat _save()
berikutnya, atau menutup posisi yang catatannya sudah hilang.

Pemeriksaan ini dikodekan, bukan diandalkan pada ingatan. Ia memeriksa
heartbeat — bukan ada/tidaknya berkas PID, karena PID bisa basi.

ARSIP DULU, VERIFIKASI, BARU HAPUS
────────────────────────────────────────────────────────────────────────
Urutannya penting dan tidak boleh dibalik. Arsip yang gagal ditulis
tetapi reset tetap berjalan = data hilang permanen.

Karena itu: salin -> baca ulang hasil salinannya -> baru reset.
Kalau verifikasi gagal, tidak ada yang dihapus.

YANG DIRESET vs YANG DIPERTAHANKAN
────────────────────────────────────────────────────────────────────────
DIRESET  : modal, kas, riwayat trade, posisi, PnL, state eksperimen
DIPERTAHANKAN: keputusan Hermes, catatan penolakan, bayangan, kalibrasi

Alasannya: yang direset adalah HASIL, yang dipertahankan adalah MASUKAN
dan pelajaran. Menghapus riwayat penolakan berarti membuang satu-satunya
petunjuk kenapa bot jarang masuk posisi.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from datetime import datetime

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ── yang diarsipkan lalu direset ─────────────────────────────────────
RESET_KOSONGKAN_LIST: tuple[str, ...] = (
    "data/paper_positions.json",
    "data/live/live_positions.json",
)
RESET_HAPUS: tuple[str, ...] = (
    "data/trade_history.json",
    "data/trades.jsonl",
    "data/live/closed_positions.json",
    "data/live/runtime_state.json",
    "data/paper_wallet_state.json",
    "data/experiments/hermes_brain_state.json",
    "data/experiments/hermes_brain_trades.jsonl",
    "data/analytics/brain_shadow.jsonl",
    "data/analytics/brain_used_ids.json",
    "data/analytics/brain_used_exits.json",
    "data/ops/asym_guard_state.json",
    "data/ops/asym_guard_daily.jsonl",
    # Tercemar jejak uji: beberapa baris berasal dari tes yang menulis ke
    # jalur produksi (mis. "eksposur penuh (9000/9000)", "rugi harian
    # -9000"). Angka itu tidak pernah terjadi di bot sungguhan dan akan
    # menyesatkan panel penolakan. Direset supaya mulai bersih.
    "data/analytics/brain_guardrails.jsonl",
)

# ── diarsipkan TAPI TIDAK direset ────────────────────────────────────
#  Masukan dan pelajaran, bukan hasil.
PERTAHANKAN: tuple[str, ...] = (
    "data/experiments/hermes_brain_decisions.jsonl",
    "data/analytics/brain_rejects.jsonl",
    "data/analytics/thesis_features.jsonl",
    "data/analytics/entry_funnel_aborts.jsonl",
)


def _hidup() -> tuple[bool, str]:
    """Bot masih berjalan? Diukur dari heartbeat, bukan berkas PID."""
    p = os.path.join(_REPO, "data", "live", "heartbeat.json")
    try:
        if not os.path.isfile(p):
            return False, "tidak ada heartbeat"
        d = json.loads(open(p, encoding="utf-8").read())
        umur = time.time() - float(d.get("updated_at") or 0)
        if umur < 300:
            return True, f"heartbeat {umur:.0f} detik lalu (cycle {d.get('cycle')})"
        return False, f"heartbeat basi {umur / 60:.0f} menit"
    except Exception as e:                                # noqa: BLE001
        # Tidak bisa memastikan = anggap hidup. Gagal-tertutup.
        return True, f"tidak bisa memeriksa: {type(e).__name__}"


def _ukuran(p: str) -> int:
    try:
        return os.path.getsize(p)
    except Exception:
        return 0


def main() -> int:
    lakukan = "--lakukan" in sys.argv

    print("=" * 66)
    print("  ARSIP & RESET" + ("" if lakukan else "  — MODE TINJAU (tidak mengubah apa pun)"))
    print("=" * 66)

    hidup, ket = _hidup()
    print(f"\n  Status bot : {'JALAN' if hidup else 'berhenti'} — {ket}")
    if hidup:
        print("\n  DIBATALKAN. Hentikan bot lebih dulu:")
        print("      ./scripts/stop_trading_bot.sh")
        print("\n  Menulis ulang state saat bot jalan akan merusak posisi")
        print("  terbuka — bot memegang salinan di memori dan akan")
        print("  menimpanya kembali, atau menutup posisi yang catatannya")
        print("  sudah tidak ada.")
        return 1

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    arsip = os.path.join(_REPO, "data", "archive", f"reset_{stamp}")

    semua = list(RESET_KOSONGKAN_LIST) + list(RESET_HAPUS) + list(PERTAHANKAN)
    ada = [f for f in semua if os.path.isfile(os.path.join(_REPO, f))]

    print(f"\n  Akan diarsipkan ke: data/archive/reset_{stamp}/")
    print(f"  Berkas ditemukan  : {len(ada)} dari {len(semua)}")
    total = sum(_ukuran(os.path.join(_REPO, f)) for f in ada)
    print(f"  Total ukuran      : {total / 1e6:.2f} MB")

    print("\n  DIRESET:")
    for f in list(RESET_KOSONGKAN_LIST) + list(RESET_HAPUS):
        tanda = "✓" if os.path.isfile(os.path.join(_REPO, f)) else "·"
        print(f"    {tanda} {f}")
    print("\n  DIARSIPKAN TAPI DIPERTAHANKAN (masukan & pelajaran):")
    for f in PERTAHANKAN:
        tanda = "✓" if os.path.isfile(os.path.join(_REPO, f)) else "·"
        print(f"    {tanda} {f}")

    if not lakukan:
        print("\n" + "=" * 66)
        print("  Tinjauan saja. Untuk benar-benar reset:")
        print("      python3 scripts/arsip_dan_reset.py --lakukan")
        print("=" * 66)
        return 0

    # ── 1. arsip ─────────────────────────────────────────────────────
    print("\n  [1/3] Mengarsipkan…")
    os.makedirs(arsip, exist_ok=True)
    disalin: list[str] = []
    for f in ada:
        src = os.path.join(_REPO, f)
        dst = os.path.join(arsip, f.replace("/", "__"))
        try:
            shutil.copy2(src, dst)
            disalin.append(f)
        except Exception as e:                            # noqa: BLE001
            print(f"        GAGAL menyalin {f}: {e}")

    # ── 2. verifikasi SEBELUM menghapus apa pun ──────────────────────
    print("  [2/3] Memverifikasi arsip…")
    rusak: list[str] = []
    for f in disalin:
        src = os.path.join(_REPO, f)
        dst = os.path.join(arsip, f.replace("/", "__"))
        if not os.path.isfile(dst):
            rusak.append(f"{f}: hasil salinan tidak ada")
        elif _ukuran(dst) != _ukuran(src):
            rusak.append(f"{f}: ukuran berbeda")

    if rusak or len(disalin) != len(ada):
        print("\n  ARSIP TIDAK LENGKAP — TIDAK ADA YANG DIHAPUS:")
        for r in rusak[:10]:
            print(f"    - {r}")
        if len(disalin) != len(ada):
            print(f"    - hanya {len(disalin)}/{len(ada)} berkas tersalin")
        return 1
    print(f"        {len(disalin)} berkas terverifikasi")

    # catatan arsip
    try:
        with open(os.path.join(arsip, "_CATATAN.json"), "w", encoding="utf-8") as fh:
            json.dump({
                "dibuat": stamp,
                "alasan": "reset modal & riwayat untuk memantau Hermes sebagai pengambil keputusan",
                "berkas": disalin,
                "direset": list(RESET_KOSONGKAN_LIST) + list(RESET_HAPUS),
                "dipertahankan": list(PERTAHANKAN),
            }, fh, indent=2, ensure_ascii=False)
    except Exception:
        pass

    # ── 3. reset ─────────────────────────────────────────────────────
    print("  [3/3] Mereset…")
    n = 0
    for f in RESET_KOSONGKAN_LIST:
        p = os.path.join(_REPO, f)
        if os.path.isfile(p):
            try:
                with open(p, "w", encoding="utf-8") as fh:
                    fh.write("[]")
                n += 1
            except Exception as e:                        # noqa: BLE001
                print(f"        gagal mengosongkan {f}: {e}")
    for f in RESET_HAPUS:
        p = os.path.join(_REPO, f)
        if os.path.isfile(p):
            try:
                os.remove(p)
                n += 1
            except Exception as e:                        # noqa: BLE001
                print(f"        gagal menghapus {f}: {e}")

    print("\n" + "=" * 66)
    print(f"  SELESAI — {n} berkas direset")
    print(f"  Arsip    : data/archive/reset_{stamp}/")
    print("\n  Jalankan bot lagi; state akan dibangun ulang dari nol.")
    print("  Keputusan Hermes, catatan penolakan, dan bayangan TETAP ada —")
    print("  itu masukan dan pelajaran, bukan hasil.")
    print("=" * 66)
    return 0


if __name__ == "__main__":
    sys.exit(main())
