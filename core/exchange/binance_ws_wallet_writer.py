"""
Binance WS wallet → data/live/ws_wallet_state.json (dashboard near-realtime equity).
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
WS_WALLET_STATE_PATH = _REPO / "data" / "live" / "ws_wallet_state.json"
_MIN_WRITE_INTERVAL_S = 0.5
_last_write_ts: float = 0.0


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, path)
    except Exception as exc:
        log.debug("[BINANCE_WS_WALLET_WRITER] atomic write failed: %s", exc)
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


def _equity_from_totals(totals: dict[str, float]) -> tuple[float, float]:
    usdt_free = float(totals.get("USDT") or 0)
    try:
        from data import mark_to_market_crypto_usdt

        crypto_mtm, _ = mark_to_market_crypto_usdt({"total": totals})
        return usdt_free + crypto_mtm, usdt_free
    except Exception:
        return usdt_free, usdt_free


def on_wallet_event(kind: str, payload: dict[str, Any]) -> None:
    if kind != "wallet":
        return

    global _last_write_ts
    now = time.time()
    if now - _last_write_ts < _MIN_WRITE_INTERVAL_S:
        return

    raw_total = payload.get("total")
    coins: dict[str, float] = {}
    if isinstance(raw_total, dict):
        for coin, bal in raw_total.items():
            try:
                v = float(bal or 0.0)
            except (TypeError, ValueError):
                continue
            if v > 0:
                coins[str(coin).upper()] = v

    equity, usdt_free = _equity_from_totals(coins)
    record = {
        "ts": now,
        "equity": equity,
        "available": usdt_free,
        "wallet": equity,
        "usdt_free": usdt_free,
        "coins": coins,
        "source": "websocket",
        "exchange": "binance",
    }
    _atomic_write(WS_WALLET_STATE_PATH, record)
    _last_write_ts = now
    log.debug("[BINANCE_WS_WALLET_WRITER] equity=%.4f usdt=%.4f", equity, usdt_free)


def register(cache: Any) -> None:
    try:
        cache.register_listener(on_wallet_event)
        log.info("[BINANCE_WS_WALLET_WRITER] registered → %s", WS_WALLET_STATE_PATH)
    except Exception as exc:
        log.warning("[BINANCE_WS_WALLET_WRITER] register failed: %s", exc)
