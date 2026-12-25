#!/usr/bin/env python3
"""
Reset modal/posisi/PnL ke baseline — TANPA menghapus riwayat trade dan pelajaran bot.

    python3 scripts/reset_baseline_pnl.py              # tinjau saja (aman)
    python3 scripts/reset_baseline_pnl.py --lakukan    # benar-benar reset
    opsi: --modal 10000   --repo <folder> (untuk uji)

DIRESET (hasil/keadaan uang):
  paper_wallet_state (kas, realized), paper_positions (posisi terbuka & unrealized), realtime_exit_state, capital.json & capital_accounting
  (equity/peak/baseline), risk_state (penghitung rugi beruntun & kunci pair), equity_curve.csv (kurva diarsipkan lalu dimulai baru),
  daily_summary. Ditulis `data/paper_baseline.json` {ts}: penjumlahan PnL (boot, kartu Realized, ringkasan harian) mulai dari sini.
DIPERTAHANKAN UTUH (masukan & pelajaran): trades.jsonl, trade_history.*, trade_ledger, ingatan/pelajaran LLM, v2_memory.db,
  trade_memory, kalibrasi, pengalaman, autopsi, ai_journal, shadow, dll.

MENOLAK BERJALAN SAAT BOT HIDUP (bot memegang salinan di memori dan akan menimpa balik). Arsip dibuat & diverifikasi dulu.
Posisi dikosongkan TANPA dicatat sebagai trade (riwayat tidak bertambah).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ARSIPKAN = (
    "data/paper_wallet_state.json", "data/paper_positions.json", "data/realtime_exit_state.json", "data/capital.json",
    "data/capital_accounting.json", "data/risk_state.json", "data/equity_curve.csv", "data/daily_summary.json",
    "data/paper_baseline.json", "data/trades.jsonl",             # trades.jsonl hanya disalin sebagai jaring pengaman; TIDAK diubah
)


def _hidup(repo: str) -> tuple[bool, str]:
    try:
        out = subprocess.run(["pgrep", "-f", os.path.join(repo, "main.py")], capture_output=True, text=True, timeout=5).stdout.split()
        if out and repo == _REPO:
            return True, f"proses main.py ditemukan (PID {out[0]})"
    except Exception:                                              # noqa: BLE001
        pass
    p = os.path.join(repo, "data", "live", "heartbeat.json")
    try:
        if not os.path.isfile(p):
            return False, "tidak ada heartbeat"
        d = json.load(open(p, encoding="utf-8"))
        umur = time.time() - float(d.get("updated_at") or d.get("ts") or 0)
        return (umur < 300), f"heartbeat {umur:.0f} dtk lalu"
    except Exception as e:                                         # noqa: BLE001
        return True, f"tidak bisa memeriksa: {type(e).__name__}"      # gagal-tertutup


def _tulis(path: str, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def reset(repo: str, modal: float = 10000.0, now: float | None = None, arsip_dir: str | None = None) -> dict:
    now = now or time.time()
    stamp = datetime.fromtimestamp(now).strftime("%Y%m%d_%H%M%S")
    arsip = arsip_dir or os.path.join(repo, "data", "archive", f"reset_baseline_{stamp}")
    os.makedirs(arsip, exist_ok=True)
    ada = [f for f in ARSIPKAN if os.path.isfile(os.path.join(repo, f))]
    for f in ada:                                                   # 1. arsip
        shutil.copy2(os.path.join(repo, f), os.path.join(arsip, f.replace("/", "__")))
    for f in ada:                                                   # 2. verifikasi sebelum mengubah apa pun
        a, b = os.path.join(repo, f), os.path.join(arsip, f.replace("/", "__"))
        if not os.path.isfile(b) or os.path.getsize(a) != os.path.getsize(b):
            raise RuntimeError(f"arsip tidak lengkap: {f} — tidak ada yang diubah")
    D = lambda n: os.path.join(repo, "data", n)                     # noqa: E731
    # 3. reset
    _tulis(D("paper_wallet_state.json"), {"cash_quote": modal, "realized_pnl": 0.0, "starting_balance": modal, "updated_at": now})
    with open(D("paper_positions.json"), "w", encoding="utf-8") as f:
        f.write("[]")
    try:
        rx = json.load(open(D("realtime_exit_state.json"), encoding="utf-8"))
    except Exception:                                              # noqa: BLE001
        rx = {"enabled": True}
    rx.update({"updated_at": now, "active_count": 0, "triggers": []})
    _tulis(D("realtime_exit_state.json"), rx)
    _tulis(D("capital.json"), {"initial_capital": modal, "total_deposit": 0.0, "total_withdraw": 0.0, "last_known_equity": modal, "peak_equity": modal,
                               "total_off_trading": 0.0, "off_trading_balance": 0.0, "off_trading_applied": True, "last_updated": now,
                               "last_updated_str": datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S")})
    try:
        ca = json.load(open(D("capital_accounting.json"), encoding="utf-8"))
    except Exception:                                              # noqa: BLE001
        ca = {"schema_version": 1, "exchange": "bybit", "quote_asset": "USDT"}
    ca.update({"updated_at": now, "starting_capital": modal, "total_deposit": 0.0, "total_withdrawal": 0.0, "net_invested_capital": modal,
               "notes": f"reset_baseline_pnl at {datetime.fromtimestamp(now).strftime('%Y-%m-%d %H:%M:%S')} (riwayat trade dipertahankan)"})
    _tulis(D("capital_accounting.json"), ca)
    try:
        rs = json.load(open(D("risk_state.json"), encoding="utf-8"))
    except Exception:                                              # noqa: BLE001
        rs = {}
    rs.update({"pair_cooldowns": {}, "pair_session_locks": {}, "pair_consecutive_losses": {}, "cooldown_until": 0.0, "consecutive_losses": 0, "saved_at": now})
    _tulis(D("risk_state.json"), rs)
    if os.path.isfile(D("equity_curve.csv")):                       # kurva lama dipindah (bukan dihapus), kurva baru dimulai kosong
        shutil.copy2(D("equity_curve.csv"), D(f"equity_curve_sebelum_reset_{stamp}.csv"))
        open(D("equity_curve.csv"), "w").close()
    if os.path.isfile(D("daily_summary.json")):
        os.remove(D("daily_summary.json"))                          # dibangun ulang dari trade sejak baseline (arsip tersimpan)
    _tulis(D("paper_baseline.json"), {"ts": now, "modal": modal, "dibuat": stamp,
                                      "catatan": "Penjumlahan PnL mulai dari sini; trades.jsonl & pelajaran bot tidak diubah."})
    return {"arsip": arsip, "n_arsip": len(ada), "stamp": stamp}


def main(argv: list[str]) -> int:
    lakukan = "--lakukan" in argv
    repo = _REPO
    modal = 10000.0
    if "--repo" in argv:
        repo = os.path.abspath(argv[argv.index("--repo") + 1])
    if "--modal" in argv:
        modal = float(argv[argv.index("--modal") + 1])
    print("=" * 66 + f"\n  RESET BASELINE PNL" + ("" if lakukan else "  — MODE TINJAU (tidak mengubah apa pun)") + "\n" + "=" * 66)
    hidup, ket = _hidup(repo)
    print(f"\n  Status bot : {'JALAN' if hidup else 'berhenti'} — {ket}")
    if hidup:
        print("\n  DIBATALKAN. Hentikan bot lebih dulu:\n      ./scripts/stop_trading_bot.sh\n  lalu jalankan skrip ini lagi, kemudian nyalakan bot.")
        return 1
    n_tr = 0
    try:
        n_tr = sum(1 for _ in open(os.path.join(repo, "data", "trades.jsonl"), encoding="utf-8"))
    except OSError:
        pass
    print(f"\n  Riwayat trade yang DIPERTAHANKAN: {n_tr} trade (trades.jsonl tidak diubah)")
    print(f"  Modal baru : {modal:,.2f} USDT | realized/unrealized/posisi: 0")
    for f in ARSIPKAN[:-1]:
        print(f"    {'✓' if os.path.isfile(os.path.join(repo, f)) else '·'} {f}")
    if not lakukan:
        print("\n  Tinjauan saja. Untuk benar-benar reset:\n      python3 scripts/reset_baseline_pnl.py --lakukan")
        return 0
    r = reset(repo, modal)
    print(f"\n  SELESAI. Arsip: {os.path.relpath(r['arsip'], repo)} ({r['n_arsip']} berkas)")
    print("  Nyalakan bot: ./scripts/start_trading_bot.sh (atau cara biasamu). PnL dihitung dari baseline; riwayat & pelajaran tetap ada.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
