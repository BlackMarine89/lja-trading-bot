"""
Auto sector classifier — canonical sectors with confidence + source.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

from core.capital_flow.sector_registry import canonicalize_sector, resolve_registry_sector

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_CLASS_LOG = _REPO / "data" / "ops" / "capital_flow_classifications.jsonl"


def classify_asset(pair: str, *, market: dict[str, Any] | None = None) -> dict[str, Any]:
    """
    Returns {pair, sector, confidence, source}.
    Priority: registry → dynamic classifier → keyword → OTHER.
    """
    reg = resolve_registry_sector(pair)
    if reg:
        return {
            "pair": pair,
            "sector": reg,
            "confidence": 0.98,
            "source": "registry",
            "classified_at": time.time(),
        }
    try:
        from core.dynamic_sector_classifier import classify_pair

        row = classify_pair(pair, market=market)
        sector = canonicalize_sector(getattr(row, "sector", "OTHER"))
        conf = float(getattr(row, "confidence", 0.12) or 0.12)
        source = str(getattr(row, "source", "dynamic") or "dynamic")
        return {
            "pair": pair,
            "sector": sector,
            "confidence": round(conf * 100.0, 1),
            "source": source,
            "classified_at": time.time(),
        }
    except Exception:
        log.debug("[CAPITAL_FLOW] classify failed pair=%s", pair, exc_info=True)
    return {
        "pair": pair,
        "sector": "OTHER",
        "confidence": 12.0,
        "source": "fallback",
        "classified_at": time.time(),
    }


def classify_pairs(pairs: list[str], *, market_by_pair: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    market_by_pair = market_by_pair or {}
    return [classify_asset(p, market=market_by_pair.get(p)) for p in pairs if p]


def persist_classification(row: dict[str, Any]) -> None:
    try:
        _CLASS_LOG.parent.mkdir(parents=True, exist_ok=True)
        with _CLASS_LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")
    except OSError:
        pass
