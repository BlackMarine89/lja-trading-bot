#!/usr/bin/env python3
"""
RANDOM BASELINE SHADOW — ukur edge LLM vs entry acak.

Setiap kali LLM entry, buat "shadow entry" acak ke pair yang sama.
Track kedua outcome. Bandingkan: apakah LLM lebih baik dari acak?

Ini MURNI pencatatan — tidak ada trade sungguhan dari baseline.
"""
import json
import os
import time
import random
import logging
from pathlib import Path

log = logging.getLogger(__name__)

DATA_DIR = Path("data/brain")
SHADOW_FILE = DATA_DIR / "random_baseline.jsonl"


def record_shadow(pair: str, entry_price: float, sl_pct: float,
                  tp_pct: float, llm_reason: str = ""):
    """Catat shadow entry acak saat LLM entry."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    entry = {
        "ts": time.time(),
        "pair": pair,
        "entry_price": entry_price,
        "sl_pct": sl_pct,
        "tp_pct": tp_pct,
        "llm_reason": llm_reason[:100],
        "status": "open",
        "exit_price": None,
        "exit_ts": None,
        "pnl_pct": None,
    }

    with open(SHADOW_FILE, "a") as f:
        f.write(json.dumps(entry) + "\n")


def check_shadows(current_prices: dict):
    """Cek shadow entries yang masih open — hitung PnL dari harga saat ini.
    
    Args:
        current_prices: {pair: price}
    """
    if not SHADOW_FILE.exists():
        return

    lines = SHADOW_FILE.read_text().strip().split("\n")
    updated = []
    closed_count = 0

    for line in lines:
        if not line.strip():
            continue
        entry = json.loads(line)

        if entry["status"] != "open":
            updated.append(entry)
            continue

        pair = entry["pair"]
        price = current_prices.get(pair)
        if price is None:
            updated.append(entry)
            continue

        entry_price = entry["entry_price"]
        if entry_price <= 0:
            updated.append(entry)
            continue

        pnl_pct = (price - entry_price) / entry_price * 100

        # Check SL/TP hit
        sl_pct = entry.get("sl_pct", 3.0)
        tp_pct = entry.get("tp_pct", 6.0)

        exit_reason = None
        if pnl_pct <= -sl_pct:
            exit_reason = "HIT_SL"
        elif pnl_pct >= tp_pct:
            exit_reason = "HIT_TP"
        elif time.time() - entry["ts"] > 86400:  # 24h timeout
            exit_reason = "TIMEOUT"

        if exit_reason:
            entry["status"] = "closed"
            entry["exit_price"] = price
            entry["exit_ts"] = time.time()
            entry["pnl_pct"] = round(pnl_pct, 4)
            entry["exit_reason"] = exit_reason
            closed_count += 1
        else:
            entry["status"] = "open"
            entry["current_pnl_pct"] = round(pnl_pct, 4)

        updated.append(entry)

    SHADOW_FILE.write_text("\n".join(json.dumps(e) for e in updated) + "\n")
    if closed_count:
        log.info("[RANDOM_SHADOW] closed %d shadows", closed_count)


def get_shadow_stats() -> dict:
    """Hitung statistik shadow baseline."""
    if not SHADOW_FILE.exists():
        return {"n": 0, "wr": 0, "avg_pnl": 0, "net_pnl": 0}

    entries = []
    for line in SHADOW_FILE.read_text().strip().split("\n"):
        if line.strip():
            entries.append(json.loads(line))

    closed = [e for e in entries if e["status"] == "closed"]
    if not closed:
        return {"n": len(entries), "closed": 0, "wr": 0, "avg_pnl": 0, "net_pnl": 0}

    wins = [e for e in closed if (e.get("pnl_pct") or 0) > 0]
    pnls = [e.get("pnl_pct", 0) for e in closed]

    return {
        "n": len(entries),
        "closed": len(closed),
        "open": len(entries) - len(closed),
        "wr": round(len(wins) / len(closed) * 100, 1) if closed else 0,
        "avg_pnl": round(sum(pnls) / len(pnls), 2) if pnls else 0,
        "net_pnl": round(sum(pnls), 2),
    }


def get_shadow_context() -> str:
    """Get shadow baseline context for comparison."""
    stats = get_shadow_stats()
    if stats.get("closed", 0) < 5:
        return ""

    return (f"RANDOM BASELINE: {stats['closed']} trade, "
            f"WR={stats['wr']}%, avg={stats['avg_pnl']:+.2f}%, "
            f"net={stats['net_pnl']:+.2f}%")