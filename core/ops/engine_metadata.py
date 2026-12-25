"""
Global engine metadata — versioning and dataset epoch across dev resets.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

import config
from core.ops.paths_layout import DIR_RUNTIME, RUNTIME_METADATA, repo_root

METADATA_FILENAME = "engine_metadata.json"
_REPO_META = repo_root() / METADATA_FILENAME
_RUNTIME_META = RUNTIME_METADATA / METADATA_FILENAME


def _default_metadata() -> dict[str, Any]:
    return {
        "ENGINE_VERSION": str(getattr(config, "ENGINE_VERSION", "1.0.0")),
        "FEATURE_VERSION": str(getattr(config, "FEATURE_VERSION", "1.0.0")),
        "RISK_VERSION": str(getattr(config, "RISK_VERSION", "1.0.0")),
        "STRATEGY_VERSION": str(getattr(config, "STRATEGY_VERSION", "swing-2026-1")),
        "DATASET_EPOCH": int(getattr(config, "DATASET_EPOCH", 0) or 0),
        "RESET_TIMESTAMP": 0.0,
        "RESET_REASON": "",
        "BUILD_TIMESTAMP": time.time(),
        "PATCH_NOTES": str(getattr(config, "PATCH_NOTES", "foundation_ops_v1")),
        "CREATED_AT": time.time(),
        "UPDATED_AT": time.time(),
    }


def metadata_paths() -> list[Path]:
    return [_REPO_META, _RUNTIME_META]


def load_metadata() -> dict[str, Any]:
    for path in metadata_paths():
        if path.is_file():
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
            except (OSError, json.JSONDecodeError):
                pass
    return _default_metadata()


def persist_metadata(data: dict[str, Any]) -> None:
    data = dict(data)
    data["UPDATED_AT"] = time.time()
    RUNTIME_METADATA.mkdir(parents=True, exist_ok=True)
    for dest in metadata_paths():
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".engine_meta_", suffix=".json", dir=dest.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                fd = -1  # ownership transferred to file object
                json.dump(data, f, indent=2, default=str)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, dest)
        except OSError:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass


def bump_dataset_epoch(*, reset_reason: str = "dev_reset") -> dict[str, Any]:
    meta = load_metadata()
    epoch = int(meta.get("DATASET_EPOCH") or 0) + 1
    meta["DATASET_EPOCH"] = epoch
    meta["RESET_TIMESTAMP"] = time.time()
    meta["RESET_REASON"] = str(reset_reason or "dev_reset")
    meta["ENGINE_VERSION"] = str(getattr(config, "ENGINE_VERSION", meta.get("ENGINE_VERSION")))
    meta["FEATURE_VERSION"] = str(getattr(config, "FEATURE_VERSION", meta.get("FEATURE_VERSION")))
    meta["RISK_VERSION"] = str(getattr(config, "RISK_VERSION", meta.get("RISK_VERSION")))
    persist_metadata(meta)
    return meta


def ensure_metadata_exists() -> dict[str, Any]:
    meta = load_metadata()
    if not _REPO_META.is_file():
        persist_metadata(meta)
    return meta
