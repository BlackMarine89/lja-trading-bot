"""
Baseline PnL paper — titik nol hasil, tanpa menghapus riwayat trade.

`data/paper_baseline.json` = {"ts": epoch, ...}. Riwayat trade (trades.jsonl, trade_history, ingatan/pelajaran bot) TETAP utuh dan
tetap dipakai untuk belajar. Hanya PENJUMLAHAN PnL/ringkasan hasil yang mulai dari baseline: PnL realized saat boot, kartu 'Realized'
dashboard, dan ringkasan harian. Tanpa berkas ini perilaku tidak berubah (ts = 0).
Dibuat oleh scripts/reset_baseline_pnl.py.
"""
from __future__ import annotations

import json
import os

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_PATH = os.path.join(_REPO, "data", "paper_baseline.json")


def ts() -> float:
    try:
        return float(json.load(open(_PATH, encoding="utf-8")).get("ts") or 0.0)
    except Exception:                                              # noqa: BLE001
        return 0.0


def sejak_baseline(trade: dict, batas: float | None = None) -> bool:
    """True bila trade ditutup pada/setelah baseline (atau baseline tidak ada)."""
    b = ts() if batas is None else batas
    if b <= 0:
        return True
    try:
        c = float(trade.get("closed_at") or trade.get("exit_time") or 0)
    except (TypeError, ValueError):
        return True
    return c <= 0 or c >= b
