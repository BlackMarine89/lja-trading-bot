"""
LLM Adaptive Config Prompt — analisa trade history + rekomendasi parameter.

Dipanggil setiap N trade (default 10) atau saat trigger tertentu.
Output: rekomendasi parameter override yang langsung diterapkan.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Optional

log = logging.getLogger(__name__)

_REPO = Path(os.getcwd())


def build_adaptive_prompt(trades: list[dict], exit_reviews: str,
                          lessons: str, current_config: str) -> str:
    """
    Build prompt untuk LLM menganalisa trade history dan merekomendasikan
    perubahan parameter.

    Args:
        trades: list of recent trade dicts (from trades.jsonl)
        exit_reviews: exit review context string
        lessons: self-review lessons string
        current_config: current adaptive config summary
    """
    # Summarize recent trades
    trade_summary = []
    for t in trades[-20:]:  # last 20 trades
        pnl = float(t.get("pnl_pct", 0) or 0)
        reason = str(t.get("exit_reason", "?"))
        pair = str(t.get("pair", "?"))
        hold = float(t.get("hold_minutes", 0) or 0)
        peak = float(t.get("max_profit_pct", 0) or 0)
        trade_summary.append({
            "pair": pair,
            "pnl_pct": round(pnl, 2),
            "exit_reason": reason,
            "hold_min": round(hold, 0),
            "peak_pct": round(peak * 100 if peak < 1 else peak, 2),
        })

    # Calculate stats
    wins = [t for t in trade_summary if t["pnl_pct"] > 0]
    losses = [t for t in trade_summary if t["pnl_pct"] <= 0]
    win_rate = len(wins) / len(trade_summary) * 100 if trade_summary else 0
    avg_win = sum(t["pnl_pct"] for t in wins) / len(wins) if wins else 0
    avg_loss = sum(t["pnl_pct"] for t in losses) / len(losses) if losses else 0
    capture_ratios = []
    for t in trade_summary:
        if t["peak_pct"] > 0 and t["pnl_pct"] > 0:
            capture_ratios.append(t["pnl_pct"] / t["peak_pct"])
    avg_capture = sum(capture_ratios) / len(capture_ratios) if capture_ratios else 0

    # Exit reason distribution
    exit_reasons = {}
    for t in trade_summary:
        r = t["exit_reason"]
        if r not in exit_reasons:
            exit_reasons[r] = {"count": 0, "total_pnl": 0}
        exit_reasons[r]["count"] += 1
        exit_reasons[r]["total_pnl"] += t["pnl_pct"]

    prompt = f"""Kamu adalah AI trading analyst. Analisa trade history berikut dan rekomendasikan
perubahan parameter untuk meningkatkan performa.

## TRADE HISTORY ({len(trade_summary)} trade terakhir)
Win Rate: {win_rate:.1f}% ({len(wins)}W/{len(losses)}L)
Avg Win: {avg_win:+.2f}%  |  Avg Loss: {avg_loss:+.2f}%
Capture Ratio: {avg_capture:.1%} (berapa % peak yang berhasil dikunci)

Exit Reason Distribution:
{json.dumps(exit_reasons, indent=2)}

Recent Trades:
{json.dumps(trade_summary[-10:], indent=2)}

## EXIT REVIEWS
{exit_reviews or "Belum ada exit reviews"}

## LESSONS
{lessons or "Belum ada lessons"}

## CURRENT CONFIG
{current_config}

## PARAMETER YANG BISA DIUBAH
- profit_floor_pct: [0.005, 0.15] — minimum profit dikunci sebelum exit
- trailing_stop_pct: [0.01, 0.20] — jarak trailing dari peak
- hard_stop_pct: [0.02, 0.15] — maximum loss sebelum exit paksa
- hold_duration_min: [5, 1440] — minimum hold (menit)
- entry_confidence_min: [0.3, 0.9] — minimum confidence untuk entry
- exit_aggressiveness: [0.0, 1.0] — 0=konservatif hold lama, 1=agresif exit cepat

## TUGAS
1. Identifikasi POLA kerugian (apakah exit terlalu cepat? terlalu lambat? SL terlalu ketat?)
2. Identifikasi POLA profit (apa yang bekerja baik?)
3. Rekomendasikan perubahan parameter YANG SPESIFIK dan BERALASAN
4. Setiap rekomendasi HARUS punya confidence (0-1) dan reason

## OUTPUT FORMAT (wajib JSON)
```json
{{
  "analysis": "ringkasan analisa dalam 2-3 kalimat",
  "patterns": ["pola 1", "pola 2"],
  "recommendations": [
    {{
      "action": "adjust_config",
      "params": {{"profit_floor_pct": 0.025}},
      "pair": "",
      "reason": "alasan spesifik berdasarkan data",
      "confidence": 0.7
    }}
  ]
}}
```

Jika TIDAK ADA perubahan yang direkomendasikan, tulis:
```json
{{
  "analysis": "performa sudah baik, tidak perlu perubahan",
  "patterns": [],
  "recommendations": []
}}
```

PENTING: Hanya rekomendasikan perubahan yang DIDUKUNG DATA. Jangan tebak.
"""

    return prompt


def build_adaptive_prompt_from_data() -> str:
    """Build prompt from live data files."""
    # Load trades
    trades = []
    trades_path = _REPO / "data" / "trades.jsonl"
    if trades_path.exists():
        for line in trades_path.read_text(encoding="utf-8").strip().splitlines():
            try:
                trades.append(json.loads(line))
            except Exception:
                pass

    # Load exit reviews
    exit_reviews = ""
    try:
        from core.brain.exit_review import get_review_context
        exit_reviews = get_review_context()
    except Exception:
        pass

    # Load lessons
    lessons = ""
    try:
        from core.brain.llm_self_review import get_review_context as _get_lessons
        lessons = _get_lessons()
    except Exception:
        pass

    # Load current config
    from core.brain.adaptive_config import get_summary
    current_config = get_summary()

    return build_adaptive_prompt(trades, exit_reviews, lessons, current_config)


def should_run_adaptive_analysis(last_trade_count: int, current_trade_count: int,
                                  interval: int = 10) -> bool:
    """Check if enough new trades to warrant analysis."""
    return (current_trade_count - last_trade_count) >= interval


def parse_and_apply_recommendations(llm_output: str) -> dict:
    """
    Parse LLM output and apply recommendations.
    Returns summary of what was applied.
    """
    import re
    from core.brain.adaptive_config import apply_override, parse_llm_recommendation

    result = {"applied": 0, "skipped": 0, "errors": []}

    try:
        # Extract JSON from LLM output
        json_match = re.search(r'\{.*"analysis".*"recommendations".*\}',
                               llm_output, re.DOTALL)
        if not json_match:
            result["errors"].append("No valid JSON found in LLM output")
            return result

        data = json.loads(json_match.group())
        analysis = data.get("analysis", "")
        patterns = data.get("patterns", [])
        recommendations = data.get("recommendations", [])

        log.info("[ADAPTIVE_LLM] analysis: %s", analysis[:200])
        if patterns:
            log.info("[ADAPTIVE_LLM] patterns: %s", patterns)

        for rec in recommendations:
            if rec.get("action") != "adjust_config":
                continue

            params = rec.get("params", {})
            pair = rec.get("pair", "")
            reason = rec.get("reason", "LLM recommendation")
            confidence = float(rec.get("confidence", 0.5))

            # Only apply if confidence >= 0.5
            if confidence < 0.5:
                log.info("[ADAPTIVE_LLM] skip low confidence (%.2f): %s",
                         confidence, reason[:80])
                result["skipped"] += 1
                continue

            changed = apply_override(params, pair=pair, reason=reason,
                                     confidence=confidence)
            if changed:
                result["applied"] += 1
            else:
                result["skipped"] += 1

    except json.JSONDecodeError as e:
        result["errors"].append(f"JSON parse error: {e}")
    except Exception as e:
        result["errors"].append(f"Error: {e}")

    return result