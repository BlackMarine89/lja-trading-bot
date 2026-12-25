"""
Pair churn guard — block re-entry after repeated orphan adoptions / poll timeouts.

Prevents ROAM/CTC-style buy→timeout→adopt loops from repeating on the same pair.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import config

log = logging.getLogger(__name__)


def _event_history(engine: Any | None) -> dict[str, list[dict[str, Any]]]:
    if engine is None:
        return {}
    raw = getattr(engine, "_pair_orphan_events", None)
    if not isinstance(raw, dict):
        raw = {}
        setattr(engine, "_pair_orphan_events", raw)
    return raw


def _ban_map(engine: Any | None) -> dict[str, float]:
    if engine is None:
        return {}
    raw = getattr(engine, "_pair_churn_ban_until", None)
    if not isinstance(raw, dict):
        raw = {}
        setattr(engine, "_pair_churn_ban_until", raw)
    return raw


def _window_s() -> float:
    return float(getattr(config, "LIVE_PAIR_ORPHAN_BAN_WINDOW_S", 86400) or 86400)


def _ban_threshold() -> int:
    return int(getattr(config, "LIVE_PAIR_ORPHAN_BAN_COUNT", 2) or 2)


def _ban_duration_s() -> float:
    return float(getattr(config, "LIVE_PAIR_ORPHAN_BAN_DURATION_S", 86400) or 86400)


def _prune_events(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cutoff = time.time() - _window_s()
    return [r for r in rows if float(r.get("ts") or 0) >= cutoff]


def record_orphan_event(
    engine: Any | None,
    pair: str,
    *,
    kind: str = "adoption",
    detail: str = "",
) -> None:
    """Record orphan/poll-timeout event; ban pair when threshold exceeded in window."""
    if not pair or engine is None or _ban_threshold() <= 0:
        return
    ps = str(pair).strip()
    hist = _event_history(engine)
    rows = _prune_events(list(hist.get(ps) or []))
    rows.append({"ts": time.time(), "kind": str(kind), "detail": str(detail)[:120]})
    hist[ps] = rows

    threshold = _ban_threshold()
    if len(rows) < threshold:
        return

    until = time.time() + _ban_duration_s()
    _ban_map(engine)[ps] = until
    log.warning(
        "[PAIR_CHURN_BAN] pair=%s events=%s window_h=%.1f banned_h=%.1f kinds=%s",
        ps,
        len(rows),
        _window_s() / 3600.0,
        _ban_duration_s() / 3600.0,
        ",".join(sorted({str(r.get("kind") or "") for r in rows})),
    )
    try:
        from core.ops.runtime_incidents import record_incident

        record_incident(
            "pair_churn_ban",
            detail=f"pair={ps} events={len(rows)} window_s={_window_s():.0f}",
            pair=ps,
            event_count=len(rows),
        )
    except Exception:
        pass


def record_stop_loss_churn(
    engine: Any | None,
    pair: str,
    *,
    exit_reason: str = "",
) -> None:
    """Ban pair after repeated STOP LOSS exits within the churn window (24h default)."""
    if not pair or engine is None:
        return
    reason_u = str(exit_reason or "").upper()
    if "STOP LOSS" not in reason_u or "TRAIL" in reason_u:
        return
    record_orphan_event(
        engine,
        pair,
        kind="stop_loss",
        detail=str(exit_reason or "")[:120],
    )


def record_poll_timeout_risk(
    engine: Any | None,
    pair: str,
    *,
    order_id: str = "",
) -> None:
    record_orphan_event(
        engine,
        pair,
        kind="poll_timeout",
        detail=f"order_id={order_id}",
    )
    if engine is not None:
        setattr(engine, "_urgent_wallet_sync", True)
    try:
        from core.ops.runtime_incidents import record_incident

        record_incident(
            "bybit_poll_timeout",
            detail=f"pair={pair} order_id={order_id}",
            pair=pair,
        )
    except Exception:
        pass


def is_pair_churn_banned(engine: Any | None, pair: str) -> tuple[bool, str]:
    if not pair or engine is None:
        return False, ""
    ps = str(pair).strip()
    until = float(_ban_map(engine).get(ps) or 0)
    remain = until - time.time()
    if remain <= 0:
        if until > 0:
            _ban_map(engine).pop(ps, None)
        return False, ""
    return True, f"pair_churn_ban:{remain:.0f}s"


def churn_event_count(engine: Any | None, pair: str) -> int:
    if not pair or engine is None:
        return 0
    return len(_prune_events(list(_event_history(engine).get(str(pair).strip()) or [])))
