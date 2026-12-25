"""
Runtime isolation — contamination detection, ownership validation, isolation logging.
"""

from __future__ import annotations

import logging
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from core.ops.runtime_paths import RUNTIME_ISOLATION_LOG, ensure_runtime_dirs

log = logging.getLogger(__name__)

# Keys that belong ONLY in shadow runtime (never live)
SHADOW_ONLY_KEYS: frozenset[str] = frozenset(
    {
        "shadow_portfolios",
        "policy_rankings",
        "missed_edge_stats",
        "regime_strategy_map",
        "shadow_positions",
        "shadow_feedback",
        "shadow_meta",
        "ml_learning",
        "shadow_governance",
        "policies",
        "shadow_lab",
    }
)

# Keys that belong ONLY in live runtime (never shadow)
LIVE_ONLY_KEYS: frozenset[str] = frozenset(
    {
        "positions",
        "risk_exposure",
        "recovery_status",
        "trading_paused",
        "trading_pause_reason",
        "open_positions_engine",
        "open_positions_risk",
        "reconcile_status",
        "wallet_inventory_audit",
        "exposure_governance",
        "execution_governance",
        "cash_quote",
        "crypto_mtm_quote",
        "equity_quote",
        "current_equity",
        "quote_asset",
        "true_pnl_quote",
        "true_pnl_pct",
        "trading_pnl_quote",
        "trading_pnl_pct",
        "recent_trades",
        "realized_stats",
        "api_health",
        "exchange_ready",
        "safe_mode",
        "foundation_health",
    }
)

_ISOLATION_LOGGER: logging.Logger | None = None


def _isolation_logger() -> logging.Logger:
    global _ISOLATION_LOGGER
    if _ISOLATION_LOGGER is not None:
        return _ISOLATION_LOGGER
    ensure_runtime_dirs()
    iso = logging.getLogger("runtime_isolation")
    iso.setLevel(logging.INFO)
    if not iso.handlers:
        handler = RotatingFileHandler(
            RUNTIME_ISOLATION_LOG,
            maxBytes=2_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(message)s")
        )
        iso.addHandler(handler)
    _ISOLATION_LOGGER = iso
    return iso


def log_isolation(
    event: str,
    *,
    level: int = logging.INFO,
    **fields: Any,
) -> None:
    parts = [f"event={event}"]
    for k, v in sorted(fields.items()):
        parts.append(f"{k}={v}")
    msg = " ".join(parts)
    _isolation_logger().log(level, msg)
    if level >= logging.ERROR:
        log.log(level, "[RUNTIME_ISOLATION] %s", msg)


def strip_shadow_keys(fields: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split incoming fields into live-safe vs shadow-only (for redirect)."""
    live: dict[str, Any] = {}
    shadow: dict[str, Any] = {}
    for k, v in fields.items():
        if k in SHADOW_ONLY_KEYS:
            shadow[k] = v
        else:
            live[k] = v
    return live, shadow


def detect_live_contamination(payload: dict[str, Any]) -> list[str]:
    """Return shadow key names found in a live runtime payload."""
    return sorted(k for k in SHADOW_ONLY_KEYS if k in payload and payload[k] not in (None, {}, []))


def detect_shadow_contamination(payload: dict[str, Any]) -> list[str]:
    """Return live key names found in a shadow runtime payload."""
    found: list[str] = []
    for k in LIVE_ONLY_KEYS:
        if k not in payload:
            continue
        v = payload[k]
        if v in (None, {}, [], 0, 0.0, "", False):
            continue
        found.append(k)
    return sorted(found)


def validate_runtime_payload(
    payload: dict[str, Any],
    *,
    runtime_type: str,
    writer: str,
    path: str,
) -> bool:
    """
    Emit CRITICAL on contamination. Returns False if contamination detected.
    """
    if runtime_type == "live":
        bad = detect_live_contamination(payload)
        if bad:
            log_isolation(
                "CONTAMINATION_LIVE_HAS_SHADOW",
                level=logging.CRITICAL,
                writer=writer,
                path=path,
                keys=",".join(bad),
            )
            return False
    elif runtime_type == "shadow":
        bad = detect_shadow_contamination(payload)
        if bad:
            log_isolation(
                "CONTAMINATION_SHADOW_HAS_LIVE",
                level=logging.CRITICAL,
                writer=writer,
                path=path,
                keys=",".join(bad),
            )
            return False
    log_isolation(
        "VALIDATION_OK",
        runtime_type=runtime_type,
        writer=writer,
        path=path,
        cycle=payload.get("cycle", 0),
    )
    return True


def log_runtime_write(
    *,
    runtime_type: str,
    owner: str,
    path: str,
    ok: bool,
    cycle: int = 0,
) -> None:
    forensic = ""
    try:
        from core.ops.runtime_authority import forensic_fields

        forensic = forensic_fields()
    except Exception:
        pass
    log_isolation(
        "RUNTIME_WRITE",
        runtime_type=runtime_type,
        owner=owner,
        path=path,
        ok=ok,
        cycle=cycle,
        ts=time.time(),
        forensic=forensic,
    )
