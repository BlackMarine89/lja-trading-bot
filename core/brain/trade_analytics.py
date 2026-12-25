#!/usr/bin/env python3
"""
TRADE ANALYTICS — Bot belajar dari pengalaman.

3 sistem analisa:
1. ENTRY TIMING — apakah entry terlambat/terlalu awal?
2. REGIME PERFORMANCE — kapan bot profit vs rugi?
3. TIME-OF-DAY — jam berapa bot terbaik/terburuk?

Semua data dikumpulkan dari trade yang sudah tutup,
lalu di-feed ke LLM prompt sebagai konteks.
"""
import json
import os
import time
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_DATA_DIR = _REPO / "data" / "brain"
_TIMING_PATH = _DATA_DIR / "entry_timing.jsonl"
_ANALYTICS_PATH = _DATA_DIR / "trade_analytics.json"


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def _load_analytics() -> dict:
    if not _ANALYTICS_PATH.is_file():
        return {"version": 1, "timing": {}, "regime": {}, "hour": {}, "updated": 0}
    try:
        return json.loads(_ANALYTICS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"version": 1, "timing": {}, "regime": {}, "hour": {}, "updated": 0}


def _save_analytics(data: dict) -> None:
    _DATA_DIR.mkdir(parents=True, exist_ok=True)
    data["updated"] = time.time()
    tmp = _ANALYTICS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(_ANALYTICS_PATH)


# ═══════════════════════════════════════════════════════════════
# 1. ENTRY TIMING ANALYSIS
# ═══════════════════════════════════════════════════════════════

def register_entry_timing(pair: str, entry_price: float, entry_time: float,
                          rsi: float = 0, regime: str = "",
                          strategy: str = "") -> None:
    """Register entry for timing analysis."""
    if entry_price <= 0:
        return
    rec = {
        "pair": pair,
        "entry_price": entry_price,
        "entry_time": entry_time,
        "rsi": round(rsi, 2),
        "regime": regime,
        "strategy": strategy,
        "checkpoints": {},
    }
    _DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(_TIMING_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def analyze_entry_timing(fetch_price_fn=None) -> dict:
    """Analyze entry timing from completed trades."""
    if fetch_price_fn is None:
        try:
            from data import fetch_ticker as _ft
            fetch_price_fn = lambda p: float((_ft(p) or {}).get("last", 0) or 0)
        except Exception:
            return {}

    # Load trade history
    trades_path = _REPO / "data" / "trades.jsonl"
    if not trades_path.is_file():
        return {}

    trades = []
    try:
        for line in trades_path.read_text().splitlines():
            line = line.strip()
            if line:
                trades.append(json.loads(line))
    except Exception:
        return {}

    if not trades:
        return {}

    # Analyze patterns
    patterns = {
        "total": len(trades),
        "by_rsi_bucket": {},
        "by_regime": {},
        "by_strategy": {},
        "entry_vs_peak": [],  # how much was left on the table
    }

    for t in trades:
        pnl = _f(t.get("pnl_pct"))
        rsi = _f(t.get("rsi_at_entry"))
        regime = str(t.get("regime") or "UNKNOWN")
        strategy = str(t.get("strategy") or "UNKNOWN")
        hold = _f(t.get("hold_seconds")) / 60  # minutes

        # RSI bucket
        if rsi > 0:
            bucket = "oversold(<35)" if rsi < 35 else "neutral(35-60)" if rsi < 60 else "overbought(>60)"
            if bucket not in patterns["by_rsi_bucket"]:
                patterns["by_rsi_bucket"][bucket] = {"n": 0, "wins": 0, "total_pnl": 0}
            patterns["by_rsi_bucket"][bucket]["n"] += 1
            patterns["by_rsi_bucket"][bucket]["wins"] += 1 if pnl > 0 else 0
            patterns["by_rsi_bucket"][bucket]["total_pnl"] += pnl

        # Regime
        if regime not in patterns["by_regime"]:
            patterns["by_regime"][regime] = {"n": 0, "wins": 0, "total_pnl": 0}
        patterns["by_regime"][regime]["n"] += 1
        patterns["by_regime"][regime]["wins"] += 1 if pnl > 0 else 0
        patterns["by_regime"][regime]["total_pnl"] += pnl

        # Strategy
        if strategy not in patterns["by_strategy"]:
            patterns["by_strategy"][strategy] = {"n": 0, "wins": 0, "total_pnl": 0}
        patterns["by_strategy"][strategy]["n"] += 1
        patterns["by_strategy"][strategy]["wins"] += 1 if pnl > 0 else 0
        patterns["by_strategy"][strategy]["total_pnl"] += pnl

    return patterns


# ═══════════════════════════════════════════════════════════════
# 2. REGIME-SPECIFIC PERFORMANCE
# ═══════════════════════════════════════════════════════════════

def analyze_regime_performance() -> dict:
    """Analyze performance by market regime."""
    trades_path = _REPO / "data" / "trades.jsonl"
    if not trades_path.is_file():
        return {}

    trades = []
    try:
        for line in trades_path.read_text().splitlines():
            line = line.strip()
            if line:
                trades.append(json.loads(line))
    except Exception:
        return {}

    regime_stats = {}
    for t in trades:
        regime = str(t.get("regime") or "UNKNOWN")
        pnl = _f(t.get("pnl_pct"))
        hold = _f(t.get("hold_seconds")) / 60

        if regime not in regime_stats:
            regime_stats[regime] = {
                "n": 0, "wins": 0, "losses": 0,
                "total_pnl": 0, "avg_hold": 0,
                "avg_win": 0, "avg_loss": 0,
                "wins_pnl": 0, "losses_pnl": 0,
            }
        s = regime_stats[regime]
        s["n"] += 1
        s["total_pnl"] += pnl
        s["avg_hold"] += hold

        if pnl > 0:
            s["wins"] += 1
            s["wins_pnl"] += pnl
        else:
            s["losses"] += 1
            s["losses_pnl"] += pnl

    # Calculate averages
    for regime, s in regime_stats.items():
        n = s["n"]
        if n > 0:
            s["avg_hold"] = round(s["avg_hold"] / n, 1)
            s["avg_pnl"] = round(s["total_pnl"] / n, 4)
            s["win_rate"] = round(s["wins"] / n * 100, 1)
        if s["wins"] > 0:
            s["avg_win"] = round(s["wins_pnl"] / s["wins"], 4)
        if s["losses"] > 0:
            s["avg_loss"] = round(s["losses_pnl"] / s["losses"], 4)
        # Profit factor
        s["pf"] = round(abs(s["wins_pnl"] / s["losses_pnl"]), 2) if s["losses_pnl"] != 0 else 99

    return regime_stats


# ═══════════════════════════════════════════════════════════════
# 3. TIME-OF-DAY ANALYSIS
# ═══════════════════════════════════════════════════════════════

def analyze_time_of_day() -> dict:
    """Analyze performance by hour of day (WIB)."""
    trades_path = _REPO / "data" / "trades.jsonl"
    if not trades_path.is_file():
        return {}

    trades = []
    try:
        for line in trades_path.read_text().splitlines():
            line = line.strip()
            if line:
                trades.append(json.loads(line))
    except Exception:
        return {}

    hour_stats = {}
    for t in trades:
        # Get entry time
        opened_at = _f(t.get("opened_at"))
        if opened_at <= 0:
            continue

        # Convert to WIB (UTC+7)
        dt = datetime.fromtimestamp(opened_at, tz=timezone.utc)
        wib_hour = (dt.hour + 7) % 24

        pnl = _f(t.get("pnl_pct"))
        bucket = f"{wib_hour:02d}:00"

        if bucket not in hour_stats:
            hour_stats[bucket] = {"n": 0, "wins": 0, "total_pnl": 0}
        hour_stats[bucket]["n"] += 1
        hour_stats[bucket]["wins"] += 1 if pnl > 0 else 0
        hour_stats[bucket]["total_pnl"] += pnl

    # Calculate win rate
    for h, s in hour_stats.items():
        if s["n"] > 0:
            s["win_rate"] = round(s["wins"] / s["n"] * 100, 1)
            s["avg_pnl"] = round(s["total_pnl"] / s["n"], 4)

    return hour_stats


# ═══════════════════════════════════════════════════════════════
# LLM CONTEXT
# ═══════════════════════════════════════════════════════════════

def get_analytics_context() -> str:
    """Generate analytics context for LLM prompt."""
    lines = []

    # 1. Regime performance
    regime = analyze_regime_performance()
    if regime:
        lines.append("REGIME PERFORMANCE:")
        for r, s in sorted(regime.items(), key=lambda x: x[1].get("total_pnl", 0), reverse=True):
            if s["n"] >= 2:
                lines.append(f"  {r}: n={s['n']} WR={s['win_rate']}% PF={s['pf']} "
                             f"avg={s['avg_pnl']:+.2f}% hold={s['avg_hold']:.0f}m")
        # Find best and worst
        best = max(regime.items(), key=lambda x: x[1].get("total_pnl", 0))
        worst = min(regime.items(), key=lambda x: x[1].get("total_pnl", 0))
        if best[1]["n"] >= 3 and best[1]["total_pnl"] > 0:
            lines.append(f"  ✅ Terbaik: {best[0]} (PF={best[1]['pf']})")
        if worst[1]["n"] >= 3 and worst[1]["total_pnl"] < 0:
            lines.append(f"  ❌ Terburuk: {worst[0]} (PF={worst[1]['pf']}) — pertimbangkan hindari")

    # 3. Entry timing
    timing = analyze_entry_timing()
    if timing and timing.get("by_rsi_bucket"):
        lines.append("ENTRY TIMING (RSI):")
        for bucket, s in sorted(timing["by_rsi_bucket"].items()):
            if s["n"] >= 2:
                wr = round(s["wins"] / s["n"] * 100, 1)
                avg = round(s["total_pnl"] / s["n"], 4)
                lines.append(f"  {bucket}: n={s['n']} WR={wr}% avg={avg:+.2f}%")

    if not lines:
        return ""

    return "\n".join(lines)


def rebuild_analytics() -> dict:
    """Rebuild all analytics from trade history."""
    analytics = {
        "version": 1,
        "timing": analyze_entry_timing(),
        "regime": analyze_regime_performance(),
        "hour": analyze_time_of_day(),
        "updated": time.time(),
    }
    _save_analytics(analytics)
    log.info("[ANALYTICS] Rebuilt: %d regimes, %d hours",
             len(analytics.get("regime", {})),
             len(analytics.get("hour", {})))
    return analytics