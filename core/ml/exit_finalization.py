"""
One-shot position close finalization — prevents duplicate SL + MANUAL_OVERRIDE telemetry.
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

log = logging.getLogger(__name__)

_ALLOWED_SOURCES = frozenset(
    {
        "STOP_LOSS",
        "TAKE_PROFIT",
        "TRAILING_STOP",
        "MANUAL_OVERRIDE",
        "RECONCILE_CLOSE",
        "TIME_EXIT",
        "ROTATION_EXIT",
        "ADAPTIVE_EXIT",
        "SL",
        "TP",
        "TRAIL",
        "MAX_HOLD",
        "REGIME_SHIFT",
        "CONTINUATION_FAILURE",
        "TRAP_VETO",
        "PQS_COLLAPSE",
        "STALE_POSITION",
        "ZOMBIE_PRESSURE",
        "WEAK_TREND_DECAY",
        "ROTATION_EVICT",
    }
)

_FINALIZED_UUIDS: set[str] = set()


def normalize_close_source(reason: str) -> str:
    r = str(reason or "").strip().upper()
    if not r:
        return "MANUAL_OVERRIDE"
    if "MANUAL" in r or "EXTERNAL" in r:
        return "MANUAL_OVERRIDE"
    if r in ("SL", "SL_SOFT") or ("STOP" in r and "LOSS" in r):
        return "STOP_LOSS"
    if r in ("TP",) or ("TAKE" in r and "PROFIT" in r):
        return "TAKE_PROFIT"
    if "TRAIL" in r:
        return "TRAILING_STOP"
    if "RECON" in r:
        return "RECONCILE_CLOSE"
    if r in _ALLOWED_SOURCES:
        return r
    return r.replace(" ", "_")[:48]


def ensure_close_uuid(position: Any) -> str:
    if isinstance(position, dict):
        cu = str(position.get("close_uuid") or "").strip()
        if not cu:
            cu = uuid.uuid4().hex[:16]
            position["close_uuid"] = cu
        return cu
    cu = str(getattr(position, "close_uuid", "") or "").strip()
    if not cu:
        cu = uuid.uuid4().hex[:16]
        try:
            setattr(position, "close_uuid", cu)
        except Exception:
            pass
    return cu


def _position_key(position: Any) -> str:
    if isinstance(position, dict):
        pair = str(position.get("pair") or "")
        pid = str(position.get("id") or position.get("position_id") or "")
        opened = int(float(position.get("opened_at") or position.get("entry_ts") or 0))
        policy = str(position.get("policy_id") or position.get("policy") or "")
        return f"{policy}|{pair}|{pid}|{opened}"
    pair = str(getattr(position, "pair", "") or "")
    pid = str(getattr(position, "id", "") or "")
    opened = int(float(getattr(position, "opened_at", 0) or 0))
    policy = str(getattr(position, "policy_id", "") or "")
    return f"{policy}|{pair}|{pid}|{opened}"


def is_close_finalized(position: Any) -> bool:
    if isinstance(position, dict):
        return bool(position.get("close_finalized"))
    return bool(getattr(position, "close_finalized", False))


def try_begin_close_finalization(
    position: Any,
    *,
    source: str,
    close_ts: float | None = None,
) -> tuple[bool, str, str]:
    """
    Returns (allowed, close_uuid, normalized_source).
    First successful caller wins; later paths are NOOP.
    """
    norm = normalize_close_source(source)
    cu = ensure_close_uuid(position)
    key = _position_key(position)

    if is_close_finalized(position):
        existing = ""
        if isinstance(position, dict):
            existing = str(position.get("close_source") or "")
        else:
            existing = str(getattr(position, "close_source", "") or "")
        log.info(
            "[EXIT_FINALIZATION_SKIP] pair=%s existing_source=%s incoming_source=%s uuid=%s",
            _pair_from(position),
            existing or "?",
            norm,
            cu,
        )
        return False, cu, norm

    if cu in _FINALIZED_UUIDS:
        log.info(
            "[EXIT_FINALIZATION_SKIP] pair=%s existing_source=uuid_cache incoming_source=%s uuid=%s",
            _pair_from(position),
            norm,
            cu,
        )
        return False, cu, norm

    ts = float(close_ts if close_ts is not None else time.time())
    _FINALIZED_UUIDS.add(cu)
    if isinstance(position, dict):
        position["close_finalized"] = True
        position["close_source"] = norm
        position["close_ts"] = ts
        position["close_uuid"] = cu
        position["_finalize_key"] = key
    else:
        try:
            setattr(position, "close_finalized", True)
            setattr(position, "close_source", norm)
            setattr(position, "close_ts", ts)
            setattr(position, "close_uuid", cu)
        except Exception:
            pass

    log.info(
        "[EXIT_FINALIZED] pair=%s source=%s uuid=%s",
        _pair_from(position),
        norm,
        cu,
    )
    return True, cu, norm


def _pair_from(position: Any) -> str:
    if isinstance(position, dict):
        return str(position.get("pair") or "-")
    return str(getattr(position, "pair", "-") or "-")


def analytics_dedup_key(rec: dict[str, Any]) -> str:
    ctid = str(rec.get("canonical_trade_id") or "").strip()
    if ctid:
        return ctid
    cu = str(rec.get("close_uuid") or "").strip()
    if cu:
        return cu
    return (
        f"{rec.get('policy_id') or rec.get('policy') or ''}|"
        f"{rec.get('pair') or ''}|"
        f"{int(float(rec.get('closed_at') or 0))}|"
        f"{rec.get('exit_reason') or ''}"
    )


def register_pair_close(engine: Any, pair: str) -> None:
    """Record a bot-initiated close so reconcile/MANUAL_OVERRIDE skips this pair briefly."""
    if engine is None or not pair:
        return
    closes = getattr(engine, "_recent_pair_closes", None)
    if not isinstance(closes, dict):
        closes = {}
        try:
            engine._recent_pair_closes = closes
        except Exception:
            return
    closes[str(pair)] = time.monotonic()
    try:
        from core.ops.wallet_monitoring import register_debris_on_close

        register_debris_on_close(engine, str(pair))
    except Exception:
        log.debug("[WALLET_DEBRIS] register on close skipped pair=%s", pair, exc_info=True)


def pair_recently_closed(engine: Any, pair: str, grace_sec: float = 75.0) -> bool:
    """True when this pair was closed by the bot within ``grace_sec``."""
    if engine is None or not pair:
        return False
    closes = getattr(engine, "_recent_pair_closes", None)
    if not isinstance(closes, dict):
        return False
    tmono = closes.get(str(pair))
    if tmono is None:
        return False
    return (time.monotonic() - float(tmono)) < float(grace_sec)


def reset_finalization_cache_for_tests() -> None:
    _FINALIZED_UUIDS.clear()
