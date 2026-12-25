"""
Atomic JSON snapshot for LIVE dashboard (``data/live/runtime_state.json``).

Trading code calls ``write_runtime_state(**fields)`` — live fields only; best-effort.
Shadow experimentation uses ``ShadowRuntimeManager`` (``data/shadow/runtime_state.json``).
Dashboard reads via ``load_runtime_state()`` / ``load_shadow_runtime_state()``.
"""

from __future__ import annotations

import json
import logging
import math
import os
import tempfile
import time
from typing import Any, Optional

log = logging.getLogger(__name__)

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

from core.ops.runtime_paths import (  # noqa: E402
    LEGACY_RUNTIME_STATE,
    LIVE_RUNTIME_STATE,
    SHADOW_RUNTIME_STATE,
)

# Canonical live path; legacy path deprecated (read-only migration)
RUNTIME_STATE_PATH = str(LIVE_RUNTIME_STATE)
LEGACY_RUNTIME_STATE_PATH = str(LEGACY_RUNTIME_STATE)
SHADOW_RUNTIME_STATE_PATH = str(SHADOW_RUNTIME_STATE)

SCHEMA_VERSION = 1


def _default_payload() -> dict[str, Any]:
    now = time.time()
    return {
        "schema_version": SCHEMA_VERSION,
        "updated_at": now,
        "cycle": 0,
        "cycle_duration_s": 0.0,
        "bot_started_at": now,
        "bot_uptime_s": 0.0,
        "mode": "unknown",
        "equity_quote": 0.0,
        "current_equity": 0.0,
        "true_pnl_quote": 0.0,
        "true_pnl_pct": 0.0,
        "starting_capital": 0.0,
        "total_deposit": 0.0,
        "total_withdrawal": 0.0,
        "net_invested_capital": 0.0,
        "trading_pnl_quote": 0.0,
        "trading_pnl_pct": 0.0,
        "total_realized_pnl_quote": 0.0,
        "realized_pnl_pct_vs_net": 0.0,
        "total_unrealized_pnl_quote": 0.0,
        "unrealized_pnl_pct_vs_net": 0.0,
        "realized_stats": {},
        "recent_trades": [],
        "cash_quote": 0.0,
        "crypto_mtm_quote": 0.0,
        "btc_bias": "neutral",
        "open_positions_engine": 0,
        "open_positions_risk": 0,
        "api_healthy": True,
        "api_health": {},
        "exchange_ready": False,
        "reconcile_every_n_cycles": 0,
        "light_reconcile_every_n_cycles": 1,
        "reconcile_status": "",
        "pairs_tracked": 0,
        "positions": [],
        "risk_exposure": {},
        "recovery_status": {},
        "alerts": [],
        "trading_paused": False,
        "trading_pause_reason": "",
        "ml_shadow": {},
        "predictive_layer": {},
        "calibration_layer": {},
        "scanner_layer": {},
        "operational_status": {},
        "behavior_layer": {},
        "wallet_inventory_audit": {},
        "exposure_governance": {},
        "momentum_layer": {},
        "execution_governance": {},
        "intelligence_layer": {},
        "decision_trace": {},
        "ws_status": "off",
        "ws_last_event": None,
        "ws_reconnects": 0,
        "ws_health": {},
    }


def _coerce_json_value(obj: Any) -> Any:
    """
    Recursively coerce payload values to JSON-safe primitives (no numpy/Decimal/etc.).

    NaN/Inf become 0.0 so ``json.dump(..., allow_nan=False)`` never fails on replay.
    """
    if obj is None or isinstance(obj, bool):
        return obj
    if isinstance(obj, str):
        return obj
    if isinstance(obj, (int,)) and not isinstance(obj, bool):
        try:
            return int(obj)
        except Exception:
            return 0
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return 0.0
        return float(obj)
    if hasattr(obj, "item") and callable(getattr(obj, "item")):
        try:
            return _coerce_json_value(obj.item())
        except Exception:
            return str(obj)
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            try:
                out[str(k)] = _coerce_json_value(v)
            except Exception:
                out[str(k)] = str(v)
        return out
    if isinstance(obj, (list, tuple)):
        return [_coerce_json_value(v) for v in obj]
    try:
        return float(obj)
    except Exception:
        return str(obj)


def _sanitize_runtime_payload(data: dict[str, Any]) -> dict[str, Any]:
    """Full payload coercion + strict JSON round-trip validation."""
    base = _coerce_json_value(data)
    if not isinstance(base, dict):
        return dict(_default_payload())
    try:
        raw = json.dumps(base, allow_nan=False)
        out = json.loads(raw)
        return out if isinstance(out, dict) else dict(_default_payload())
    except Exception:
        log.exception("[RUNTIME_STATE] payload JSON round-trip failed; using coerced dict only")
        return base if isinstance(base, dict) else dict(_default_payload())


def serialize_open_positions(engine: Any, max_rows: int = 16) -> list[dict[str, Any]]:
    """Lightweight position rows for JSON (no log / network)."""
    rows: list[dict[str, Any]] = []
    try:
        from execution import _unwrap_position

        for raw in getattr(engine, "open_positions", []) or []:
            pos = _unwrap_position(raw) or raw
            if pos is None or not getattr(pos, "pair", None):
                continue
            conf = float(getattr(pos, "recovery_confidence", 1.0) or 1.0)
            if math.isnan(conf) or math.isinf(conf):
                conf = 1.0
            rows.append(
                {
                    "pair": str(getattr(pos, "pair", "")),
                    "qty": float(getattr(pos, "qty", 0) or 0),
                    "entry": float(getattr(pos, "entry_price", 0) or 0),
                    "take_profit": float(getattr(pos, "take_profit", 0) or 0),
                    "stop_loss": float(getattr(pos, "stop_loss", 0) or 0),
                    "trailing_active": bool(getattr(pos, "trailing_active", False)),
                    "trailing_stop": float(getattr(pos, "trailing_stop", 0) or 0),
                    "safe_mode": bool(getattr(pos, "safe_mode", False)),
                    "metadata_reconstructed": bool(
                        getattr(pos, "metadata_reconstructed", False)
                    ),
                    "metadata_restored": bool(
                        getattr(pos, "metadata_reconstructed", False)
                    ),
                    "recovery_confidence": conf,
                    "confidence": conf,
                    "recovered": bool(getattr(pos, "recovered", False)),
                    "recovery_source": str(getattr(pos, "recovery_source", "") or ""),
                    "entry_inference": str(getattr(pos, "entry_inference", "") or ""),
                    "recovery_grace_remaining": round(
                        max(
                            0.0,
                            float(getattr(pos, "recovery_grace_until", 0) or 0) - time.time(),
                        ),
                        0,
                    ),
                    "recovery_protected": bool(getattr(pos, "recovery_protected", False)),
                    "market_revalidated": bool(getattr(pos, "market_revalidated", False)),
                    "recovery_state": str(getattr(pos, "recovery_state", "") or ""),
                    "recovery_elapsed_seconds": round(
                        max(
                            0.0,
                            time.time() - float(getattr(pos, "recovered_at", 0) or 0),
                        ),
                        1,
                    )
                    if float(getattr(pos, "recovered_at", 0) or 0) > 0
                    else 0.0,
                    "recovery_failsafe_active": bool(
                        getattr(pos, "recovery_failsafe_active", False)
                    ),
                    "validation_fail_reasons": list(
                        getattr(pos, "validation_fail_reasons", []) or []
                    )[:4],
                    "suppressed_exit_count": int(
                        getattr(pos, "recovery_suppressed_exit_count", 0) or 0
                    ),
                }
            )
            if len(rows) >= max_rows:
                break
    except Exception:
        log.warning(
            "[RUNTIME_STATE] serialize_open_positions failed",
            exc_info=True,
        )
        return rows
    return rows


def _atomic_write_json(path: str, data: dict[str, Any]) -> bool:
    """temp → flush → fsync → validate → os.replace (with retries for transient locks)."""
    d = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(d, exist_ok=True)
    last_err: BaseException | None = None
    for attempt in range(1, 6):
        fd, tmp_path = tempfile.mkstemp(prefix=".runtime_state_", suffix=".tmp", dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                fd = -1  # ownership transferred to file object
                json.dump(data, f, indent=2, allow_nan=False)
                f.flush()
                os.fsync(f.fileno())
            with open(tmp_path, encoding="utf-8") as rf:
                replay = json.load(rf)
            if not isinstance(replay, dict):
                raise ValueError("not a dict")
            os.replace(tmp_path, path)
            return True
        except Exception as e:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
            last_err = e
            if attempt == 1:
                log.warning(
                    "[RUNTIME_STATE] atomic write attempt 1/5 failed path=%s",
                    os.path.abspath(path),
                    exc_info=True,
                )
            else:
                log.warning(
                    "[RUNTIME_STATE] atomic write attempt %s/5 failed: %s",
                    attempt,
                    e,
                )
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
            if attempt < 5:
                time.sleep(0.05 * attempt)
    log.error(
        "[RUNTIME_STATE] atomic write exhausted retries path=%s last_error=%s",
        os.path.abspath(path),
        last_err,
    )
    return False


def _json_safe_api_health(obj: Any) -> dict[str, Any]:
    """Ensure ``api_health`` round-trips through JSON (no surprise types)."""
    try:
        raw = json.dumps(obj or {}, default=str)
        out = json.loads(raw)
        return out if isinstance(out, dict) else {}
    except Exception:
        log.warning(
            "[RUNTIME_STATE] api_health not JSON-safe; using empty dict",
            exc_info=True,
        )
        return {}


def write_runtime_state(**fields: Any) -> None:
    """
    Write LIVE operational runtime only (``data/live/runtime_state.json``).

    Shadow keys are rejected by ``LiveRuntimeManager``. Never raises.
    """
    try:
        payload = _default_payload()
        payload.update(fields)
        payload["schema_version"] = SCHEMA_VERSION
        payload["updated_at"] = time.time()
        payload["api_health"] = _json_safe_api_health(payload.get("api_health"))
        payload["alerts"] = [str(x) for x in (payload.get("alerts") or [])][:12]
        payload["positions"] = _coerce_json_value(payload.get("positions") or [])
        if not isinstance(payload["positions"], list):
            payload["positions"] = []
        if isinstance(payload.get("ml_shadow"), dict):
            payload["ml_shadow"] = _coerce_json_value(payload["ml_shadow"])
            payload["ml_shadow"].pop("shadow_lab", None)
        payload = _sanitize_runtime_payload(payload)
        payload["schema_version"] = SCHEMA_VERSION
        payload["updated_at"] = time.time()

        from core.ops.live_runtime_manager import get_live_runtime_manager

        get_live_runtime_manager().write(payload)
    except Exception:
        log.exception(
            "[RUNTIME_STATE] write_runtime_state failed path=%s",
            os.path.abspath(RUNTIME_STATE_PATH),
        )


def write_shadow_runtime_state(**fields: Any) -> None:
    """Write SHADOW runtime only — best-effort, never raises."""
    try:
        from core.ops.shadow_runtime_manager import get_shadow_runtime_manager

        get_shadow_runtime_manager().write(dict(fields))
    except Exception:
        log.exception(
            "[RUNTIME_STATE] write_shadow_runtime_state failed path=%s",
            os.path.abspath(SHADOW_RUNTIME_STATE_PATH),
        )


def load_shadow_runtime_state(path: Optional[str] = None) -> dict[str, Any]:
    """Read shadow runtime for dashboard; returns empty shadow shape if missing."""
    from core.ops.shadow_runtime_manager import get_shadow_runtime_manager

    p = path or SHADOW_RUNTIME_STATE_PATH
    if not os.path.exists(p):
        return get_shadow_runtime_manager().load()
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            out = get_shadow_runtime_manager().load()
            out.update(data)
            return out
    except Exception:
        log.exception(
            "[RUNTIME_STATE] load_shadow_runtime_state failed path=%s",
            os.path.abspath(p),
        )
    return get_shadow_runtime_manager().load()


def load_runtime_state(path: Optional[str] = None) -> dict[str, Any]:
    """Read LIVE state for dashboard; returns defaults if missing or invalid."""
    p = path or RUNTIME_STATE_PATH
    if not os.path.exists(p):
        return _default_payload()
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            log.warning(
                "[RUNTIME_STATE] file root is not a dict path=%s",
                os.path.abspath(p),
            )
            return _default_payload()
        out = _default_payload()
        out.update(data)
        return out
    except Exception:
        log.exception(
            "[RUNTIME_STATE] load_runtime_state failed path=%s",
            os.path.abspath(p),
        )
        return _default_payload()
