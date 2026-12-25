"""
bybit_ws_wallet_writer.py

Listens to BybitWsCache wallet events and flushes wallet state to a shared
JSON file that the Streamlit dashboard can poll for near-realtime equity display.

File written: data/live/ws_wallet_state.json
Written atomically (tmp → rename) to avoid dashboard reading a partial file.

Schema written:
{
    "ts":           1234567890.123,   # unix timestamp of last WS event
    "equity":       101.03,           # totalEquity from Bybit (USDT, all coins included)
    "available":    94.24,            # totalAvailableBalance
    "wallet":       94.38,            # totalWalletBalance
    "usdt_free":    94.3848,          # free USDT
    "coins": {                        # per-coin wallet balances
        "USDT": 94.3848,
        "HYPE": 0.09290700
    },
    "source": "websocket"
}
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# ── target file ──────────────────────────────────────────────────────────────
_REPO = Path(__file__).resolve().parents[2]
WS_WALLET_STATE_PATH = _REPO / "data" / "live" / "ws_wallet_state.json"

# write at most once every N seconds to avoid hammering disk on fast WS bursts
_MIN_WRITE_INTERVAL_S: float = 0.5

_last_write_ts: float = 0.0


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    """Write JSON atomically via tmp → rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, path)
    except Exception as exc:
        log.debug("[WS_WALLET_WRITER] atomic write failed: %s", exc)
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


def on_wallet_event(kind: str, payload: dict[str, Any]) -> None:
    """
    Registered as a BybitWsCache listener.
    Called every time the WS receives a wallet topic message.

    kind == "wallet"  →  payload is the CachedSnapshot.data dict from
                          BybitWsCache.update_wallet().
    """
    if kind != "wallet":
        return

    global _last_write_ts
    now = time.time()
    if now - _last_write_ts < _MIN_WRITE_INTERVAL_S:
        return

    equity    = float(payload.get("equity")    or 0.0)
    available = float(payload.get("available") or 0.0)
    wallet    = float(payload.get("wallet")    or 0.0)
    usdt_free = float(payload.get("USDT")      or 0.0)
    coins: dict[str, float] = {}
    raw_total = payload.get("total")
    if isinstance(raw_total, dict):
        for coin, bal in raw_total.items():
            try:
                v = float(bal or 0.0)
            except (TypeError, ValueError):
                continue
            if v > 0:
                coins[str(coin).upper()] = v

    record: dict[str, Any] = {
        "ts":        now,
        "equity":    equity,
        "available": available,
        "wallet":    wallet,
        "usdt_free": usdt_free,
        "coins":     coins,
        "source":    "websocket",
    }

    _atomic_write(WS_WALLET_STATE_PATH, record)
    _last_write_ts = now

    log.debug(
        "[WS_WALLET_WRITER] wrote equity=%.4f usdt=%.4f coins=%s",
        equity, usdt_free, list(coins.keys()),
    )


def register(cache: Any) -> None:
    """
    Register on_wallet_event as a listener on a BybitWsCache instance.

    Usage (in bybit_ws_bootstrap.py or bybit_ws_manager.py after auth):
        from core.exchange.bybit_ws_wallet_writer import register
        register(mgr.cache)
    """
    try:
        cache.register_listener(on_wallet_event)
        log.info("[WS_WALLET_WRITER] registered on BybitWsCache → %s", WS_WALLET_STATE_PATH)
    except Exception as exc:
        log.warning("[WS_WALLET_WRITER] register failed (non-fatal): %s", exc)
