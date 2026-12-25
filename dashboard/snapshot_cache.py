"""Last-known-good dashboard snapshot — survives bot restart/stop."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable

_REPO = Path(__file__).resolve().parents[1]
_CACHE_PATH = _REPO / "data" / "dashboard" / "last_snapshot.json"
_CACHE_VERSION = 1


def cache_path() -> Path:
    return _CACHE_PATH


def _to_float(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else default
    except (TypeError, ValueError):
        return default


def runtime_is_dashboard_ready(state: dict[str, Any] | None) -> bool:
    """True when bot finished boot and completed at least cycle 1."""
    if not state or not isinstance(state, dict):
        return False
    mode = str(state.get("mode") or "").strip().lower()
    if mode in ("bootstrapping", "boot", "starting"):
        return False
    cycle = int(_to_float(state.get("cycle"), 0))
    if cycle < 1:
        return False
    if state.get("updated_at") is None:
        return False
    if not bool(state.get("exchange_ready", True)) and not bool(state.get("api_healthy")):
        return False
    return True


def runtime_looks_transient(state: dict[str, Any] | None) -> bool:
    """Boot/restart in progress — prefer cached snapshot."""
    if not state or not isinstance(state, dict):
        return True
    mode = str(state.get("mode") or "").strip().lower()
    if mode in ("bootstrapping", "boot", "starting"):
        return True
    cycle = int(_to_float(state.get("cycle"), 0))
    if cycle < 1:
        return True
    return False


def load_snapshot() -> dict[str, Any]:
    try:
        with open(_CACHE_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".tmp.{os.getpid()}")
    data = json.dumps(payload, default=str, separators=(",", ":"))
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def save_snapshot(bundle: dict[str, Any]) -> None:
    if not bundle or not isinstance(bundle, dict):
        return
    row = {
        "schema_version": _CACHE_VERSION,
        "saved_at": time.time(),
        "runtime_cycle": int(_to_float(bundle.get("runtime_cycle"), 0)),
        "bundle": bundle,
    }
    try:
        _atomic_write(_CACHE_PATH, row)
    except OSError:
        pass


def bundle_from_builders(
    *,
    state: Callable[[], dict[str, Any]],
    cockpit: Callable[[], dict[str, Any]],
    extra: dict[str, Callable[[], Any]] | None = None,
) -> dict[str, Any]:
    from dashboard.data_bridge import _read_json

    runtime = _read_json(_REPO / "data" / "live" / "runtime_state.json")
    out: dict[str, Any] = {
        "runtime_cycle": int(_to_float(runtime.get("cycle"), 0)),
        "runtime_updated_at": runtime.get("updated_at"),
        "state": state(),
        "cockpit": cockpit(),
    }
    for key, fn in (extra or {}).items():
        try:
            out[key] = fn()
        except Exception:
            out[key] = {}
    return out


def maybe_refresh_snapshot(
    *,
    state: Callable[[], dict[str, Any]],
    cockpit: Callable[[], dict[str, Any]],
    extra: dict[str, Callable[[], Any]] | None = None,
) -> bool:
    """Persist when live runtime is dashboard-ready."""
    from dashboard.data_bridge import _read_json

    runtime = _read_json(_REPO / "data" / "live" / "runtime_state.json")
    if not runtime_is_dashboard_ready(runtime):
        return False
    bundle = bundle_from_builders(state=state, cockpit=cockpit, extra=extra)
    save_snapshot(bundle)
    return True


def _dashboard_meta(source: str, *, live: dict[str, Any] | None = None, cached: dict[str, Any] | None = None) -> dict[str, Any]:
    meta: dict[str, Any] = {"source": source, "ts": time.time()}
    if live:
        meta["live_cycle"] = int(_to_float(live.get("cycle"), 0))
        meta["live_mode"] = str(live.get("mode") or "")
        meta["live_updated_at"] = live.get("updated_at")
    if cached:
        meta["cached_at"] = cached.get("saved_at")
        meta["cached_cycle"] = int(_to_float((cached.get("bundle") or {}).get("runtime_cycle"), 0))
    return meta


def resolve_state(live: dict[str, Any]) -> dict[str, Any]:
    cached = load_snapshot()
    bundle = cached.get("bundle") if isinstance(cached.get("bundle"), dict) else {}
    if runtime_is_dashboard_ready(live):
        out = dict(live)
        out["_dashboard"] = _dashboard_meta("live", live=live)
        return out
    if bundle.get("state") and isinstance(bundle["state"], dict):
        out = dict(bundle["state"])
        out["_dashboard"] = _dashboard_meta("cached", live=live, cached=cached)
        return out
    out = dict(live) if live else {}
    out["_dashboard"] = _dashboard_meta("transient", live=live)
    return out


def resolve_cockpit(live: dict[str, Any]) -> dict[str, Any]:
    from dashboard.data_bridge import _read_json

    runtime = _read_json(_REPO / "data" / "live" / "runtime_state.json")
    cached = load_snapshot()
    bundle = cached.get("bundle") if isinstance(cached.get("bundle"), dict) else {}
    if runtime_is_dashboard_ready(runtime):
        out = dict(live)
        out["_dashboard"] = _dashboard_meta("live", live=runtime)
        return out
    if bundle.get("cockpit") and isinstance(bundle["cockpit"], dict):
        out = dict(bundle["cockpit"])
        out["_dashboard"] = _dashboard_meta("cached", live=runtime, cached=cached)
        return out
    out = dict(live) if live else {}
    out["_dashboard"] = _dashboard_meta("transient", live=runtime)
    return out


def resolve_bundle_field(key: str, live_builder: Callable[[], Any]) -> Any:
    from dashboard.data_bridge import _read_json

    runtime = _read_json(_REPO / "data" / "live" / "runtime_state.json")
    if runtime_is_dashboard_ready(runtime):
        return live_builder()
    cached = load_snapshot()
    bundle = cached.get("bundle") if isinstance(cached.get("bundle"), dict) else {}
    if key in bundle and bundle[key] is not None:
        return bundle[key]
    return live_builder()
