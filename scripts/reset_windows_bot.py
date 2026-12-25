#!/usr/bin/env python3
"""
Reset bot Windows (PC Lucky): PnL, equity/modal, posisi terbuka -> modal baru; riwayat trading DIARSIPKAN lalu dikosongkan.

    python reset_windows_bot.py --repo C:\\build\\KIT_BUILD_WINDOWS [--modal 10000] [--lakukan]

Tanpa --lakukan hanya meninjau. Bot HARUS sudah berhenti (dihentikan sebelum skrip dijalankan; --paksa melewati pengecekan heartbeat).
Urutan: arsip -> verifikasi ukuran -> baru reset. Arsip di <repo>/data/archive/reset_<waktu>/ (dapat dipulihkan).
DIARSIPKAN LALU DIKOSONGKAN : trades.jsonl, trade_history.csv/json, live/closed_positions.json, live/trade_ledger.jsonl, equity_curve.csv
DIRESET                      : paper_wallet_state, paper_positions, capital.json (akar kit & _internal), capital_accounting (akar, data, data/live),
                               capital_flow.csv, risk_state, realtime_exit_state, daily_summary, ops/paper_reentry_cooldown
TIDAK DISENTUH               : kode, .env, keputusan/ingatan LLM, kalibrasi, analitik pembelajaran, modul ML.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from datetime import datetime

# (relatif terhadap repo)  — diarsipkan
ARSIP = [
    "data/trades.jsonl", "data/trade_history.csv", "data/trade_history.json", "data/live/closed_positions.json", "data/live/trade_ledger.jsonl",
    "data/equity_curve.csv", "data/paper_wallet_state.json", "data/paper_positions.json", "data/risk_state.json", "data/realtime_exit_state.json",
    "data/daily_summary.json", "data/capital_accounting.json", "data/live/capital_accounting.json", "data/ops/paper_reentry_cooldown.json",
    "capital.json", "capital_accounting.json", "capital_flow.csv", "dist/LJATradingBot/_internal/capital.json",
]
KOSONGKAN = ["data/trades.jsonl", "data/trade_history.csv", "data/live/trade_ledger.jsonl", "data/equity_curve.csv"]
KOSONGKAN_JSON = ["data/live/closed_positions.json", "data/trade_history.json"]       # daftar/objek JSON -> [] atau {}


def _ada(repo: str, rel: str) -> bool:
    return os.path.isfile(os.path.join(repo, *rel.split("/")))


def _p(repo: str, rel: str) -> str:
    return os.path.join(repo, *rel.split("/"))


def _tulis(path: str, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def _muat(path: str, default):
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:                                              # noqa: BLE001
        return default


def reset(repo: str, modal: float = 10000.0, now: float | None = None) -> dict:
    now = now or time.time()
    stamp = datetime.fromtimestamp(now).strftime("%Y%m%d_%H%M%S")
    stamp_h = datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S")
    arsip = os.path.join(repo, "data", "archive", f"reset_{stamp}")
    os.makedirs(arsip, exist_ok=True)
    ada = [r for r in ARSIP if _ada(repo, r)]
    for r in ada:                                                   # 1. arsip
        shutil.copy2(_p(repo, r), os.path.join(arsip, r.replace("/", "__")))
    for r in ada:                                                   # 2. verifikasi sebelum mengubah apa pun
        a, b = _p(repo, r), os.path.join(arsip, r.replace("/", "__"))
        if not os.path.isfile(b) or os.path.getsize(a) != os.path.getsize(b):
            raise RuntimeError(f"arsip tidak lengkap: {r} — tidak ada yang diubah")
    n_tr = 0
    try:
        n_tr = sum(1 for _ in open(_p(repo, "data/trades.jsonl"), encoding="utf-8"))
    except OSError:
        pass
    # 3. reset keuangan & posisi
    _tulis(_p(repo, "data/paper_wallet_state.json"), {"cash_quote": modal, "realized_pnl": 0.0, "starting_balance": modal, "updated_at": now})
    with open(_p(repo, "data/paper_positions.json"), "w", encoding="utf-8") as f:
        f.write("[]")
    cap = {"initial_capital": modal, "total_deposit": 0.0, "total_withdraw": 0.0, "last_known_equity": modal, "peak_equity": modal,
           "total_off_trading": 0.0, "off_trading_balance": 0.0, "off_trading_applied": True, "last_updated": now, "last_updated_str": stamp_h}
    for rel in ("capital.json", "dist/LJATradingBot/_internal/capital.json"):
        if _ada(repo, rel) or rel == "capital.json":
            _tulis(_p(repo, rel), cap)
    for rel in ("capital_accounting.json", "data/capital_accounting.json", "data/live/capital_accounting.json"):
        if _ada(repo, rel):
            ca = _muat(_p(repo, rel), {"schema_version": 1, "exchange": "bybit", "quote_asset": "USDT"})
            ca.update({"updated_at": now, "starting_capital": modal, "total_deposit": 0.0, "total_withdrawal": 0.0, "total_withdraw": 0.0, "net_invested_capital": modal,
                       "notes": f"reset_windows_bot {stamp_h}: modal {modal:g}; riwayat trading diarsipkan", "last_updated": now, "last_updated_str": stamp_h})
            _tulis(_p(repo, rel), ca)
    if _ada(repo, "capital_flow.csv"):
        with open(_p(repo, "capital_flow.csv"), "w", encoding="utf-8", newline="") as f:
            f.write("timestamp,type,delta_quote,equity_after,net_capital_after\n")
    if _ada(repo, "data/risk_state.json"):
        rs = _muat(_p(repo, "data/risk_state.json"), {})
        for k in list(rs):
            if isinstance(rs[k], (int, float)) and not isinstance(rs[k], bool):
                rs[k] = 0 if k not in ("updated_at",) else now
            elif isinstance(rs[k], dict):
                rs[k] = {}
        rs["updated_at"] = now
        _tulis(_p(repo, "data/risk_state.json"), rs)
    if _ada(repo, "data/realtime_exit_state.json"):
        rx = _muat(_p(repo, "data/realtime_exit_state.json"), {"enabled": True})
        rx.update({"updated_at": now, "active_count": 0, "triggers": []})
        _tulis(_p(repo, "data/realtime_exit_state.json"), rx)
    if _ada(repo, "data/ops/paper_reentry_cooldown.json"):
        _tulis(_p(repo, "data/ops/paper_reentry_cooldown.json"), {})
    if _ada(repo, "data/daily_summary.json"):
        os.remove(_p(repo, "data/daily_summary.json"))
    # 4. kosongkan riwayat (sudah diarsipkan & terverifikasi)
    for r in KOSONGKAN:
        if _ada(repo, r):
            open(_p(repo, r), "w").close()
    for r in KOSONGKAN_JSON:
        if _ada(repo, r):
            raw = open(_p(repo, r), encoding="utf-8", errors="ignore").read().lstrip()
            with open(_p(repo, r), "w", encoding="utf-8") as f:
                f.write("{}" if raw.startswith("{") else "[]")
    _tulis(_p(repo, "data/paper_baseline.json"), {"ts": now, "modal": modal, "dibuat": stamp})
    return {"arsip": arsip, "n_arsip": len(ada), "n_trade_diarsipkan": n_tr, "stamp": stamp}


def main(argv: list[str]) -> int:
    repo = os.path.abspath(argv[argv.index("--repo") + 1]) if "--repo" in argv else os.getcwd()
    modal = float(argv[argv.index("--modal") + 1]) if "--modal" in argv else 10000.0
    lakukan = "--lakukan" in argv
    print(f"RESET BOT WINDOWS {'' if lakukan else '(TINJAU)'} | repo={repo} | modal={modal:,.0f}")
    hb = _p(repo, "data/live/heartbeat.json")
    if "--paksa" not in argv and os.path.isfile(hb):
        try:
            umur = time.time() - float(_muat(hb, {}).get("updated_at") or 0)
        except Exception:                                          # noqa: BLE001
            umur = 0
        if umur < 300:
            print(f"DIBATALKAN: heartbeat bot {umur:.0f} dtk lalu — bot masih hidup. Hentikan bot atau pakai --paksa setelah memastikan.")
            return 1
    ada = [r for r in ARSIP if _ada(repo, r)]
    print(f"  berkas diarsipkan: {len(ada)} | posisi paper di berkas: {len(_muat(_p(repo, 'data/paper_positions.json'), []))}")
    if not lakukan:
        return 0
    r = reset(repo, modal)
    print(f"SELESAI. {r['n_trade_diarsipkan']} trade diarsipkan; arsip: {r['arsip']} ({r['n_arsip']} berkas)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
