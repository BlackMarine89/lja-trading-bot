"""
Atomic runtime snapshot persistence — recovery, checksums, versioning.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

import config
from core.ops.data_governance import stamp_payload
from core.ops.engine_metadata import load_metadata
from core.ops.paths_layout import DIR_SNAPSHOTS, repo_root

log = logging.getLogger(__name__)

SNAPSHOT_VERSION = 1
RUNTIME_SNAPSHOT = DIR_SNAPSHOTS / "runtime_snapshot.json"
RUNTIME_SNAPSHOT_BAK = DIR_SNAPSHOTS / "runtime_snapshot.bak"
SNAPSHOT_METADATA = DIR_SNAPSHOTS / "snapshot_metadata.json"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write(path: Path, data: dict[str, Any]) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".snap_", suffix=".json", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1  # ownership transferred to file object
            json.dump(data, f, indent=2, default=str)
            f.flush()
            os.fsync(f.fileno())
        raw = path.read_bytes() if path.is_file() else b""
        with open(tmp, encoding="utf-8") as rf:
            replay = json.load(rf)
        if not isinstance(replay, dict):
            raise ValueError("replay not dict")
        os.replace(tmp, path)
        return True
    except OSError:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        log.warning("[SNAPSHOT] write failed path=%s", path, exc_info=True)
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False


class SnapshotManager:
    """Periodic atomic snapshots of full bot runtime state."""

    def __init__(self, base_dir: Path | None = None) -> None:
        self.base_dir = base_dir or DIR_SNAPSHOTS
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.snapshot_path = self.base_dir / "runtime_snapshot.json"
        self.backup_path = self.base_dir / "runtime_snapshot.bak"
        self.metadata_path = self.base_dir / "snapshot_metadata.json"

    def build_payload(
        self,
        engine: Any,
        *,
        risk: Any | None = None,
        cycle: int = 0,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Collect runtime fields for snapshot."""
        positions: list[dict[str, Any]] = []
        try:
            from ui.utils.runtime_state import serialize_open_positions

            positions = serialize_open_positions(getattr(engine, "open_positions", []) or [])
        except Exception:
            for p in getattr(engine, "open_positions", []) or []:
                positions.append({"pair": getattr(p, "pair", "?")})

        risk_state: dict[str, Any] = {}
        if risk is not None and hasattr(risk, "state"):
            st = risk.state
            risk_state = {
                "open_positions": int(getattr(st, "open_positions", 0) or 0),
                "consecutive_losses": int(getattr(st, "consecutive_losses", 0) or 0),
                "current_capital": float(getattr(st, "current_capital", 0) or 0),
            }

        shadow_block: dict[str, Any] = {}
        try:
            from core.ml import shadow_portfolio_engine as spe

            shadow_block = {
                "store_path": spe.store_path(),
                "open": sum(
                    len(spe.get_portfolio(spe.load_store(), p).get("positions") or {})
                    for p in __import__(
                        "core.ml.shadow_policy_manager", fromlist=["POLICY_IDS"]
                    ).POLICY_IDS
                ),
            }
        except Exception:
            pass

        payload: dict[str, Any] = {
            "snapshot_version": SNAPSHOT_VERSION,
            "created_at": time.time(),
            "cycle": int(cycle),
            "mode": str(getattr(engine, "mode", "unknown")),
            "open_positions": positions,
            "cooldowns": dict(getattr(engine, "_pair_cooldowns", {}) or {}),
            "trailing_state": {},
            "hold_timers": dict(getattr(engine, "_hold_timers", {}) or {}),
            "regime_state": dict(getattr(engine, "_regime_by_pair", {}) or {}),
            "adaptive_veto_state": dict(getattr(engine, "_adaptive_veto", {}) or {}),
            "shadow_runtime": shadow_block,
            "portfolio_exposure": dict(getattr(engine, "_exposure_snapshot", {}) or {}),
            "equity_state": {
                "last_equity_quote": float(getattr(engine, "_last_equity_quote", 0) or 0),
            },
            "execution_metadata": {
                "trading_enabled": bool(getattr(engine, "_trading_enabled", False)),
                "safe_mode": bool(getattr(engine, "_safe_mode_active", False)),
            },
            "risk_state": risk_state,
        }
        if extra:
            payload["extra"] = extra
        return stamp_payload(payload)

    def validate_snapshot(self, data: dict[str, Any] | None) -> tuple[bool, str]:
        if not isinstance(data, dict):
            return False, "not_dict"
        if int(data.get("snapshot_version", 0)) < 1:
            return False, "bad_version"
        chk = data.get("_checksum")
        if chk:
            body = {k: v for k, v in data.items() if k != "_checksum"}
            raw = json.dumps(body, sort_keys=True, default=str).encode("utf-8")
            if _sha256_bytes(raw) != str(chk):
                return False, "checksum_mismatch"
        return True, "ok"

    def save(
        self,
        engine: Any,
        *,
        risk: Any | None = None,
        cycle: int = 0,
        extra: dict[str, Any] | None = None,
    ) -> bool:
        payload = self.build_payload(engine, risk=risk, cycle=cycle, extra=extra)
        body = dict(payload)
        raw = json.dumps(body, sort_keys=True, default=str).encode("utf-8")
        body["_checksum"] = _sha256_bytes(raw)

        if self.snapshot_path.is_file():
            try:
                shutil.copy2(self.snapshot_path, self.backup_path)
            except OSError:
                pass

        ok = _atomic_write(self.snapshot_path, body)
        meta = {
            "last_snapshot_at": time.time(),
            "last_cycle": int(cycle),
            "checksum": body["_checksum"],
            "path": str(self.snapshot_path),
            "backup_path": str(self.backup_path),
            **{k: load_metadata().get(k) for k in ("ENGINE_VERSION", "DATASET_EPOCH")},
        }
        _atomic_write(self.metadata_path, meta)
        if ok:
            log.info(
                "[SNAPSHOT] saved cycle=%s checksum=%s…",
                cycle,
                str(body["_checksum"])[:12],
            )
        return ok

    def load(self, *, prefer_backup: bool = False) -> dict[str, Any]:
        path = self.backup_path if prefer_backup else self.snapshot_path
        if not path.is_file() and not prefer_backup:
            path = self.backup_path
        if not path.is_file():
            return {}
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return {}
            ok, reason = self.validate_snapshot(data)
            if not ok:
                log.warning("[SNAPSHOT] load invalid: %s", reason)
                if not prefer_backup and self.backup_path.is_file():
                    return self.load(prefer_backup=True)
                return {}
            return data
        except (OSError, json.JSONDecodeError) as e:
            log.warning("[SNAPSHOT] load failed: %s", e)
            return {}

    def metadata(self) -> dict[str, Any]:
        if not self.metadata_path.is_file():
            return {}
        try:
            with open(self.metadata_path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError):
            return {}

    def is_stale(self, max_age_s: float | None = None) -> bool:
        max_age_s = max_age_s or float(getattr(config, "SNAPSHOT_MAX_AGE_S", 600) or 600)
        meta = self.metadata()
        ts = float(meta.get("last_snapshot_at") or 0)
        if ts <= 0:
            return True
        return (time.time() - ts) > max_age_s
