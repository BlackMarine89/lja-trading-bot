"""
dashboard/hermes_brain_panel.py
===============================
Penyusun panel "🧠 Hermes Brain" untuk dashboard Jarvis.

Menampilkan pergerakan Hermes sebagai pengambil keputusan di buku terpisah:
  - ringkasan buku (equity, return, posisi, keputusan)
  - posisi terbuka + mark harga + jarak ke stop/target
  - riwayat trade tertutup + PnL per confidence bucket
  - keputusan terakhir Hermes (enter/skip) + alasan
  - kalibrasi: apakah confidence tinggi benar-benar menang lebih sering

READ-ONLY. Tidak menyentuh bot, tidak menulis apa pun.
Tahan gagal: setiap fungsi mengembalikan struktur kosong bila file tidak ada.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

_REPO = Path(__file__).resolve().parent.parent
_EXP = _REPO / "data" / "experiments"

_STATE = _EXP / "hermes_brain_state.json"
_TRADES = _EXP / "hermes_brain_trades.jsonl"
_DECISIONS = _EXP / "hermes_brain_decisions.jsonl"
_ACK = _EXP / "hermes_brain_decisions_ack.jsonl"


def _read_json(p: Path) -> dict:
    try:
        with open(p, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _tail_jsonl(p: Path, n: int = 200) -> list[dict]:
    """Baca n baris terakhir. Tahan file besar & baris rusak."""
    try:
        if not p.is_file():
            return []
        size = p.stat().st_size
        block = min(size, 512_000)
        with open(p, "rb") as fh:
            fh.seek(size - block)
            raw = fh.read().decode("utf-8", errors="replace")
        lines = raw.splitlines()
        if block < size and lines:
            lines = lines[1:]
        out = []
        for ln in lines:
            ln = ln.strip()
            if not ln:
                continue
            try:
                out.append(json.loads(ln))
            except Exception:
                continue
        return out[-n:]
    except Exception:
        return []


def _enabled_from_config() -> bool:
    try:
        import config

        v = getattr(config, "HERMES_BRAIN_ENABLED", None)
        if v is None:
            v = os.getenv("HERMES_BRAIN_ENABLED", "0")
        return str(v).strip().lower() in ("1", "true", "yes", "on")
    except Exception:
        return False


def _capital_from_config() -> float:
    try:
        import config

        return float(getattr(config, "HERMES_BRAIN_CAPITAL", 10000) or 10000)
    except Exception:
        return 10000.0


def _confidence_buckets(trades: list[dict]) -> list[dict]:
    """
    Kalibrasi: apakah confidence tinggi benar-benar menang lebih sering?
    Bucket 0.0-0.5 / 0.5-0.6 / 0.6-0.7 / 0.7-0.8 / 0.8-1.0
    """
    edges = [(0.0, 0.5), (0.5, 0.6), (0.6, 0.7), (0.7, 0.8), (0.8, 1.01)]
    out = []
    for lo, hi in edges:
        grp = []
        for t in trades:
            c = t.get("confidence")
            try:
                c = float(c)
            except Exception:
                continue
            if lo <= c < hi:
                grp.append(t)
        n = len(grp)
        if n == 0:
            out.append({"bucket": f"{lo:.1f}-{hi:.1f}", "n": 0,
                        "win_rate": None, "avg_pnl": None, "sum_pnl": 0.0})
            continue
        wins = sum(1 for t in grp if float(t.get("pnl_quote") or 0) > 0)
        pnls = [float(t.get("pnl_quote") or 0) for t in grp]
        out.append({
            "bucket": f"{lo:.1f}-{hi:.1f}",
            "n": n,
            "win_rate": round(100.0 * wins / n, 1),
            "avg_pnl": round(sum(pnls) / n, 4),
            "sum_pnl": round(sum(pnls), 4),
        })
    return out


def build_hermes_brain_panel() -> dict[str, Any]:
    """Panel utama. Selalu mengembalikan dict (tahan gagal)."""
    now = time.time()
    enabled = _enabled_from_config()
    cap = _capital_from_config()

    st = _read_json(_STATE)
    trades = _tail_jsonl(_TRADES, 300)
    decisions = _tail_jsonl(_DECISIONS, 60)
    acks = _tail_jsonl(_ACK, 120)

    # ── ringkasan buku ───────────────────────────────────────────────
    positions_raw = st.get("positions") if isinstance(st.get("positions"), dict) else {}
    # Fallback: read equity/cash/positions from runtime_state if not in state file
    if not st.get("equity") or not st.get("positions"):
        try:
            _rt = _read_json(_REPO / "data" / "live" / "runtime_state.json")
            if isinstance(_rt, dict):
                if not st.get("equity"):
                    st["equity"] = _rt.get("equity_quote") or _rt.get("equity")
                if not st.get("cash"):
                    st["cash"] = _rt.get("cash_quote") or _rt.get("cash")
                if not st.get("positions"):
                    _pos_list = _rt.get("positions") or []
                    if isinstance(_pos_list, list):
                        st["positions"] = {p.get("pair","?"): p for p in _pos_list if isinstance(p, dict)}
                if not st.get("enabled"):
                    st["enabled"] = True  # bot is running
        except Exception:
            pass
    equity = float(st.get("equity") or cap)
    cash = float(st.get("cash") or cap)

    # nilai posisi terbuka pada mark terakhir
    open_value = 0.0
    open_rows = []
    for key, p in positions_raw.items():
        try:
            qty = float(p.get("qty") or 0)
            entry = float(p.get("entry") or 0)
            mark = float(p.get("mark") or entry or 0)
            notional = float(p.get("notional") or 0)
            stop_pct = float(p.get("stop_pct") or 0)
            tgt_pct = float(p.get("target_pct") or 0)
            open_value += qty * mark
            pnl_pct = ((mark / entry) - 1) * 100 if entry else 0.0
            to_stop = ((mark / entry) * (1 - stop_pct) - 1) * 100 if entry and stop_pct else None
            to_tgt = ((mark / entry) * (1 + tgt_pct) - 1) * 100 if entry and tgt_pct else None
            age_s = now - float(p.get("opened_at") or now)
            open_rows.append({
                "key": key,
                "candidate_id": p.get("candidate_id"),
                "pair": p.get("pair"),
                "entry": entry,
                "mark": mark,
                "qty": qty,
                "notional": round(notional, 2),
                "pnl_pct": round(pnl_pct, 3),
                "pnl_quote": round((mark - entry) * qty, 4),
                "stop_pct": round(stop_pct * 100, 2),
                "target_pct": round(tgt_pct * 100, 2),
                "age_min": round(age_s / 60.0, 1),
                "confidence": p.get("confidence"),
                "reason": p.get("reason"),
            })
        except Exception:
            continue

    open_rows.sort(key=lambda r: float(r.get("pnl_pct") or 0), reverse=True)

    # realized dari trades
    realized = 0.0
    wins = losses = 0
    for t in trades:
        p = float(t.get("pnl_quote") or 0)
        realized += p
        if p > 0:
            wins += 1
        elif p < 0:
            losses += 1
    gross_win = sum(float(t.get("pnl_quote") or 0) for t in trades
                    if float(t.get("pnl_quote") or 0) > 0)
    gross_loss = sum(float(t.get("pnl_quote") or 0) for t in trades
                     if float(t.get("pnl_quote") or 0) < 0)
    pf = (gross_win / abs(gross_loss)) if gross_loss < 0 else None

    # ── trade terakhir ───────────────────────────────────────────────
    trade_rows = []
    for t in trades[-40:][::-1]:
        trade_rows.append({
            "ts": t.get("ts"),
            "ts_str": time.strftime("%m-%d %H:%M", time.localtime(float(t.get("ts") or 0))),
            "pair": t.get("pair"),
            "reason": t.get("reason"),
            "entry": t.get("entry"),
            "exit": t.get("exit"),
            "pnl_pct": t.get("pnl_pct"),
            "pnl_quote": t.get("pnl_quote"),
            "hold_min": round(float(t.get("hold_s") or 0) / 60.0, 1),
            "confidence": t.get("confidence"),
        })

    # ── keputusan terakhir ───────────────────────────────────────────
    dec_rows = []
    for d in decisions[-40:][::-1]:
        ts = float(d.get("decided_at") or d.get("ts") or 0)
        _ts_str = time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else "—"
        _age = round((now - ts) / 60.0, 1) if ts else None
        # Expand nested entries/exits/holds into flat rows
        _sub_items = []
        for _act, _key in [("ENTRY", "entries"), ("EXIT", "exits"), ("HOLD", "holds")]:
            for _sub in (d.get(_key) or []):
                if isinstance(_sub, dict):
                    _sub_items.append((_act, _sub))
        if _sub_items:
            for _act, _sub in _sub_items:
                dec_rows.append({
                    "ts_str": _ts_str,
                    "candidate_id": d.get("candidate_id") or _sub.get("candidate_id"),
                    "pair": _sub.get("pair"),
                    "action": _act,
                    "confidence": _sub.get("confidence"),
                    "stop_pct": _sub.get("stop_pct") or _sub.get("sl_pct"),
                    "target_pct": _sub.get("target_pct") or _sub.get("tp_pct"),
                    "reason": str(_sub.get("reason") or "")[:200],
                    "age_min": _age,
                })
        else:
            dec_rows.append({
                "ts_str": _ts_str,
                "candidate_id": d.get("candidate_id"),
                "pair": d.get("pair"),
                "action": d.get("action"),
                "confidence": d.get("confidence"),
                "stop_pct": d.get("stop_pct"),
                "target_pct": d.get("target_pct"),
                "reason": str(d.get("reason") or "")[:200],
                "age_min": _age,
            })
        dec_rows.append({
            "ts_str": time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else "—",
            "candidate_id": d.get("candidate_id"),
            "pair": d.get("pair"),
            "action": d.get("action"),
            "confidence": d.get("confidence"),
            "stop_pct": d.get("stop_pct"),
            "target_pct": d.get("target_pct"),
            "reason": str(d.get("reason") or "")[:200],
            "age_min": round((now - ts) / 60.0, 1) if ts else None,
        })

    return {
        "ok": True,
        "generated_at": now,
        "generated_at_str": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
        "enabled": enabled,
        "book": {
            "capital": cap,
            "equity": round(equity, 2),
            "cash": round(cash, 2),
            "open_value": round(open_value, 2),
            "return_pct": round((equity / cap - 1) * 100, 4) if cap else 0.0,
            "realized_quote": round(realized, 4),
            "open_positions": len(open_rows),
            "closed_count": int(st.get("closed_count") or len(trades)),
            "entered_count": int(st.get("entered_count") or 0),
            "skips_seen": int(st.get("skips_seen") or 0),
            "decisions_today": int(st.get("decisions_today") or 0),
            "wins": wins,
            "losses": losses,
            "win_rate": round(100.0 * wins / (wins + losses), 1) if (wins + losses) else None,
            "profit_factor": round(pf, 3) if pf is not None else None,
        },
        "positions": open_rows,
        "trades": trade_rows,
        "decisions": dec_rows,
        "calibration": _confidence_buckets(trades),
        "ack_count": len(acks),
        "files": {
            "state": _STATE.is_file(),
            "trades": _TRADES.is_file(),
            "decisions": _DECISIONS.is_file(),
            "ack": _ACK.is_file(),
        },
        "note": (
            "Buku simulasi terpisah. Keputusan diambil Hermes (agen VPS) "
            "memakai konteks lebih luas: berita, aliran institusi, stres makro. "
            "Tidak menyentuh jalur utama."
        ),
    }
