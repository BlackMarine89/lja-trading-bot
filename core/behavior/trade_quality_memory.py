"""
Trade Quality Memory — persistent behavioral memory from closed trades.

Builds decay-weighted expectancy per pair, regime, and setup type.
Reads ``data/trades.jsonl``; writes ``data/trade_quality_memory.json``.
"""

from __future__ import annotations

import json
import logging
import math
import os
import tempfile
import time
from collections import defaultdict
from typing import Any, Optional

import config

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_TRADES_JSONL = os.path.join(_REPO, "data", "trades.jsonl")
_MEMORY_PATH = os.path.join(_REPO, "data", "trade_quality_memory.json")

_CACHE: dict[str, Any] | None = None
_CACHE_MTIME: float = 0.0
_MIN_SAMPLES = 3
_DECAY_HALF_LIFE_DAYS = float(
    getattr(config, "TRADE_QUALITY_DECAY_HALF_LIFE_DAYS", 21) or 21
)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return d
        return v
    except (TypeError, ValueError):
        return d


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _decay_weight(age_days: float) -> float:
    hl = max(1.0, _DECAY_HALF_LIFE_DAYS)
    return math.exp(-0.693147 * max(0.0, age_days) / hl)


def _infer_setup_type(rec: dict[str, Any]) -> str:
    strat = str(rec.get("strategy") or "").upper()
    cq = _f(rec.get("continuation_quality"))
    if "BREAK" in strat:
        return "breakout"
    if "MEAN" in strat:
        return "mean_reversion"
    if cq >= 0.55:
        return "continuation"
    if cq >= 0.35:
        return "pullback"
    if _f(rec.get("vol_ratio")) >= 1.4:
        return "volatility_expansion"
    return "continuation"


def _bucket_regime(rec: dict[str, Any]) -> str:
    r = str(rec.get("regime") or "UNKNOWN").upper()
    if "VOLAT" in r:
        return "volatile"
    if "TREND" in r:
        return "trending"
    if "SIDE" in r or "CHOP" in r:
        return "chop"
    return r.lower() or "unknown"


def _btc_bucket(rec: dict[str, Any]) -> str:
    b = str(rec.get("btc_bias") or "neutral").lower()
    return b if b in ("bullish", "bearish", "neutral") else "neutral"


def _effective_pnl_quote(rec: dict[str, Any]) -> float:
    """Prefer realized quote PnL; derive from prices when legacy rows omit it."""
    for key in ("realized_pnl_quote", "pnl_quote", "pnl_idr", "pnl"):
        v = _f(rec.get(key))
        if abs(v) > 1e-9:
            return v
    ep = _f(rec.get("entry_price"))
    xp = _f(rec.get("exit_price"))
    q = _f(rec.get("qty") or rec.get("quantity"))
    if ep > 0 and xp > 0 and q > 0:
        return (xp - ep) * q
    return 0.0


def _effective_pnl_pct(rec: dict[str, Any]) -> float:
    """Return percent return; live rows use realized quote over stale profit-lock pct."""
    pnl_q = _effective_pnl_quote(rec)
    ep = _f(rec.get("entry_price"))
    q = _f(rec.get("qty") or rec.get("quantity"))
    if ep > 0 and q > 0 and abs(pnl_q) > 1e-9:
        return (pnl_q / (ep * q)) * 100.0
    return _f(rec.get("pnl_pct"))


def _effective_result(rec: dict[str, Any]) -> str:
    pnl_q = _effective_pnl_quote(rec)
    if pnl_q > 0.001:
        return "win"
    if pnl_q < -0.001:
        return "loss"
    pct = _effective_pnl_pct(rec)
    if pct > 0.01:
        return "win"
    if pct < -0.01:
        return "loss"
    return str(rec.get("result") or "flat").lower()


def _is_giveback_row(rec: dict[str, Any]) -> bool:
    sf = str(rec.get("system_failure_reason") or "")
    if sf in ("peak_giveback", "peak_giveback_unrecorded"):
        return True
    peak = _f(rec.get("max_profit_pct") or rec.get("mfe_pct") or rec.get("peak_profit_pct"))
    if peak > 1.0:
        peak = peak / 100.0
    if peak > 0.5 and _effective_result(rec) == "loss":
        return True
    er = str(rec.get("exit_reason") or "").lower()
    return "peak=" in er and ("stop" in er or "loss" in er)


def _aggregate_bucket(rows: list[dict[str, Any]]) -> dict[str, float]:
    if not rows:
        return {
            "n": 0,
            "winrate": 0.5,
            "expectancy": 0.0,
            "avg_hold_min": 0.0,
            "avg_mfe_pct": 0.0,
            "avg_mae_pct": 0.0,
            "confidence": 0.0,
        }
    w_sum = sum(r["_w"] for r in rows)
    if w_sum <= 0:
        w_sum = len(rows)
    wins = sum(r["_w"] for r in rows if r.get("result") == "win")
    pnl = sum(r["_w"] * _f(r.get("pnl_pct")) for r in rows)
    hold = sum(r["_w"] * _f(r.get("hold_minutes")) for r in rows) / w_sum
    mfe = sum(r["_w"] * _f(r.get("mfe_pct")) for r in rows) / w_sum
    mae = sum(r["_w"] * _f(r.get("mae_pct")) for r in rows) / w_sum
    wr = wins / w_sum
    exp = pnl / w_sum
    n_eff = min(len(rows), w_sum)
    conf = _clamp(n_eff / 12.0)
    return {
        "n": round(n_eff, 2),
        "winrate": round(wr, 4),
        "expectancy": round(exp, 5),
        "avg_hold_min": round(hold, 2),
        "avg_mfe_pct": round(mfe, 4),
        "avg_mae_pct": round(mae, 4),
        "confidence": round(conf, 4),
    }


def _load_trades(max_rows: int = 800) -> list[dict[str, Any]]:
    if not os.path.isfile(_TRADES_JSONL):
        return []
    rows: list[dict[str, Any]] = []
    try:
        with open(_TRADES_JSONL, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        log.warning("[TRADE_QUALITY_MEMORY] trades.jsonl read failed", exc_info=True)
        return []
    return rows[-max_rows:]


def _load_shadow_trades_for_quality() -> list[dict[str, Any]]:
    """Load shadow closed trades for quality memory integration."""
    rows: list[dict[str, Any]] = []
    try:
        from core.ml import shadow_portfolio_engine as spe
        from core.ml.shadow_policy_manager import POLICY_IDS

        store = spe.load_store()
        for pid in POLICY_IDS:
            port = spe.get_portfolio(store, pid)
            for t in spe._accountable_closed_trades(list(port.get("closed_trades") or [])):
                if not isinstance(t, dict):
                    continue
                rows.append({
                    "pair": t.get("pair"),
                    "pnl_pct": _f(t.get("pnl_pct") or _f(t.get("return_pct")) * 100),
                    "mfe_pct": _f(t.get("mfe_pct")),
                    "mae_pct": _f(t.get("mae_pct")),
                    "regime": t.get("regime"),
                    "btc_bias": t.get("btc_bias") or "neutral",
                    "strategy": t.get("entry_type") or pid,
                    "closed_at": _f(t.get("closed_at")),
                    "result": "win" if _f(t.get("pnl_quote")) > 0 else "loss",
                    "source": "shadow",
                    "policy_id": pid,
                })
    except Exception:
        log.debug("[TRADE_QUALITY_MEMORY] shadow trade load failed", exc_info=True)
    return rows


def rebuild_memory(*, force: bool = False) -> dict[str, Any]:
    """Rebuild aggregates from trades.jsonl + shadow trades and persist."""
    global _CACHE, _CACHE_MTIME
    now = time.time()
    live_trades = _load_trades()
    shadow_trades = _load_shadow_trades_for_quality()
    trades = live_trades + shadow_trades
    if shadow_trades:
        log.info(
            "[QUALITY_MEMORY_SHADOW_INGEST] live=%s shadow=%s total=%s",
            len(live_trades),
            len(shadow_trades),
            len(trades),
        )
    weighted: list[dict[str, Any]] = []
    for rec in trades:
        try:
            from core.execution.exit_failure_classifier import counts_toward_quality_memory

            if not counts_toward_quality_memory(rec):
                continue
        except Exception:
            pass
        ts = _f(rec.get("closed_at"), now)
        age_d = (now - ts) / 86400.0
        w = _decay_weight(age_d)
        row = dict(rec)
        row["pnl_pct"] = round(_effective_pnl_pct(rec), 4)
        row["result"] = _effective_result(rec)
        row["_giveback"] = _is_giveback_row(rec)
        row["_w"] = w
        row["_setup"] = _infer_setup_type(rec)
        row["_regime_bucket"] = _bucket_regime(rec)
        row["_btc_bucket"] = _btc_bucket(rec)
        weighted.append(row)

    by_pair: dict[str, list[dict]] = defaultdict(list)
    by_regime: dict[str, list[dict]] = defaultdict(list)
    by_setup: dict[str, list[dict]] = defaultdict(list)
    by_btc: dict[str, list[dict]] = defaultdict(list)

    for row in weighted:
        pair = str(row.get("pair") or "")
        if pair:
            by_pair[pair].append(row)
        by_regime[row["_regime_bucket"]].append(row)
        by_setup[row["_setup"]].append(row)
        by_btc[row["_btc_bucket"]].append(row)

    pair_stats = {p: _aggregate_bucket(rs) for p, rs in by_pair.items()}
    regime_stats = {k: _aggregate_bucket(rs) for k, rs in by_regime.items()}
    setup_stats = {k: _aggregate_bucket(rs) for k, rs in by_setup.items()}
    btc_stats = {k: _aggregate_bucket(rs) for k, rs in by_btc.items()}

    # Pair-level derived metrics
    pair_extras: dict[str, dict[str, float]] = {}
    for pair, rs in by_pair.items():
        trap_like = sum(
            1 for r in rs if _f(r.get("mae_pct")) > _f(r.get("mfe_pct")) * 1.2
        ) / max(len(rs), 1)
        stop_cluster = sum(
            1 for r in rs if str(r.get("exit_reason") or "").lower() in ("stop_loss", "sl")
        ) / max(len(rs), 1)
        cont_wins = sum(
            1
            for r in rs
            if r.get("_setup") == "continuation" and r.get("result") == "win"
        )
        cont_n = sum(1 for r in rs if r.get("_setup") == "continuation")
        overext_fail = sum(
            1
            for r in rs
            if _f(r.get("continuation_quality")) > 0.72 and r.get("result") == "loss"
        ) / max(len(rs), 1)
        giveback_n = sum(1 for r in rs if r.get("_giveback"))
        pair_extras[pair] = {
            "trap_frequency": round(trap_like, 4),
            "stopout_cluster_rate": round(stop_cluster, 4),
            "continuation_success": round(
                (cont_wins / cont_n) if cont_n >= 2 else 0.5, 4
            ),
            "overextension_failure_rate": round(overext_fail, 4),
            "giveback_rate": round(giveback_n / max(len(rs), 1), 4),
            "giveback_count": giveback_n,
        }

    mem = {
        "version": 1,
        "updated_at": now,
        "trade_count": len(weighted),
        "pairs": pair_stats,
        "pair_extras": pair_extras,
        "regimes": regime_stats,
        "setups": setup_stats,
        "btc_environments": btc_stats,
    }
    _persist_memory(mem)
    _CACHE = mem
    _CACHE_MTIME = now
    return mem


def _persist_memory(mem: dict[str, Any]) -> None:
    d = os.path.dirname(_MEMORY_PATH) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tqm_", suffix=".json", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1  # ownership transferred to file object
            json.dump(mem, f, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, _MEMORY_PATH)
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        log.exception("[TRADE_QUALITY_MEMORY] persist failed")
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


def load_memory(*, max_age_s: float = 300.0) -> dict[str, Any]:
    global _CACHE, _CACHE_MTIME
    now = time.time()
    if _CACHE is not None and (now - _CACHE_MTIME) < max_age_s:
        return _CACHE
    if os.path.isfile(_MEMORY_PATH):
        try:
            with open(_MEMORY_PATH, encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict) and raw.get("pairs"):
                _CACHE = raw
                _CACHE_MTIME = now
                return raw
        except (json.JSONDecodeError, OSError):
            log.warning("[TRADE_QUALITY_MEMORY] disk file corrupted, rebuilding", exc_info=True)
    return rebuild_memory()


def ingest_closed_trade(rec: dict[str, Any]) -> None:
    """Hook after ``record_trade`` — schedule lightweight rebuild."""
    if not bool(getattr(config, "TRADE_QUALITY_MEMORY_ENABLED", True)):
        return
    try:
        rebuild_memory(force=True)
    except Exception:
        log.exception("[TRADE_QUALITY_MEMORY] ingest rebuild failed")


def evaluate_pair_memory(
    pair: str,
    *,
    regime: str = "",
    setup_type: str = "continuation",
    btc_bias: str = "neutral",
) -> dict[str, Any]:
    """
    Memory snapshot + score adjustment for current evaluation context.

    Returns adjustment in [-0.15, +0.08] applied to composite score.
    """
    mem = load_memory()
    ps = (mem.get("pairs") or {}).get(pair) or {}
    extras = (mem.get("pair_extras") or {}).get(pair) or {}
    reg_b = _bucket_regime({"regime": regime})
    rs = (mem.get("regimes") or {}).get(reg_b) or {}
    ss = (mem.get("setups") or {}).get(setup_type) or {}
    bs = (mem.get("btc_environments") or {}).get(str(btc_bias).lower()) or {}

    n = _f(ps.get("n"))
    pair_exp = _f(ps.get("expectancy"))
    wr = _f(ps.get("winrate"), 0.5)
    cold_start = n < _MIN_SAMPLES

    if cold_start:
        reg_exp = _f(rs.get("expectancy"))
        setup_exp = _f(ss.get("expectancy"))
        btc_exp = _f(bs.get("expectancy"))
        pair_exp = (reg_exp + setup_exp) / 2.0 if (_f(rs.get("n")) + _f(ss.get("n"))) >= 2 else reg_exp
        wr = _f(rs.get("winrate"), 0.5) if _f(rs.get("n")) >= 2 else 0.5
        mem_conf = _clamp(
            0.42
            + 0.22 * min(1.0, _f(rs.get("n")) / 5.0)
            + 0.18 * min(1.0, _f(ss.get("n")) / 5.0)
            + 0.08 * min(1.0, _f(bs.get("n")) / 5.0)
        )
    else:
        mem_conf = _clamp(
            _f(ps.get("confidence")) * 0.6 + _f(rs.get("confidence")) * 0.2 + _f(ss.get("confidence")) * 0.2
        )

    recent_quality = _clamp(0.5 + pair_exp * 8.0 + (wr - 0.5) * 0.4)
    regime_alignment = _clamp(0.5 + _f(rs.get("expectancy")) * 6.0)

    adj = 0.0
    if cold_start:
        if reg_exp > 0.1:
            adj += 0.01
        elif reg_exp < -0.08:
            adj -= 0.01
        if str(btc_bias).lower() == "bearish" and _f(bs.get("expectancy")) < -0.05:
            adj -= 0.015
    elif n >= _MIN_SAMPLES:
        # P-1 PATCH: expectancy thresholds kept the same; increments unchanged.
        # Raw cap raised from -0.15 → -0.20 so deep-negative pairs accumulate
        # a larger raw penalty before the fusion cap clips them.
        if pair_exp > 0.15:
            adj += 0.04
        elif pair_exp < -0.12:
            adj -= 0.06
            # Extra step for severely negative expectancy (< -0.25)
            if pair_exp < -0.25:
                adj -= 0.05
        if wr < 0.38:
            adj -= 0.05
        elif wr > 0.58:
            adj += 0.03
        if _f(extras.get("trap_frequency")) > 0.55:
            adj -= 0.04
        if _f(extras.get("continuation_success")) > 0.62 and setup_type == "continuation":
            adj += 0.03
        if _f(extras.get("overextension_failure_rate")) > 0.45:
            adj -= 0.03
        gb_rate = _f(extras.get("giveback_rate"))
        if gb_rate >= 0.35:
            adj -= 0.08
        elif gb_rate >= 0.20:
            adj -= 0.05
        elif gb_rate >= 0.10:
            adj -= 0.03
    if _f(bs.get("n")) >= _MIN_SAMPLES and str(btc_bias).lower() == "bearish":
        if _f(bs.get("expectancy")) < -0.08:
            adj -= 0.02

    # P-1 PATCH: raw cap raised from max(-0.15, min(0.08, adj))
    #            to    max(-0.20, min(0.10, adj))
    # Combined with FUSION_MEMORY_ADJ_CAP 0.06→0.12, the severity gradient
    # is now preserved end-to-end for pairs in the [-0.20, +0.10] raw range.
    adj = max(-0.20, min(0.10, adj))

    out = {
        "pair": pair,
        "pair_expectancy": round(pair_exp, 4),
        "recent_quality": round(recent_quality, 4),
        "trap_frequency": round(_f(extras.get("trap_frequency"), 0.35), 4),
        "continuation_success": round(_f(extras.get("continuation_success"), 0.5), 4),
        "regime_alignment": round(regime_alignment, 4),
        "memory_confidence": round(mem_conf, 4),
        "final_memory_adjustment": round(adj, 4),
        "sample_n": int(n),
        "setup_type": setup_type,
        "regime_bucket": reg_b,
        "cold_start": bool(cold_start),
    }

    log.info(
        "[TRADE_MEMORY] pair=%s pair_expectancy=%.3f recent_quality=%.2f "
        "trap_frequency=%.2f continuation_success=%.2f regime_alignment=%.2f "
        "memory_confidence=%.2f final_memory_adjustment=%+.3f n=%s",
        pair,
        pair_exp,
        recent_quality,
        out["trap_frequency"],
        out["continuation_success"],
        regime_alignment,
        mem_conf,
        adj,
        int(n),
    )
    return out


def dashboard_snapshot(top_n: int = 12) -> dict[str, Any]:
    mem = load_memory()
    pairs = mem.get("pairs") if isinstance(mem.get("pairs"), dict) else {}
    ranked = sorted(
        pairs.items(),
        key=lambda kv: _f(kv[1].get("expectancy")),
        reverse=True,
    )[:top_n]
    toxic = sorted(
        pairs.items(),
        key=lambda kv: _f(kv[1].get("expectancy")),
    )[:5]
    return {
        "updated_at": mem.get("updated_at"),
        "trade_count": mem.get("trade_count"),
        "top_pairs": [
            {"pair": p, **{k: v for k, v in s.items() if k != "n"}}
            for p, s in ranked
        ],
        "toxic_pairs": [
            {"pair": p, **s} for p, s in toxic if _f(s.get("n")) >= _MIN_SAMPLES
        ],
        "regimes": mem.get("regimes"),
        "setups": mem.get("setups"),
        "btc_environments": mem.get("btc_environments"),
    }
