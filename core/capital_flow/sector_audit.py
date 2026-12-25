"""
OTHER classification audit — target OTHER < 10%.
"""

from __future__ import annotations

import json
import logging
import time
from collections import Counter
from pathlib import Path
from typing import Any

import config

from core.capital_flow.sector_classifier import classify_asset
from core.capital_flow.sector_registry import canonicalize_sector

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_AUDIT_PATH = _REPO / "data" / "ops" / "capital_flow_audit.jsonl"
_LEARNING_PATH = _REPO / "data" / "ops" / "capital_flow_learning.jsonl"

_KEYWORD_HINTS: dict[str, tuple[str, ...]] = {
    "AI": ("ai", "agent", "gpu", "inference", "openai", "render", "tao"),
    "MEME": ("meme", "doge", "pepe", "bonk"),
    "LAYER1": ("layer 1", "solana", "ethereum", "mainnet", "staking"),
    "DEFI": ("defi", "swap", "lend", "yield", "dex"),
    "RWA": ("rwa", "tokenized", "treasury"),
    "GAMING": ("game", "play", "metaverse"),
}


def _suggest_sector(pair: str) -> tuple[str, float, str]:
    base = str(pair or "").split("/")[0].upper()
    text = base.lower()
    for sector, kws in _KEYWORD_HINTS.items():
        hits = sum(1 for k in kws if k in text)
        if hits:
            return sector, min(95.0, 60.0 + hits * 12.0), f"Keyword match ({hits})"
    return "OTHER", 20.0, "No keyword signal"


def run_other_audit(pairs: list[str], coin_rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    total = len(pairs) or 1
    other_pairs: list[str] = []
    unclassified: list[dict[str, Any]] = []
    appearances: Counter[str] = Counter()

    row_map = {str(r.get("pair")): r for r in (coin_rows or []) if r.get("pair")}
    for pair in pairs:
        row = row_map.get(pair) or classify_asset(pair)
        sec = str(row.get("sector") if isinstance(row, dict) else row)
        if isinstance(row, dict):
            sec = str(row.get("sector") or "OTHER")
        if sec == "OTHER":
            other_pairs.append(pair)
            appearances[pair] += 1
            sug, conf, reason = _suggest_sector(pair)
            if sug != "OTHER":
                unclassified.append(
                    {
                        "asset": str(pair).split("/")[0],
                        "pair": pair,
                        "reason": reason,
                        "suggested_sector": sug,
                        "confidence_pct": conf,
                        "appearances": appearances[pair],
                    }
                )

    other_ratio = len(other_pairs) / total
    target = float(getattr(config, "CAPITAL_FLOW_OTHER_TARGET_RATIO", 0.10) or 0.10)
    warning = other_ratio > target
    status = "HEALTHY" if other_ratio <= target else "WARNING"

    report = {
        "other_ratio": round(other_ratio, 4),
        "other_ratio_pct": round(other_ratio * 100.0, 1),
        "other_count": len(other_pairs),
        "total_assets": total,
        "target_pct": round(target * 100.0, 1),
        "status": status,
        "SECTOR_CLASSIFICATION_WARNING": warning,
        "unclassified_assets": unclassified[:50],
        "unclassified_count": len(unclassified),
    }
    if warning:
        log.warning(
            "[CAPITAL_FLOW_AUDIT] OTHER ratio %.1f%% > target %.1f%%",
            other_ratio * 100,
            target * 100,
        )
    _append_audit(report)
    return report


def _append_audit(report: dict[str, Any]) -> None:
    try:
        _AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _AUDIT_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({**report, "ts": time.time()}, default=str) + "\n")
    except OSError:
        pass


def record_learning_prediction(
    *,
    sector: str,
    label: str,
    score: float,
    horizon: str = "1h",
) -> None:
    """Store prediction for later accuracy evaluation."""
    try:
        _LEARNING_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _LEARNING_PATH.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "ts": time.time(),
                        "sector": sector,
                        "label": label,
                        "score": score,
                        "horizon": horizon,
                    },
                    default=str,
                )
                + "\n"
            )
    except OSError:
        pass


def sector_prediction_accuracy() -> dict[str, Any]:
    """Simple rolling accuracy from learning log (placeholder calibration)."""
    if not _LEARNING_PATH.is_file():
        return {"n": 0, "accuracy": None}
    rows: list[dict[str, Any]] = []
    try:
        for line in _LEARNING_PATH.read_text(encoding="utf-8").splitlines()[-200:]:
            if line.strip():
                rows.append(json.loads(line))
    except (OSError, json.JSONDecodeError):
        return {"n": 0, "accuracy": None}
    hot = sum(1 for r in rows if str(r.get("label")) in ("HOT", "STRONG"))
    return {"n": len(rows), "hot_signals": hot, "sector_prediction_accuracy": None}
