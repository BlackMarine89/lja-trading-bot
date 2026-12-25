#!/usr/bin/env python3
"""
EXIT REVIEW QUEUE — LLM review sebelum re-entry.

Setelah pair exit, pair masuk review list.
LLM melihat: "Pair X exit Y menit lalu, alasan Z, pnl W"
LLM putuskan: entry lagi / tunggu / hindari.
Tidak ada cooldown tetap — LLM yang evaluasi.
"""
import json
import time
import logging
from pathlib import Path

log = logging.getLogger(__name__)

DATA_DIR = Path("data/brain")
REVIEW_FILE = DATA_DIR / "exit_review_queue.json"

# Max review entries to keep
MAX_REVIEWS = 50


def _load() -> list:
    try:
        if REVIEW_FILE.exists():
            return json.loads(REVIEW_FILE.read_text())
    except Exception:
        pass
    return []


def _save(reviews: list):
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        REVIEW_FILE.write_text(json.dumps(reviews, indent=1))
    except Exception as e:
        log.warning("[EXIT_REVIEW_QUEUE] save error: %s", e)


def register_exit(pair: str, exit_reason: str, pnl_pct: float, pnl_quote: float,
                  hold_min: float, entry_price: float, exit_price: float):
    """Register a pair that just exited — add to review queue."""
    reviews = _load()

    entry = {
        "pair": pair,
        "exit_reason": exit_reason,
        "pnl_pct": round(pnl_pct, 4),
        "pnl_quote": round(pnl_quote, 2),
        "hold_min": round(hold_min, 1),
        "entry_price": entry_price,
        "exit_price": exit_price,
        "exited_at": time.time(),
    }

    reviews.append(entry)

    # Keep only last N
    if len(reviews) > MAX_REVIEWS:
        reviews = reviews[-MAX_REVIEWS:]

    _save(reviews)
    log.info("[EXIT_REVIEW_QUEUE] registered %s (reason=%s pnl=%.2f)", pair, exit_reason, pnl_quote)


def get_review_context(max_age_min: float = 120) -> str:
    """Get context about recently exited pairs for LLM prompt.
    
    Only shows pairs that exited within max_age_min minutes.
    LLM can then decide: re-entry OK / wait / avoid.
    """
    reviews = _load()
    if not reviews:
        return ""

    now = time.time()
    recent = []

    for r in reviews:
        age_min = (now - r.get("exited_at", 0)) / 60
        if age_min <= max_age_min:
            recent.append((r, age_min))

    if not recent:
        return ""

    lines = ["RECENTLY EXITED (review sebelum re-entry):"]
    for r, age in sorted(recent, key=lambda x: x[1]):
        pair = r.get("pair", "?")
        reason = r.get("exit_reason", "?")
        pnl = r.get("pnl_quote", 0)
        hold = r.get("hold_min", 0)
        symbol = "+" if pnl > 0 else ""

        # Verdict hint for LLM
        if pnl > 0:
            hint = "profit — boleh re-entry kalau tesis masih kuat"
        elif reason == "HARD_STOP_LOSS":
            hint = "rugi besar — TUNGGU, jangan buru-buru re-entry"
        elif hold < 15:
            hint = "rugi cepat — kemungkinan entry buruk, tunggu konfirmasi"
        else:
            hint = "rugi — review kenapa sebelum re-entry"

        lines.append(f"  {pair}: exit {age:.0f}m lalu, {reason}, {symbol}{pnl:.2f} USDT, hold {hold:.0f}m → {hint}")

    lines.append("  → Keputusan ada di kamu: re-entry sekarang / tunggu / hindari")
    return "\n".join(lines)


def get_recently_exited_pairs(max_age_min: float = 60) -> list[str]:
    """Get list of pairs that exited recently — for filtering shortlist."""
    reviews = _load()
    now = time.time()
    return [r["pair"] for r in reviews
            if (now - r.get("exited_at", 0)) / 60 <= max_age_min
            and r.get("pair")]


def clear():
    """Clear review queue."""
    _save([])