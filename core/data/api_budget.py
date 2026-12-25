"""
Global exchange API request budget — sliding 60s window.

Priority: HIGH (execution/positions) > MEDIUM (watchlist) > LOW (exploratory).
Bybit default limit is 3000/min (config); Indodax 180/min.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Optional

import config

# Priority constants
PRIORITY_HIGH = 0
PRIORITY_MEDIUM = 1
PRIORITY_LOW = 2

_LOCK = threading.Lock()
_REQUEST_TIMES: deque[float] = deque()
_BY_ENDPOINT: dict[str, int] = {}
_THROTTLE_COUNT = 0
_DENIED_COUNT = 0
_CACHE_HITS = 0
_CACHE_MISSES = 0
_PAUSED_LOW = False
_COOLDOWN_UNTIL = 0.0
_IP_BANNED_UNTIL = 0.0
_DUPLICATE_COUNT = 0
_RECENT_REQUEST_KEYS: deque[tuple[str, float]] = deque(maxlen=800)
_DUPLICATE_WINDOW_S = 3.0
_REQUEST_WEIGHTS: deque[tuple[float, int]] = deque()
_EXEC_REQUEST_TIMES: deque[float] = deque()

# Binance approximate REST weights (see Binance API docs).
_ENDPOINT_WEIGHT: dict[str, int] = {
    "ticker_all": 40,
    "balance": 20,
    "orderbook": 10,
    "ohlcv": 2,
    "ticker": 1,
    "ohlcv_ws": 0,
    "ticker_ws": 0,
}


def endpoint_weight(endpoint: str) -> int:
    key = str(endpoint or "unknown").split("[", 1)[0].strip()
    return max(0, int(_ENDPOINT_WEIGHT.get(key, 1)))


def _weight_limit() -> int:
    lim = int(getattr(config, "API_BUDGET_WEIGHT_PER_MINUTE", 0) or 0)
    return max(0, lim)


def _prune_weights(now: Optional[float] = None) -> None:
    now = now if now is not None else time.time()
    window = 60.0
    while _REQUEST_WEIGHTS and now - _REQUEST_WEIGHTS[0][0] > window:
        _REQUEST_WEIGHTS.popleft()


def weight_used_last_minute() -> int:
    with _LOCK:
        _prune_weights()
        return sum(w for _, w in _REQUEST_WEIGHTS)


def weight_remaining() -> int:
    lim = _weight_limit()
    if lim <= 0:
        return 999_999
    return max(0, lim - weight_used_last_minute())


def _hybrid_split_enabled() -> bool:
    try:
        if not bool(getattr(config, "HYBRID_SPLIT_API_BUDGET", True)):
            return False
        from core.exchange.tradable_universe import hybrid_market_data_enabled

        return hybrid_market_data_enabled()
    except Exception:
        return False


def _is_screening_priority(priority: int) -> bool:
    return _hybrid_split_enabled() and int(priority) > int(PRIORITY_HIGH)


def _execution_limit() -> int:
    if _hybrid_split_enabled():
        return int(getattr(config, "API_BUDGET_EXECUTION_PER_MINUTE", 800) or 800)
    return _limit()


def _prune_exec(now: Optional[float] = None) -> None:
    now = now if now is not None else time.time()
    window = 60.0
    while _EXEC_REQUEST_TIMES and now - _EXEC_REQUEST_TIMES[0] > window:
        _EXEC_REQUEST_TIMES.popleft()


def execution_used_last_minute() -> int:
    with _LOCK:
        _prune_exec()
        return len(_EXEC_REQUEST_TIMES)


def execution_remaining() -> int:
    return max(0, _execution_limit() - execution_used_last_minute())


def _limit() -> int:
    return int(getattr(config, "API_BUDGET_PER_MINUTE", 180) or 180)


def _low_pause_remaining() -> int:
    explicit = int(getattr(config, "API_BUDGET_LOW_PAUSE_REMAINING", 0) or 0)
    if explicit > 0:
        return explicit
    ratio = float(getattr(config, "API_BUDGET_LOW_PAUSE_RATIO", 0.15) or 0.15)
    return max(20, int(_limit() * ratio))


def _med_pause_remaining() -> int:
    explicit = int(getattr(config, "API_BUDGET_MED_PAUSE_REMAINING", 0) or 0)
    if explicit > 0:
        return explicit
    ratio = float(getattr(config, "API_BUDGET_MED_PAUSE_RATIO", 0.06) or 0.06)
    return max(8, int(_limit() * ratio))


def _degraded_ratio() -> float:
    return min(0.99, max(0.5, float(getattr(config, "API_BUDGET_DEGRADED_RATIO", 0.85) or 0.85)))


def _prune(now: Optional[float] = None) -> None:
    now = now if now is not None else time.time()
    window = 60.0
    while _REQUEST_TIMES and now - _REQUEST_TIMES[0] > window:
        _REQUEST_TIMES.popleft()


def used_last_minute() -> int:
    with _LOCK:
        _prune()
        return len(_REQUEST_TIMES)


def remaining() -> int:
    return max(0, _limit() - used_last_minute())


def is_throttle_active() -> bool:
    with _LOCK:
        return _PAUSED_LOW or time.time() < _COOLDOWN_UNTIL


def can_request(priority: int = PRIORITY_MEDIUM, endpoint: str = "") -> bool:
    """Return True if a live HTTP/CCXT call is permitted."""
    with _LOCK:
        _prune()
        _prune_exec()
        _prune_weights()
        now = time.time()
        screening = _is_screening_priority(priority)
        if now < _IP_BANNED_UNTIL and priority >= PRIORITY_MEDIUM:
            if priority != PRIORITY_HIGH:
                return False
        wlim = _weight_limit()
        wneed = endpoint_weight(endpoint)
        wused = sum(w for _, w in _REQUEST_WEIGHTS)
        if wlim > 0 and wneed > 0:
            check_weight = screening or (
                not _hybrid_split_enabled() and priority != PRIORITY_HIGH
            )
            if check_weight and wused + wneed > wlim:
                return False
            low_w = max(20, int(wlim * float(getattr(config, "API_BUDGET_LOW_PAUSE_RATIO", 0.10) or 0.10)))
            if screening and priority == PRIORITY_LOW and wused + wneed > max(0, wlim - low_w):
                return False
        if now < _COOLDOWN_UNTIL and priority >= PRIORITY_MEDIUM:
            if priority == PRIORITY_HIGH:
                pass
            elif priority == PRIORITY_MEDIUM:
                rem_gate = execution_remaining_unsafe() if _hybrid_split_enabled() else remaining_unsafe()
                if rem_gate < 5:
                    return False
            elif priority == PRIORITY_LOW:
                return False

        if screening and wlim > 0:
            return True

        if _hybrid_split_enabled():
            rem = _execution_limit() - len(_EXEC_REQUEST_TIMES)
            eff_limit = _execution_limit()
        else:
            rem = _limit() - len(_REQUEST_TIMES)
            eff_limit = _limit()

        if priority == PRIORITY_HIGH:
            return True

        if rem <= 0:
            return False

        low_pause = max(20, int(eff_limit * float(getattr(config, "API_BUDGET_LOW_PAUSE_RATIO", 0.15) or 0.15)))
        med_pause = max(8, int(eff_limit * float(getattr(config, "API_BUDGET_MED_PAUSE_RATIO", 0.06) or 0.06)))
        explicit_low = int(getattr(config, "API_BUDGET_LOW_PAUSE_REMAINING", 0) or 0)
        explicit_med = int(getattr(config, "API_BUDGET_MED_PAUSE_REMAINING", 0) or 0)
        if explicit_low > 0:
            low_pause = explicit_low
        if explicit_med > 0:
            med_pause = explicit_med

        if _PAUSED_LOW and priority == PRIORITY_LOW:
            return False
        if rem <= low_pause and priority == PRIORITY_LOW:
            return False
        if rem <= med_pause and priority == PRIORITY_MEDIUM:
            return False
        return True


def remaining_unsafe() -> int:
    if _hybrid_split_enabled():
        return execution_remaining_unsafe()
    return max(0, _limit() - len(_REQUEST_TIMES))


def execution_remaining_unsafe() -> int:
    return max(0, _execution_limit() - len(_EXEC_REQUEST_TIMES))


def record_request(
    endpoint: str,
    priority: int = PRIORITY_MEDIUM,
    *,
    cached: bool = False,
    weight: int | None = None,
) -> None:
    global _CACHE_HITS, _CACHE_MISSES, _PAUSED_LOW, _DUPLICATE_COUNT
    with _LOCK:
        if cached:
            _CACHE_HITS += 1
            return
        _CACHE_MISSES += 1
        now = time.time()
        key = str(endpoint or "unknown")
        while _RECENT_REQUEST_KEYS and now - _RECENT_REQUEST_KEYS[0][1] > _DUPLICATE_WINDOW_S:
            _RECENT_REQUEST_KEYS.popleft()
        if any(k == key for k, _ in _RECENT_REQUEST_KEYS):
            _DUPLICATE_COUNT += 1
        _RECENT_REQUEST_KEYS.append((key, now))
        hybrid = _hybrid_split_enabled()
        screening = _is_screening_priority(priority)
        if hybrid:
            if not screening:
                _EXEC_REQUEST_TIMES.append(now)
                _prune_exec(now)
        else:
            _REQUEST_TIMES.append(now)
        w = int(weight) if weight is not None else endpoint_weight(key)
        if w > 0 and (not hybrid or screening):
            _REQUEST_WEIGHTS.append((now, w))
            _prune_weights(now)
        _BY_ENDPOINT[endpoint] = int(_BY_ENDPOINT.get(endpoint, 0) or 0) + 1
        _prune()
        if hybrid:
            rem = _execution_limit() - len(_EXEC_REQUEST_TIMES)
        else:
            rem = _limit() - len(_REQUEST_TIMES)
        _PAUSED_LOW = rem <= _low_pause_remaining()
        wlim = _weight_limit()
        if wlim > 0:
            wused = sum(wt for _, wt in _REQUEST_WEIGHTS)
            if wused > int(wlim * float(getattr(config, "API_BUDGET_DEGRADED_RATIO", 0.92) or 0.92)):
                _PAUSED_LOW = True


def throttle_backoff_seconds() -> float:
    """Exponential cooldown after 429: 2s → 5s → 10s → 20s."""
    with _LOCK:
        n = int(_THROTTLE_COUNT)
    steps = [2.0, 5.0, 10.0, 20.0]
    return steps[min(n, len(steps) - 1)]


def is_ip_banned() -> bool:
    with _LOCK:
        return time.time() < _IP_BANNED_UNTIL


def record_ip_ban(retry_after_sec: float | None = None) -> None:
    """Binance -1003 IP ban — block REST until ban expires; prefer cache/WS."""
    global _IP_BANNED_UNTIL, _PAUSED_LOW, _COOLDOWN_UNTIL, _THROTTLE_COUNT
    wait = float(retry_after_sec) if retry_after_sec is not None else 120.0
    wait = max(5.0, min(wait, 900.0))
    until = time.time() + wait
    with _LOCK:
        _IP_BANNED_UNTIL = max(_IP_BANNED_UNTIL, until)
        _COOLDOWN_UNTIL = max(_COOLDOWN_UNTIL, until)
        _PAUSED_LOW = True
        _THROTTLE_COUNT += 1
    try:
        from core.data.rate_limit_log import log_rate_limited

        log_rate_limited(
            "api_ip_ban",
            f"[API_BUDGET] IP ban active — REST paused {wait:.0f}s (use cache/WS)",
        )
    except Exception:
        pass


def should_prefer_cache_only() -> bool:
    """True when live REST should be avoided (IP ban or heavy throttle)."""
    with _LOCK:
        now = time.time()
        if now < _IP_BANNED_UNTIL:
            return True
        if now < _COOLDOWN_UNTIL:
            return True
        if _hybrid_split_enabled():
            rem = _execution_limit() - len(_EXEC_REQUEST_TIMES)
            med = max(8, int(_execution_limit() * float(getattr(config, "API_BUDGET_MED_PAUSE_RATIO", 0.06) or 0.06)))
        else:
            rem = _limit() - len(_REQUEST_TIMES)
            med = _med_pause_remaining()
        return rem <= med


def record_throttle(retry_after_sec: float | None = None) -> None:
    global _THROTTLE_COUNT, _PAUSED_LOW, _COOLDOWN_UNTIL
    wait = float(retry_after_sec) if retry_after_sec is not None else throttle_backoff_seconds()
    with _LOCK:
        _THROTTLE_COUNT += 1
        evt = _THROTTLE_COUNT
        _PAUSED_LOW = True
        _COOLDOWN_UNTIL = max(_COOLDOWN_UNTIL, time.time() + wait)
    try:
        from core.data.rate_limit_log import log_rate_limited

        log_rate_limited(
            "api_429",
            f"[API_BUDGET] throttle active — cooldown {wait:.0f}s (events={evt})",
        )
    except Exception:
        pass


def record_denied(endpoint: str = "") -> None:
    global _DENIED_COUNT
    with _LOCK:
        _DENIED_COUNT += 1


def get_budget_stats() -> dict[str, Any]:
    with _LOCK:
        _prune()
        _prune_exec()
        _prune_weights()
        used = len(_REQUEST_TIMES)
        exec_used = len(_EXEC_REQUEST_TIMES)
        lim = _limit()
        exec_lim = _execution_limit()
        hits = _CACHE_HITS
        misses = _CACHE_MISSES
        total = hits + misses
        wlim = _weight_limit()
        wused = sum(w for _, w in _REQUEST_WEIGHTS)
        hybrid = _hybrid_split_enabled()
        ascendex: dict[str, Any] = {}
        try:
            from core.exchange.ascendex_public import ascendex_budget_stats

            ascendex = ascendex_budget_stats()
        except Exception:
            ascendex = {}
        return {
            "limit_per_minute": exec_lim if hybrid else lim,
            "used_last_minute": exec_used if hybrid else used,
            "remaining": max(0, (exec_lim if hybrid else lim) - (exec_used if hybrid else used)),
            "execution_limit_per_minute": exec_lim,
            "execution_used_last_minute": exec_used,
            "execution_remaining": max(0, exec_lim - exec_used),
            "hybrid_split_budget": hybrid,
            "weight_limit_per_minute": wlim,
            "weight_used_last_minute": wused,
            "weight_remaining": max(0, wlim - wused) if wlim > 0 else 0,
            "throttle_count": _THROTTLE_COUNT,
            "denied_count": _DENIED_COUNT,
            "ip_banned": time.time() < _IP_BANNED_UNTIL,
            "ip_banned_until": _IP_BANNED_UNTIL if _IP_BANNED_UNTIL > 0 else 0.0,
            "cache_hits": hits,
            "cache_misses": misses,
            "cache_hit_ratio": round(hits / total, 3) if total else 0.0,
            "cache_hit_rate_pct": round(100.0 * hits / total, 1) if total else 0.0,
            "duplicate_count": _DUPLICATE_COUNT,
            "paused_low_priority": _PAUSED_LOW,
            "cooldown_active": time.time() < _COOLDOWN_UNTIL,
            "by_endpoint": dict(_BY_ENDPOINT),
            "degraded_mode": (
                time.time() < _IP_BANNED_UNTIL
                or _PAUSED_LOW
                or (
                    (exec_used if hybrid else used)
                    > int((exec_lim if hybrid else lim) * _degraded_ratio())
                )
            ),
            "ascendex": ascendex,
        }


def get_duplicate_stats() -> dict[str, Any]:
    with _LOCK:
        return {"duplicate_count": int(_DUPLICATE_COUNT), "window_s": _DUPLICATE_WINDOW_S}


def reset_duplicate_counter() -> None:
    global _DUPLICATE_COUNT
    with _LOCK:
        _DUPLICATE_COUNT = 0
