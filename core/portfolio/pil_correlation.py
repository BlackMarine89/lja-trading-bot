"""PIL rolling BTC correlation and portfolio beta — read-only."""

from __future__ import annotations

import logging
import time
from typing import Any, Sequence

import config

log = logging.getLogger(__name__)

_CORR_CACHE: dict[str, tuple[float, dict[str, float]]] = {}
_CACHE_TTL_S = 3600.0

BETA_LEVELS = ("LOW", "MEDIUM", "HIGH", "EXTREME")


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def _btc_pair() -> str:
    q = str(getattr(config, "QUOTE_ASSET", "USDT") or "USDT").upper()
    return str(getattr(config, "BTC_PAIR", f"BTC/{q}") or f"BTC/{q}")


def _closes(pair: str, *, bars: int) -> list[float]:
    try:
        import data as d

        tf = str(getattr(config, "PIL_CORR_TIMEFRAME", "1h") or "1h")
        ohlcv = d.fetch_ohlcv(pair, timeframe=tf, limit=max(bars + 2, 24))
        if not ohlcv or len(ohlcv) < 10:
            return []
        return [float(c[4]) for c in ohlcv if len(c) > 4 and float(c[4]) > 0]
    except Exception:
        log.debug("[PIL_CORR] ohlcv failed pair=%s", pair, exc_info=True)
        return []


def _returns(closes: list[float]) -> list[float]:
    out: list[float] = []
    for i in range(1, len(closes)):
        p0, p1 = closes[i - 1], closes[i]
        if p0 > 0:
            out.append((p1 - p0) / p0)
    return out


def _pearson(a: list[float], b: list[float]) -> float:
    n = min(len(a), len(b))
    if n < 8:
        return 0.0
    a, b = a[-n:], b[-n:]
    ma = sum(a) / n
    mb = sum(b) / n
    num = sum((a[i] - ma) * (b[i] - mb) for i in range(n))
    da = sum((x - ma) ** 2 for x in a) ** 0.5
    db = sum((x - mb) ** 2 for x in b) ** 0.5
    if da <= 0 or db <= 0:
        return 0.0
    return max(-1.0, min(1.0, num / (da * db)))


def pair_btc_correlations(pair: str) -> dict[str, float]:
    """Rolling correlation vs BTC for 7d / 14d / 30d windows (hourly bars)."""
    now = time.time()
    ck = str(pair or "").upper()
    hit = _CORR_CACHE.get(ck)
    if hit and (now - hit[0]) < _CACHE_TTL_S:
        return dict(hit[1])

    btc = _btc_pair()
    if ck.replace("/", "") == btc.replace("/", ""):
        row = {"corr_7d": 1.0, "corr_14d": 1.0, "corr_30d": 1.0, "beta_proxy": 1.0}
        _CORR_CACHE[ck] = (now, row)
        return dict(row)

    windows = {"corr_7d": 7 * 24, "corr_14d": 14 * 24, "corr_30d": 30 * 24}
    btc_closes = _closes(btc, bars=windows["corr_30d"])
    btc_ret = _returns(btc_closes)
    pair_closes = _closes(pair, bars=windows["corr_30d"])
    pair_ret = _returns(pair_closes)
    row: dict[str, float] = {}
    for key, bars in windows.items():
        br = btc_ret[-bars:] if len(btc_ret) >= bars else btc_ret
        pr = pair_ret[-bars:] if len(pair_ret) >= bars else pair_ret
        row[key] = round(_pearson(pr, br), 4)
    row["beta_proxy"] = round(row.get("corr_30d", 0.0), 4)
    _CORR_CACHE[ck] = (now, row)
    return dict(row)


def beta_level(score: float) -> str:
    s = abs(_f(score))
    if s >= 0.82:
        return "EXTREME"
    if s >= 0.68:
        return "HIGH"
    if s >= 0.45:
        return "MEDIUM"
    return "LOW"


def portfolio_btc_exposure(
    positions: Sequence[Any],
    *,
    equity_quote: float = 0.0,
) -> dict[str, Any]:
    """Weighted average BTC correlation across open book."""
    rows: list[dict[str, Any]] = []
    weighted = 0.0
    total_w = 0.0
    for pos in positions or []:
        pair = str(getattr(pos, "pair", "") or (pos.get("pair") if isinstance(pos, dict) else "") or "")
        if not pair:
            continue
        corr = pair_btc_correlations(pair)
        qty = abs(_f(getattr(pos, "qty", 0) or (pos.get("qty") if isinstance(pos, dict) else 0)))
        px = _f(
            getattr(pos, "current_price", 0)
            or getattr(pos, "entry_price", 0)
            or (pos.get("current_price") if isinstance(pos, dict) else 0)
            or (pos.get("entry") if isinstance(pos, dict) else 0)
        )
        w = qty * px if qty > 0 and px > 0 else 1.0
        c30 = abs(_f(corr.get("corr_30d")))
        weighted += c30 * w
        total_w += w
        rows.append({"pair": pair, "weight_quote": round(w, 2), **corr})
    beta = weighted / total_w if total_w > 0 else 0.0
    level = beta_level(beta)
    return {
        "portfolio_btc_beta": round(beta, 4),
        "portfolio_btc_beta_level": level,
        "pair_correlations": rows,
        "position_count": len(rows),
    }
