"""
Trending coin intelligence engine.

Boost-only signal layer for scanner/ranking priority. It never bypasses
governance, expectancy, or execution risk controls.
"""

from __future__ import annotations

import json
import logging
import math
import os
import tempfile
import time
from typing import Any

import config
from core.ops.paths_layout import DIR_DATA_LIVE

log = logging.getLogger(__name__)

_REGISTRY_PATH = os.path.join(str(DIR_DATA_LIVE), "trending_registry.json")
_CACHE: dict[str, Any] = {"registry": {}, "loaded": False}


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _enabled() -> bool:
    return bool(getattr(config, "TRENDING_COIN_ENABLED", True))


def _load_registry() -> dict[str, dict[str, Any]]:
    if _CACHE.get("loaded"):
        reg = _CACHE.get("registry")
        return reg if isinstance(reg, dict) else {}
    reg: dict[str, dict[str, Any]] = {}
    if os.path.isfile(_REGISTRY_PATH):
        try:
            with open(_REGISTRY_PATH, encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if isinstance(v, dict):
                        reg[str(k)] = dict(v)
        except Exception:
            log.debug("[TRENDING] failed loading registry", exc_info=True)
    _CACHE["loaded"] = True
    _CACHE["registry"] = reg
    return reg


def _persist_registry(reg: dict[str, dict[str, Any]]) -> None:
    try:
        os.makedirs(os.path.dirname(_REGISTRY_PATH) or ".", exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(_REGISTRY_PATH) or ".", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1  # ownership transferred to file object
            json.dump(reg, f, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, _REGISTRY_PATH)
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        log.debug("[TRENDING] persist failed", exc_info=True)


def _decayed_score(score: float, age_seconds: float) -> float:
    decay_min = float(getattr(config, "TRENDING_BOOST_DECAY_MINUTES", 30) or 30)
    half_life = max(1.0, decay_min * 60.0)
    decay = math.exp(-math.log(2.0) * max(0.0, age_seconds) / half_life)
    return _clamp(score * decay)


def decay_registry(now_ts: float | None = None) -> dict[str, Any]:
    reg = _load_registry()
    now = _f(now_ts, time.time())
    out: dict[str, dict[str, Any]] = {}
    removed = 0
    for pair, row in reg.items():
        last_seen = _f(row.get("last_seen"), now)
        age = max(0.0, now - last_seen)
        score = _decayed_score(_f(row.get("score"), 0.0), age)
        if score < 0.02:
            removed += 1
            continue
        new_row = dict(row)
        new_row["score"] = round(score, 5)
        new_row["age_seconds"] = round(age, 2)
        out[pair] = new_row
    _CACHE["registry"] = out
    _CACHE["loaded"] = True
    _persist_registry(out)
    return {"active": len(out), "removed": removed}


def ingest_trending_list(
    pairs: list[str],
    *,
    source: str = "bybit_trending",
    base_score: float = 0.55,
) -> dict[str, Any]:
    if not _enabled():
        return {"enabled": False, "updated": 0}
    reg = _load_registry()
    now = time.time()
    updated = 0
    n = max(1, len(pairs))
    for i, p in enumerate(pairs):
        pair = str(p or "").upper().strip()
        if not pair:
            continue
        rank_weight = 1.0 - (i / n) * 0.55
        score_in = _clamp(base_score * rank_weight)
        row = reg.get(pair, {})
        prev = _f(row.get("score"), 0.0)
        blended = _clamp(prev * 0.35 + score_in * 0.65)
        row.update(
            {
                "score": round(blended, 5),
                "mentions": int(row.get("mentions") or 0) + 1,
                "last_seen": now,
                "source": source,
            }
        )
        reg[pair] = row
        updated += 1
    _CACHE["registry"] = reg
    _CACHE["loaded"] = True
    _persist_registry(reg)
    return {"enabled": True, "updated": updated}


def ingest_notification_signals(signals: list[dict[str, Any]]) -> dict[str, Any]:
    if not _enabled():
        return {"enabled": False, "updated": 0}
    reg = _load_registry()
    now = time.time()
    updated = 0
    for sig in signals:
        if not isinstance(sig, dict):
            continue
        pair = str(sig.get("pair") or "").upper().strip()
        if not pair:
            continue
        score_in = _clamp(_f(sig.get("score"), 0.5))
        source = str(sig.get("source") or "external_signal")
        row = reg.get(pair, {})
        prev = _f(row.get("score"), 0.0)
        row.update(
            {
                "score": round(_clamp(prev * 0.30 + score_in * 0.70), 5),
                "mentions": int(row.get("mentions") or 0) + max(1, int(_f(sig.get("mentions"), 1))),
                "last_seen": now,
                "source": source,
            }
        )
        reg[pair] = row
        updated += 1
    _CACHE["registry"] = reg
    _CACHE["loaded"] = True
    _persist_registry(reg)
    return {"enabled": True, "updated": updated}


def evaluate_trending_boost(
    *,
    pair: str,
    liquidity_acceleration: float = 0.0,
    spread_frac: float = 0.0,
    atr_pct: float = 0.0,
) -> dict[str, Any]:
    if not _enabled():
        return {"enabled": False, "pair": pair, "attention_score": 0.0, "boost_multiplier": 1.0}
    decay_registry()
    reg = _load_registry()
    row = reg.get(str(pair or "").upper().strip()) or {}
    attention = _clamp(_f(row.get("score"), 0.0))
    if attention <= 0:
        return {
            "enabled": True,
            "pair": pair,
            "attention_score": 0.0,
            "boost_multiplier": 1.0,
            "boost_applied": False,
            "reject_reason": "not_trending",
        }
    liq_need = float(getattr(config, "TRENDING_MIN_LIQUIDITY_ACCELERATION", 0.75) or 0.75)
    spread_max = float(getattr(config, "TRENDING_MAX_SPREAD_PCT", 0.015) or 0.015)
    atr_max = float(getattr(config, "TRENDING_MAX_VOLATILITY_PCT", 0.06) or 0.06)
    reject = ""
    if bool(getattr(config, "TRENDING_REQUIRE_LIQUIDITY_CONFIRMATION", True)) and _f(liquidity_acceleration) < liq_need:
        reject = "liquidity_below_threshold"
    elif bool(getattr(config, "TRENDING_REQUIRE_SPREAD_VALIDATION", True)) and _f(spread_frac) > spread_max:
        reject = "spread_too_wide"
    elif bool(getattr(config, "TRENDING_REQUIRE_VOLUME_ACCELERATION", True)) and _f(atr_pct) > atr_max:
        reject = "volatility_extreme"

    base_boost = float(getattr(config, "TRENDING_PRIORITY_BOOST", 1.15) or 1.15)
    max_boost = float(getattr(config, "TRENDING_MAX_BOOST", 1.30) or 1.30)
    mult = min(max_boost, 1.0 + (base_boost - 1.0) * attention)
    applied = reject == ""
    return {
        "enabled": True,
        "pair": pair,
        "attention_score": round(attention, 5),
        "boost_multiplier": round(mult if applied else 1.0, 5),
        "boost_applied": applied,
        "reject_reason": reject or "",
        "mentions": int(_f(row.get("mentions"), 0)),
        "source": str(row.get("source") or ""),
        "allow_governance_override": False,
        "allow_expectancy_override": False,
    }


def snapshot(limit: int = 12) -> dict[str, Any]:
    decay_registry()
    reg = _load_registry()
    rows = [
        {"pair": p, **r}
        for p, r in reg.items()
    ]
    rows.sort(key=lambda x: _f(x.get("score"), 0.0), reverse=True)
    return {"enabled": _enabled(), "rows": rows[: max(1, int(limit))], "count": len(rows)}

