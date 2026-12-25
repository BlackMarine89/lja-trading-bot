"""
dashboard/short_lane_panel.py
=============================
Penyusun panel "📉 Short Lane" untuk dashboard Jarvis.

Menampilkan percobaan SHORT yang berjalan di buku modal terpisah:
  - ringkasan buku (equity, return, posisi, trade tutup)
  - winrate & profit factor — DIHITUNG DUA VERSI: kotor & bersih
    (bersih = membuang trade bertanda suspect_price, lihat PATCH-29)
  - posisi short terbuka + mark harga + jarak ke stop/target
  - trade tertutup terakhir + alasan keluar
  - catatan penting: lane ini SIMULASI (tanpa funding/likuidasi/slippage)

READ-ONLY. Tidak menyentuh bot, tidak menulis apa pun.
Tahan gagal: setiap fungsi mengembalikan struktur kosong bila file tidak ada.
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Any

_REPO = Path(__file__).resolve().parent.parent
_EXP = _REPO / "data" / "experiments"

_STATE = _EXP / "short_lane_state.json"
_TRADES = _EXP / "short_lane_trades.jsonl"


def _read_json(p: Path) -> dict:
    try:
        with open(p, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _read_jsonl(p: Path, limit: int = 5000) -> list:
    out: list = []
    try:
        with open(p, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        return []
    return out[-limit:]


def _stats(rows: list) -> dict:
    """Hitung winrate / PF / total dari net_pct."""
    if not rows:
        return {"n": 0, "wr": None, "pf": None, "total": None,
                "avg_win": None, "avg_loss": None}
    vals = []
    for r in rows:
        try:
            vals.append(float(r.get("net_pct") or 0.0))
        except Exception:
            pass
    if not vals:
        return {"n": 0, "wr": None, "pf": None, "total": None,
                "avg_win": None, "avg_loss": None}
    w = [v for v in vals if v > 0]
    l = [v for v in vals if v <= 0]
    gw = sum(w)
    gl = abs(sum(l))
    return {
        "n": len(vals),
        "wr": round(100.0 * len(w) / len(vals), 1),
        "pf": (round(gw / gl, 2) if gl > 0 else None),
        "total": round(sum(vals), 1),
        "avg_win": (round(gw / len(w), 2) if w else None),
        "avg_loss": (round(sum(l) / len(l), 2) if l else None),
    }


def _price_of(pair: str) -> float:
    """Harga terkini (best-effort). Gagal -> 0."""
    try:
        sys.path.insert(0, str(_REPO))
        from core.exchange import realtime_exit_signal as _res
        return float(_res.get_last_price(pair) or 0.0)
    except Exception:
        return 0.0


def build_short_lane_panel() -> dict:
    """Struktur lengkap untuk tab Short Lane. Selalu mengembalikan dict."""
    st = _read_json(_STATE)
    trades = _read_jsonl(_TRADES)

    enabled = bool(st.get("enabled"))
    try:
        sys.path.insert(0, str(_REPO))
        import config as _cfg
        cfg_enabled = bool(getattr(_cfg, "SHORT_LANE_ENABLED", False))
    except Exception:
        cfg_enabled = enabled
    enabled = enabled or cfg_enabled

    cap = float(st.get("capital_initial") or 0) or 10000.0
    cash = st.get("cash")
    equity = st.get("equity")
    positions = st.get("positions") or {}

    # ── kinerja dua versi ─────────────────────────────────────────────
    bersih = [r for r in trades if not r.get("suspect_price")]
    kotor = trades
    st_all = _stats(kotor)
    st_clean = _stats(bersih)
    n_sus = len(kotor) - len(bersih)

    # ── posisi terbuka ────────────────────────────────────────────────
    pos_rows = []
    for pair, p in (positions or {}).items():
        try:
            entry = float(p.get("entry_price") or 0)
            px = _price_of(pair) or entry
            notional = float(p.get("notional") or 0)
            profit = (entry - px) / entry if entry > 0 else 0.0
            stop = float(p.get("stop_price") or 0)
            tgt = float(p.get("target_price") or 0)
            best = float(p.get("best_price") or entry)
            opened = float(p.get("opened_at") or 0)
            pos_rows.append({
                "pair": pair,
                "entry": round(entry, 8),
                "mark": round(px, 8),
                "notional": round(notional, 2),
                "pnl_pct": round(profit * 100, 3),
                "pnl_quote": round(notional * profit, 3),
                "stop": round(stop, 8),
                "target": round(tgt, 8),
                "best": round(best, 8),
                "dist_stop_pct": (round((stop - px) / px * 100, 3) if px > 0 and stop else None),
                "dist_target_pct": (round((px - tgt) / px * 100, 3) if px > 0 and tgt else None),
                "hold_min": (round((time.time() - opened) / 60, 1) if opened else None),
                "trail_armed": bool(p.get("trail_armed")),
                "regime": str((p.get("context") or {}).get("regime") or ""),
            })
        except Exception:
            continue
    pos_rows.sort(key=lambda x: x["pnl_pct"])

    # ── riwayat terakhir ──────────────────────────────────────────────
    hist = []
    for r in trades[-60:][::-1]:
        hist.append({
            "ts": r.get("timestamp") or time.strftime(
                "%Y-%m-%d %H:%M:%S", time.localtime(float(r.get("ts") or 0))),
            "pair": r.get("pair"),
            "entry": round(float(r.get("entry_price") or 0), 8),
            "exit": round(float(r.get("exit_price") or 0), 8),
            "net_pct": round(float(r.get("net_pct") or 0), 3),
            "pnl": round(float(r.get("pnl") or 0), 3),
            "reason": r.get("exit_reason"),
            "hold_min": (round(float(r.get("hold_seconds") or 0) / 60, 1)
                         if r.get("hold_seconds") is not None else None),
            "suspect": bool(r.get("suspect_price")),
            "regime": str((r.get("context") or {}).get("regime") or ""),
        })

    # ── sebaran alasan keluar ─────────────────────────────────────────
    from collections import Counter
    reasons = Counter(str(r.get("exit_reason") or "?") for r in bersih)

    return {
        "enabled": enabled,
        "simulation_note": ("Lane ini SIMULASI — tidak ada order sungguhan, "
                            "tanpa funding rate, biaya pinjam, slippage, dan "
                            "risiko likuidasi. Hasil = batas atas optimistis."),
        "capital_initial": round(cap, 2),
        "cash": (round(float(cash), 2) if cash is not None else None),
        "equity": (round(float(equity), 2) if equity is not None else None),
        "return_pct": (round((float(equity) - cap) / cap * 100, 2)
                       if equity is not None and cap else None),
        "positions": pos_rows,
        "position_count": len(pos_rows),
        "stats_all": st_all,
        "stats_clean": st_clean,
        "suspect_n": n_sus,
        "suspect_pct": (round(100.0 * n_sus / len(kotor), 1) if kotor else 0.0),
        "closed_total": len(kotor),
        "history": hist,
        "reasons": dict(reasons.most_common(8)),
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
