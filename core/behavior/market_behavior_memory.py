"""Rolling behavioral memory per pair — derived diagnostics for telemetry."""

from __future__ import annotations

import json
import logging
import math
import os
import statistics
import tempfile
import time
from collections import deque
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_DEFAULT_CACHE = os.path.join(_REPO, "data", "market_behavior_memory.json")

_MAXLEN = max(5, min(40, int(getattr(config, "BEHAVIOR_MEMORY_CYCLES_PER_PAIR", 20) or 20)))

_MEMORY: dict[str, deque[dict[str, Any]]] = {}
_LAST_DISK_FLUSH: float = 0.0


def memory_path() -> str:
    return str(getattr(config, "BEHAVIOR_MEMORY_PATH", _DEFAULT_CACHE) or _DEFAULT_CACHE)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return d
        return v
    except Exception:
        return d


def load_disk_cache_into_memory(max_pairs: int = 64) -> None:
    path = memory_path()
    if not os.path.isfile(path):
        return
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        pairs = raw.get("pairs") if isinstance(raw, dict) else None
        if not isinstance(pairs, dict):
            return
        n = 0
        for p, rows in pairs.items():
            if n >= max_pairs:
                break
            if not isinstance(rows, list):
                continue
            dq = _MEMORY.setdefault(str(p), deque(maxlen=_MAXLEN))
            for row in rows[-_MAXLEN:]:
                if isinstance(row, dict):
                    dq.append(row)
            n += 1
    except Exception:
        log.debug("[BEHAVIOR] disk warm load skipped", exc_info=True)


def _flush_locked(ts: float) -> None:
    global _LAST_DISK_FLUSH
    path = memory_path()
    d = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(d, exist_ok=True)
    snapshot: dict[str, Any] = {
        "updated_at": ts,
        "pairs": {k: list(v)[-_MAXLEN:] for k, v in list(_MEMORY.items())},
    }
    fd, tmp = tempfile.mkstemp(prefix=".bh_mem_", suffix=".json", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1  # ownership transferred to file object
            json.dump(snapshot, f, indent=2, allow_nan=False)
        os.replace(tmp, path)
        _LAST_DISK_FLUSH = ts
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        log.debug("[BEHAVIOR] disk flush failed", exc_info=True)
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


def maybe_persist_behavior_memory(now: float | None = None) -> None:
    if not bool(getattr(config, "BEHAVIOR_MEMORY_DISK_PERSIST_ENABLED", False)):
        return
    ts = float(now or time.time())
    interval = float(getattr(config, "BEHAVIOR_MEMORY_FLUSH_INTERVAL_S", 120) or 120)
    global _LAST_DISK_FLUSH
    if ts - _LAST_DISK_FLUSH < interval:
        return
    _flush_locked(ts)


def record_cycle_tick(
    pair: str,
    *,
    imbalance: float,
    spread_pct: float,
    trap_probability: float,
    exec_quality: float,
    sell_wall: bool,
    buy_support: bool,
    regime: str,
    atr_pct: float,
    volatility_state: str = "",
) -> dict[str, Any]:
    dq = _MEMORY.setdefault(str(pair), deque(maxlen=_MAXLEN))
    row = {
        "ts": time.time(),
        "imbalance": round(_f(imbalance, 1.0), 4),
        "spread_pct": round(_f(spread_pct), 6),
        "trap_probability": round(_f(trap_probability), 4),
        "exec_quality": round(_f(exec_quality, 0.5), 4),
        "sell_wall": bool(sell_wall),
        "buy_support": bool(buy_support),
        "regime": str(regime or "")[:32],
        "atr_pct": round(_f(atr_pct, 0.02), 6),
        "volatility_state": str(volatility_state or "")[:24],
    }
    dq.append(row)
    maybe_persist_behavior_memory(row["ts"])
    derived = derived_metrics(pair)
    label = summarize_behavior(pair, derived)
    log.info(
        "[BEHAVIOR] pair=%s persistent_ask_pressure=%.2f trap_acceleration=%s behavior=%s",
        pair,
        derived.get("persistent_ask_pressure", 0),
        derived.get("trap_acceleration"),
        label,
    )
    return derived


def derived_metrics(pair: str) -> dict[str, Any]:
    dq = _MEMORY.get(pair) or deque()
    if not dq:
        return {
            "persistent_ask_pressure": 0.0,
            "persistent_buy_absorption": 0.0,
            "trap_acceleration": "UNKNOWN",
            "spread_instability": 0.0,
            "liquidity_decay": 0.0,
            "momentum_exhaustion": 0.0,
            "behavior_stability_score": 0.5,
        }

    imb = [_f(r.get("imbalance"), 1.0) for r in dq]
    spr = [_f(r.get("spread_pct")) for r in dq]
    trap = [_f(r.get("trap_probability")) for r in dq]
    atrs = [_f(r.get("atr_pct")) for r in dq]

    ask_pressure = 1.0 - min(1.0, statistics.mean([(1.0 - min(i, 2.5) / 2.5) for i in imb]))
    absorption = statistics.mean(
        [
            (1.0 if r.get("buy_support") else 0.35) * min(_f(r.get("imbalance"), 1.0), 2.0) / 2.0
            for r in dq
        ]
    )

    accel = "FLAT"
    if len(trap) >= 3:
        d = trap[-1] - trap[-3]
        if d > 0.035:
            accel = "UP"
        elif d < -0.035:
            accel = "DOWN"

    spr_sigma = statistics.pstdev(spr) if len(spr) > 2 else float(abs(spr[-1] - spr[0]) if spr else 0)
    instability = float(min(1.0, spr_sigma / max(0.03, statistics.mean(spr) if spr else 0.03)))

    liq_decay = float(max(0.0, 1.0 - min(statistics.mean(imb) if imb else 1.0, 2.0) / 2.0))
    atr_spike_ratio = atrs[-1] / max(1e-9, statistics.mean(atrs[:-1]) if len(atrs) > 2 else atrs[-1])
    exhaustion = float(min(1.0, max(0.0, atr_spike_ratio - 1.0)))

    imb_std = statistics.pstdev(imb) if len(imb) > 3 else float(abs(imb[-1] - imb[0]) if imb else 0)
    stability = float(max(0.0, 1.0 - min(1.0, imb_std)))

    out = {
        "persistent_ask_pressure": round(ask_pressure, 3),
        "persistent_buy_absorption": round(absorption, 3),
        "trap_acceleration": accel,
        "spread_instability": round(instability, 3),
        "liquidity_decay": round(liq_decay, 3),
        "momentum_exhaustion": round(exhaustion, 3),
        "behavior_stability_score": round(stability, 3),
    }
    return out


def summarize_behavior(pair: str, derived: dict[str, Any] | None = None) -> str:
    d = derived if derived is not None else derived_metrics(pair)
    trap_a = str(d.get("trap_acceleration") or "FLAT")
    ask_p = float(d.get("persistent_ask_pressure") or 0)
    instability = float(d.get("spread_instability") or 0)
    exhaust = float(d.get("momentum_exhaustion") or 0)
    dq = _MEMORY.get(pair) or deque()
    last_wall = bool(dq[-1].get("sell_wall")) if dq else False

    labels: list[str] = []
    if ask_p > 0.62 and trap_a == "UP":
        labels.append("EUPHORIC_TRAP_RALLY")
    if exhaust > 0.45:
        labels.append("EXHAUSTION_SIGNAL")
    if instability > 0.55:
        labels.append("SPREAD_CHAOS")
    if last_wall:
        labels.append("SUPPLY_CLUSTER")
    if not labels:
        labels.append("NORMAL")
    return "|".join(labels[:3])


def get_last_cycle_row(pair: str) -> dict[str, Any]:
    dq = _MEMORY.get(pair)
    if not dq:
        return {}
    try:
        return dict(dq[-1])
    except Exception:
        return {}
