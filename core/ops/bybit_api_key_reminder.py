"""Backward-compatible wrapper — use core.ops.api_key_reminder."""

from __future__ import annotations

from core.ops.api_key_reminder import (
    dashboard_alerts,
    maybe_notify_telegram,
    snapshot_for,
    SPECS,
)

_spec = next(s for s in SPECS if s.exchange_id == "bybit")


def snapshot(*, now: float | None = None):
    return snapshot_for(_spec, now=now)
