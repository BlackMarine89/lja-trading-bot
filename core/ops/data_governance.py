"""
Canonical lineage tags — engine version, dataset epoch, strategy version.
"""

from __future__ import annotations

import time
from typing import Any

import config
from core.ops.engine_metadata import load_metadata


def lineage_context() -> dict[str, Any]:
    meta = load_metadata()
    return {
        "engine_version": str(meta.get("ENGINE_VERSION", getattr(config, "ENGINE_VERSION", "?"))),
        "feature_version": str(meta.get("FEATURE_VERSION", getattr(config, "FEATURE_VERSION", "?"))),
        "risk_version": str(meta.get("RISK_VERSION", getattr(config, "RISK_VERSION", "?"))),
        "strategy_version": str(meta.get("STRATEGY_VERSION", getattr(config, "STRATEGY_VERSION", "?"))),
        "dataset_epoch": int(meta.get("DATASET_EPOCH", getattr(config, "DATASET_EPOCH", 0)) or 0),
        "feature_schema_version": int(getattr(config, "FEATURE_SCHEMA_VERSION", 1) or 1),
        "stamped_at": time.time(),
    }


def stamp_payload(payload: dict[str, Any]) -> dict[str, Any]:
    out = dict(payload)
    out["_lineage"] = lineage_context()
    return out


def stamp_trade_record(rec: dict[str, Any]) -> dict[str, Any]:
    return stamp_payload(rec)
