"""
Safe JSON persistence — atomic write, checksum, corruption recovery.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


def _canonical_json(data: dict[str, Any]) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)


def checksum_payload(data: dict[str, Any]) -> str:
    body = {k: v for k, v in data.items() if k != "checksum"}
    return hashlib.sha256(_canonical_json(body).encode("utf-8")).hexdigest()


def verify_checksum(data: dict[str, Any]) -> bool:
    expected = str(data.get("checksum") or "")
    if not expected:
        return True
    return checksum_payload(data) == expected


def atomic_write_json_safe(
    path: Path | str,
    data: dict[str, Any],
    *,
    with_checksum: bool = True,
    backup: bool = True,
) -> bool:
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(data)
    if with_checksum:
        payload["checksum"] = checksum_payload(payload)
    payload["updated_at"] = payload.get("updated_at") or time.time()

    if backup and dest.is_file():
        bak = dest.with_suffix(dest.suffix + ".bak")
        try:
            import shutil

            shutil.copy2(dest, bak)
        except OSError:
            pass

    fd, tmp = tempfile.mkstemp(prefix=".safe_", suffix=".json", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1  # ownership transferred to file object
            json.dump(payload, f, indent=2, default=str, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        with open(tmp, encoding="utf-8") as rf:
            replay = json.load(rf)
        if not isinstance(replay, dict):
            raise ValueError("replay not dict")
        if with_checksum and not verify_checksum(replay):
            raise ValueError("checksum mismatch on replay")
        os.replace(tmp, dest)
        return True
    except (OSError, json.JSONDecodeError, ValueError) as e:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        log.error("[PERSISTENCE_CORRUPT] write failed path=%s err=%s", dest, e)
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False


def load_json_safe(
    path: Path | str,
    default: dict[str, Any] | None = None,
    *,
    verify: bool = True,
) -> dict[str, Any]:
    p = Path(path)
    if not p.is_file():
        return dict(default or {})

    def _read(fp: Path) -> dict[str, Any]:
        with open(fp, encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else dict(default or {})

    try:
        data = _read(p)
        if verify and data and not verify_checksum(data):
            log.warning("[PERSISTENCE_CORRUPT] checksum invalid path=%s", p)
            bak = p.with_suffix(p.suffix + ".bak")
            if bak.is_file():
                data = _read(bak)
                if verify_checksum(data):
                    log.info("[PERSISTENCE_RECOVERY] restored from backup path=%s", bak)
                    atomic_write_json_safe(p, data, with_checksum=verify)
                    return data
            log.warning("[PERSISTENCE_RECOVERY] using default for path=%s", p)
            return dict(default or {})
        return data
    except (OSError, json.JSONDecodeError) as e:
        log.warning("[PERSISTENCE_CORRUPT] load failed path=%s err=%s", p, e)
        bak = p.with_suffix(p.suffix + ".bak")
        if bak.is_file():
            try:
                data = _read(bak)
                log.info("[PERSISTENCE_RESTORED] path=%s from=%s", p, bak)
                atomic_write_json_safe(p, data, with_checksum=verify)
                return data
            except (OSError, json.JSONDecodeError):
                pass
        return dict(default or {})
