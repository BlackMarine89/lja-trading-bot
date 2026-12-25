"""
Atomic JSON runtime writes with temp-file + rename.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


def _safe_atomic_write(dest: Path, data: dict[str, Any], prefix: str = ".rt_") -> bool:
    """
    Safe atomic JSON write — guarantees fd is ALWAYS closed even on exception.

    Pattern: fd, tmp = mkstemp() → try/finally os.close(fd) before fdopen fails.
    This prevents fd leak when os.fdopen() or json.dump() raises OSError (ENFILE).
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=prefix, suffix=".json", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1  # ownership transferred to file object — do not close manually
            json.dump(data, f, indent=2, default=str, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dest)
        return True
    except BaseException:
        # If fdopen never ran (or failed), fd is still open — close it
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
        raise


def atomic_write_json(path: Path | str, data: dict[str, Any], *, retries: int = 5) -> bool:
    """Write JSON atomically; returns False on persistent failure (never raises)."""
    dest = Path(path)
    last_err: Exception | None = None
    for attempt in range(1, max(1, retries) + 1):
        try:
            return _safe_atomic_write(dest, data)
        except OSError as e:
            last_err = e
            if attempt < retries:
                time.sleep(0.05 * attempt)
        except Exception as e:
            last_err = e
            break
    log.error(
        "[RUNTIME_ATOMIC] write failed path=%s err=%s",
        dest.resolve(),
        last_err,
    )
    return False


def load_json_dict(path: Path | str, default: dict[str, Any] | None = None) -> dict[str, Any]:
    p = Path(path)
    if not p.is_file():
        return dict(default or {})
    try:
        with open(p, encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else dict(default or {})
    except (OSError, json.JSONDecodeError):
        log.warning("[RUNTIME_ATOMIC] load failed path=%s", p.resolve(), exc_info=True)
        return dict(default or {})


def stamp_runtime_envelope(
    payload: dict[str, Any],
    *,
    owner: str,
    runtime_type: str,
) -> dict[str, Any]:
    """Attach ownership / versioning metadata (top-level, dashboard-safe)."""
    out = dict(payload)
    try:
        from core.ops.engine_metadata import load_metadata

        meta = load_metadata()
    except Exception:
        meta = {}
    out["owner"] = str(owner)
    out["runtime_type"] = str(runtime_type)
    out["engine_version"] = str(meta.get("ENGINE_VERSION") or "unknown")
    out["dataset_epoch"] = int(meta.get("DATASET_EPOCH") or 0)
    out["last_update"] = time.time()
    if "updated_at" not in out:
        out["updated_at"] = out["last_update"]
    return out
