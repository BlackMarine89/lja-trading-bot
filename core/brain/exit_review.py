#!/usr/bin/env python3
"""
POST-EXIT REVIEW — LLM belajar dari keputusan exit.

Track:
1. Harga pada +1h, +3h, +6h, +24h setelah exit
2. PEAK profit setelah exit (harga tertinggi dalam 24h)
3. LOWEST setelah exit (harga terendah dalam 24h)
4. Apakah exit di peak atau masih ada sisa profit

Pelajaran untuk LLM:
- "Exit profit +3%, tapi 3j kemudian naik +8% → terlalu cepat, sisa +5% hilang"
- "Exit profit +3%, 3j kemudian turun -2% → TEPAT, exit di peak"
- "Exit rugi -2%, 3j kemudian turun -6% → menyelamatkan +4%"
- "Exit rugi -2%, 3j kemudian naik +4% → terlalu cepat cut loss"
"""
import json
import os
import time
import logging
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_REVIEW_PATH = _REPO / "data" / "brain" / "exit_reviews.jsonl"
_PENDING_PATH = _REPO / "data" / "brain" / "exit_review_pending.json"
_LESSONS_PATH = _REPO / "data" / "brain" / "exit_lessons.json"

CHECKPOINTS = {
    "1h": 3600,
    "3h": 10800,
    "6h": 21600,
    "24h": 86400,
}


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def _load_pending() -> dict:
    if not _PENDING_PATH.is_file():
        return {"version": 1, "rows": []}
    try:
        raw = json.loads(_PENDING_PATH.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {"version": 1, "rows": []}
        raw.setdefault("rows", [])
        return raw
    except Exception:
        return {"version": 1, "rows": []}


def _save_pending(data: dict) -> None:
    _PENDING_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _PENDING_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(_PENDING_PATH)


def _append_review(rec: dict) -> None:
    _REVIEW_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(_REVIEW_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _load_lessons() -> dict:
    if not _LESSONS_PATH.is_file():
        return {"version": 1, "lessons": [], "stats": {}}
    try:
        return json.loads(_LESSONS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"version": 1, "lessons": [], "stats": {}}


def _save_lessons(data: dict) -> None:
    _LESSONS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _LESSONS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(_LESSONS_PATH)


def register_exit(pair: str, exit_price: float, exit_reason: str,
                  pnl_pct: float, hold_min: float, entry_price: float = 0,
                  peak_profit_pct: float = 0, mfe_pct: float = 0) -> None:
    """Register a closed trade for post-exit review."""
    if exit_price <= 0:
        return

    pending = _load_pending()
    row = {
        "pair": pair,
        "exit_price": exit_price,
        "entry_price": entry_price,
        "exit_reason": exit_reason,
        "pnl_pct": pnl_pct,
        "peak_profit_pct": peak_profit_pct,
        "mfe_pct": mfe_pct,
        "hold_min": hold_min,
        "exited_at": time.time(),
        "checkpoints": {},
        "peak_after_exit": exit_price,
        "lowest_after_exit": exit_price,
    }
    pending["rows"].append(row)
    _save_pending(pending)
    log.info("[EXIT_REVIEW] Registered %s exit=%.6f pnl=%.2f%%",
             pair, exit_price, pnl_pct)


def check_pending(fetch_price_fn=None) -> list[dict]:
    """Check pending reviews and record checkpoint prices."""
    if fetch_price_fn is None:
        try:
            from data import fetch_ticker as _ft
            fetch_price_fn = lambda p: float((_ft(p) or {}).get("last", 0) or 0)
        except Exception:
            return []

    pending = _load_pending()
    if not pending.get("rows"):
        return []

    now = time.time()
    completed = []
    remaining = []

    for row in pending["rows"]:
        pair = row.get("pair", "")
        exited_at = row.get("exited_at", 0)
        exit_price = row.get("exit_price", 0)
        elapsed = now - exited_at

        if exit_price <= 0 or exited_at <= 0:
            continue

        # Get current price
        try:
            current_price = fetch_price_fn(pair)
        except Exception:
            current_price = 0

        # Track peak and lowest
        if current_price > 0:
            if current_price > row.get("peak_after_exit", 0):
                row["peak_after_exit"] = current_price
            if current_price < row.get("lowest_after_exit", float("inf")):
                row["lowest_after_exit"] = current_price

        # Check each checkpoint
        all_done = True
        for cp_name, cp_seconds in CHECKPOINTS.items():
            if cp_name in row.get("checkpoints", {}):
                continue

            if elapsed >= cp_seconds:
                if current_price > 0:
                    move_pct = (current_price - exit_price) / exit_price * 100
                    row.setdefault("checkpoints", {})[cp_name] = {
                        "price": current_price,
                        "move_pct": round(move_pct, 4),
                        "checked_at": now,
                    }
                else:
                    all_done = False
            else:
                all_done = False

        if all_done and len(row.get("checkpoints", {})) >= len(CHECKPOINTS):
            # Calculate peak/lowest moves
            peak = row.get("peak_after_exit", exit_price)
            lowest = row.get("lowest_after_exit", exit_price)
            row["peak_move_pct"] = round((peak - exit_price) / exit_price * 100, 4)
            row["lowest_move_pct"] = round((lowest - exit_price) / exit_price * 100, 4)

            _append_review(row)
            _generate_lesson(row)
            completed.append(row)
        else:
            remaining.append(row)

    pending["rows"] = remaining
    _save_pending(pending)
    return completed


def _generate_lesson(review: dict) -> None:
    """Generate a lesson from a completed post-exit review."""
    pair = review.get("pair", "")
    exit_reason = review.get("exit_reason", "")
    pnl_pct = review.get("pnl_pct", 0)
    exit_price = review.get("exit_price", 0)
    checkpoints = review.get("checkpoints", {})
    peak_move = review.get("peak_move_pct", 0)
    lowest_move = review.get("lowest_move_pct", 0)

    cp3 = checkpoints.get("3h", {})
    move_3h = cp3.get("move_pct", 0)

    # === PROFIT EXIT analysis ===
    # TF4: detect premature exit — profit taken too early
    peak = review.get("peak_profit_pct", 0) or review.get("mfe_pct", 0) or 0
    if peak > 0 and pnl_pct > 0 and pnl_pct < peak * 0.3:
        verdict = "PREMATURE_EXIT"
        lesson = f"Exit di +{pnl_pct:.1f}% padahal peak +{peak:.1f}% — capture ratio {pnl_pct/peak*100:.0f}%"

    if pnl_pct > 0:
        # Sold at profit
        if peak_move > 5:
            verdict = "EARLY_EXIT"
            missed = peak_move - pnl_pct
            detail = (f"EXIT PROFIT +{pnl_pct:.2f}% → peak setelah exit +{peak_move:.2f}% "
                      f"(sisa +{missed:.2f}% hilang). Terlalu cepat!")
        elif lowest_move < -3:
            verdict = "PEAK_EXIT"
            detail = (f"EXIT PROFIT +{pnl_pct:.2f}% → setelah exit turun {lowest_move:.2f}%. "
                      f"TEPAT DI PUNCAK!")
        elif move_3h < -1:
            verdict = "GOOD_EXIT"
            detail = (f"EXIT PROFIT +{pnl_pct:.2f}% → 3j turun {move_3h:.2f}%. Keputusan tepat.")
        elif move_3h > 3:
            verdict = "EARLY_EXIT"
            detail = (f"EXIT PROFIT +{pnl_pct:.2f}% → 3j naik +{move_3h:.2f}%. Masih ada sisa profit.")
        else:
            verdict = "OK_PROFIT"
            detail = (f"EXIT PROFIT +{pnl_pct:.2f}% → 3j {move_3h:+.2f}%, "
                      f"peak +{peak_move:.2f}%, low {lowest_move:.2f}%. Wajar.")

    # === LOSS EXIT analysis ===
    else:
        if lowest_move < -5:
            verdict = "GOOD_EXIT"
            saved = abs(lowest_move) - abs(pnl_pct)
            detail = (f"EXIT RUGI {pnl_pct:.2f}% → setelah exit turun {lowest_move:.2f}%. "
                      f"Menyelamatkan +{saved:.2f}%!")
        elif peak_move > 5:
            verdict = "BAD_EXIT"
            detail = (f"EXIT RUGI {pnl_pct:.2f}% → setelah exit naik +{peak_move:.2f}%. "
                      f"Seharusnya hold!")
        elif move_3h > 3:
            verdict = "BAD_EXIT"
            detail = (f"EXIT RUGI {pnl_pct:.2f}% → 3j naik +{move_3h:.2f}%. Cut loss terlalu cepat.")
        elif move_3h < -3:
            verdict = "GOOD_EXIT"
            detail = (f"EXIT RUGI {pnl_pct:.2f}% → 3j turun {move_3h:.2f}%. Menyelamatkan uang.")
        else:
            verdict = "OK_LOSS"
            detail = (f"EXIT RUGI {pnl_pct:.2f}% → 3j {move_3h:+.2f}%, "
                      f"peak +{peak_move:.2f}%, low {lowest_move:.2f}%. Wajar.")

    lesson = {
        "pair": pair,
        "exit_reason": exit_reason,
        "pnl_pct": round(pnl_pct, 4),
        "move_after_3h": round(move_3h, 4),
        "peak_after_exit": round(peak_move, 4),
        "lowest_after_exit": round(lowest_move, 4),
        "verdict": verdict,
        "detail": detail,
        "timestamp": time.time(),
    }

    lessons_data = _load_lessons()
    lessons_data["lessons"].append(lesson)

    if len(lessons_data["lessons"]) > 100:
        lessons_data["lessons"] = lessons_data["lessons"][-100:]

    stats = lessons_data.get("stats", {})
    stats["total_reviews"] = stats.get("total_reviews", 0) + 1
    stats[verdict] = stats.get(verdict, 0) + 1

    early = stats.get("EARLY_EXIT", 0)
    bad = stats.get("BAD_EXIT", 0)
    peak = stats.get("PEAK_EXIT", 0)
    total = stats.get("total_reviews", 1)
    stats["early_exit_rate"] = round(early / total * 100, 1)
    stats["bad_exit_rate"] = round(bad / total * 100, 1)
    stats["peak_exit_rate"] = round(peak / total * 100, 1)

    lessons_data["stats"] = stats
    _save_lessons(lessons_data)

    log.info("[EXIT_REVIEW] Lesson: %s — %s", pair, detail)


def get_review_context() -> str:
    """Get exit review context for LLM prompt."""
    lessons_data = _load_lessons()
    lessons = lessons_data.get("lessons", [])
    stats = lessons_data.get("stats", {})

    if not lessons:
        return ""

    lines = []
    lines.append(f"EXIT REVIEW ({stats.get('total_reviews',0)} trade): "
                 f"early_exit={stats.get('early_exit_rate',0)}% | "
                 f"peak_exit={stats.get('peak_exit_rate',0)}% | "
                 f"bad_exit={stats.get('bad_exit_rate',0)}%")

    for lesson in lessons[-5:]:
        # 5 Okt 2026: sertakan nama pair; dulu baris hanya "EXIT PROFIT +0.73% -> ..." sehingga
        # LLM tidak tahu pair mana yang dimaksud.
        _pr = str(lesson.get('pair') or '').strip()
        lines.append(f"- {_pr + ': ' if _pr else ''}{lesson.get('detail', '')}")

    early_rate = stats.get("early_exit_rate", 0)
    peak_rate = stats.get("peak_exit_rate", 0)
    bad_rate = stats.get("bad_exit_rate", 0)

    if early_rate > 30:
        lines.append("⚠️ Pola: exit terlalu cepat saat profit — pertimbangkan hold lebih lama")
    if peak_rate > 20:
        lines.append("✅ Pola: sering exit di puncak — pertahankan!")
    if bad_rate > 20:
        lines.append("⚠️ Pola: cut loss terlalu cepat — pertimbangkan SL lebih lebar")

    return "\n".join(lines)