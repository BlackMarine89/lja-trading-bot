"""
Confidence Calibrator — map raw scores to historically grounded win probability.

SPLIT CALIBRATION ARCHITECTURE (2026-06-01)
────────────────────────────────────────────
Live and shadow calibrations are now built from completely separate trade sets:

  data/live_confidence_calibration.json
    ← built ONLY from data/trades.jsonl (real live/paper closed trades)

  data/shadow_confidence_calibration.json
    ← built ONLY from shadow portfolio closed trades

Live decision engine  → uses ONLY live_confidence_calibration.json
Shadow confidence     → uses ONLY shadow_confidence_calibration.json

Backward safety:
  If live file missing:   fallback = raw * 0.85 + 0.08  (conservative slope)
  If shadow file missing: use existing cold-start blend
"""

from __future__ import annotations

import json
import logging
import math
import os
import tempfile
import time
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_DATA_DIR = os.path.join(_REPO, "data")

# ── File paths ────────────────────────────────────────────────────────────────
_TRADES_JSONL        = os.path.join(_DATA_DIR, "trades.jsonl")
_LIVE_CALIB_PATH     = os.path.join(_DATA_DIR, "live_confidence_calibration.json")
_SHADOW_CALIB_PATH   = os.path.join(_DATA_DIR, "shadow_confidence_calibration.json")
# Legacy path kept for read-only backward compat (never written by new code)
_LEGACY_CALIB_PATH   = os.path.join(_DATA_DIR, "confidence_calibration.json")

_BINS = 10

# ── Per-store caches ─────────────────────────────────────────────────────────
_LIVE_CACHE: dict[str, Any] | None = None
_LIVE_CACHE_TS: float = 0.0
_SHADOW_CACHE: dict[str, Any] | None = None
_SHADOW_CACHE_TS: float = 0.0
_CACHE_TTL_S: float = 600.0


# ════════════════════════════════════════════════════════════════════════════
# Helpers
# ════════════════════════════════════════════════════════════════════════════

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


def _atomic_write(path: str, data: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd = -1
    tmp = ""
    try:
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1
            json.dump(data, f, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            if tmp and os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        log.warning("[CALIBRATION] atomic write failed path=%s", path, exc_info=True)


def _build_bins_from_records(
    records: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, list[dict]]]:
    """Build global bins + regime_bins from a list of trade records."""
    bins: list[dict[str, Any]] = [
        {"lo": i / _BINS, "hi": (i + 1) / _BINS, "wins": 0, "n": 0}
        for i in range(_BINS)
    ]
    regime_bins: dict[str, list[dict]] = {}

    for rec in records:
        raw = _clamp(_f(rec.get("final_score") or rec.get("ml_confidence"), 0.5))
        idx = min(_BINS - 1, int(raw * _BINS))
        bins[idx]["n"] += 1
        if rec.get("result") == "win":
            bins[idx]["wins"] += 1
        reg = str(rec.get("regime") or "UNKNOWN").upper()
        if reg not in regime_bins:
            regime_bins[reg] = [{"wins": 0, "n": 0} for _ in range(_BINS)]
        regime_bins[reg][idx]["n"] += 1
        if rec.get("result") == "win":
            regime_bins[reg][idx]["wins"] += 1

    for b in bins:
        b["precision"] = round(b["wins"] / b["n"], 4) if b["n"] > 0 else None

    regime_out = {
        k: [
            {"precision": round(r["wins"] / r["n"], 4) if r["n"] > 0 else None, "n": r["n"]}
            for r in v
        ]
        for k, v in regime_bins.items()
    }
    return bins, regime_out


# ════════════════════════════════════════════════════════════════════════════
# Trade loaders
# ════════════════════════════════════════════════════════════════════════════

def _load_live_trades(max_rows: int = 600) -> list[dict[str, Any]]:
    """Load live/paper trades from trades.jsonl — zero shadow trades."""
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
        return []
    return rows[-max_rows:]


def _load_shadow_trades() -> list[dict[str, Any]]:
    """Load closed shadow trades — zero live trades."""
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
                    "final_score": t.get("edge") or t.get("confidence") or 0.5,
                    "result": "win" if _f(t.get("pnl_quote")) > 0 else "loss",
                    "regime": t.get("regime") or "UNKNOWN",
                    "source": "shadow",
                    "policy_id": pid,
                })
    except Exception:
        log.debug("[CALIBRATION] shadow trade load failed", exc_info=True)
    return rows


# ════════════════════════════════════════════════════════════════════════════
# Split rebuild functions
# ════════════════════════════════════════════════════════════════════════════

def rebuild_live_calibration() -> dict[str, Any]:
    """
    Rebuild calibration from LIVE trades only.
    Writes → data/live_confidence_calibration.json
    Shadow trades are explicitly excluded.
    """
    global _LIVE_CACHE, _LIVE_CACHE_TS

    trades = _load_live_trades()
    bins, regime_bins = _build_bins_from_records(trades)

    cal = {
        "version": 3,
        "source": "live_only",
        "updated_at": time.time(),
        "bins": bins,
        "regime_bins": regime_bins,
        "total_trades": len(trades),
        "live_trade_count": len(trades),
        "shadow_trade_count": 0,
    }
    _atomic_write(_LIVE_CALIB_PATH, cal)

    log.info(
        "[CONFIDENCE_CALIBRATION_LIVE] live_trades=%s bins=%s path=%s",
        len(trades), _BINS, _LIVE_CALIB_PATH,
    )

    _LIVE_CACHE = cal
    _LIVE_CACHE_TS = time.time()
    return cal


def rebuild_shadow_calibration() -> dict[str, Any]:
    """
    Rebuild calibration from SHADOW trades only.
    Writes → data/shadow_confidence_calibration.json
    Live trades are explicitly excluded.
    """
    global _SHADOW_CACHE, _SHADOW_CACHE_TS

    trades = _load_shadow_trades()
    bins, regime_bins = _build_bins_from_records(trades)

    cal = {
        "version": 3,
        "source": "shadow_only",
        "updated_at": time.time(),
        "bins": bins,
        "regime_bins": regime_bins,
        "total_trades": len(trades),
        "live_trade_count": 0,
        "shadow_trade_count": len(trades),
    }
    _atomic_write(_SHADOW_CALIB_PATH, cal)

    log.info(
        "[CONFIDENCE_CALIBRATION_SHADOW] shadow_trades=%s bins=%s path=%s",
        len(trades), _BINS, _SHADOW_CALIB_PATH,
    )

    _SHADOW_CACHE = cal
    _SHADOW_CACHE_TS = time.time()
    return cal


def rebuild_calibration() -> dict[str, Any]:
    """
    Rebuild both calibration stores independently and return the live store.
    Called from main.py every 10 cycles — maintains backward compatibility.
    """
    live_cal = rebuild_live_calibration()
    try:
        rebuild_shadow_calibration()
    except Exception:
        log.warning("[CALIBRATION] shadow rebuild failed (non-fatal)", exc_info=True)
    return live_cal


# ════════════════════════════════════════════════════════════════════════════
# Loaders
# ════════════════════════════════════════════════════════════════════════════

def _live_fallback_cal() -> dict[str, Any]:
    """
    Phase 5 backward safety: live file missing → pure-analytic fallback.
    Formula: calibrated ≈ raw * 0.85 + 0.08  (conservative slope, no data).
    """
    return {
        "version": 3,
        "source": "live_fallback_no_data",
        "bins": [
            {
                "lo": i / _BINS,
                "hi": (i + 1) / _BINS,
                "n": 0,
                "wins": 0,
                "precision": None,
            }
            for i in range(_BINS)
        ],
        "regime_bins": {},
        "total_trades": 0,
        "live_trade_count": 0,
        "shadow_trade_count": 0,
    }


def _get_live_calibration() -> dict[str, Any]:
    """Load live calibration store (with 10-min cache)."""
    global _LIVE_CACHE, _LIVE_CACHE_TS
    now = time.time()
    if _LIVE_CACHE is not None and (now - _LIVE_CACHE_TS) < _CACHE_TTL_S:
        return _LIVE_CACHE
    # 1. Primary: live-only file
    if os.path.isfile(_LIVE_CALIB_PATH):
        try:
            with open(_LIVE_CALIB_PATH, encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict) and raw.get("source") == "live_only":
                _LIVE_CACHE = raw
                _LIVE_CACHE_TS = now
                return raw
        except Exception:
            pass
    # 2. Rebuild from live trades
    log.info("[CALIBRATION] live store missing — rebuilding from live trades")
    return rebuild_live_calibration()


def _get_shadow_calibration() -> dict[str, Any]:
    """Load shadow calibration store (with 10-min cache)."""
    global _SHADOW_CACHE, _SHADOW_CACHE_TS
    now = time.time()
    if _SHADOW_CACHE is not None and (now - _SHADOW_CACHE_TS) < _CACHE_TTL_S:
        return _SHADOW_CACHE
    # 1. Primary: shadow-only file
    if os.path.isfile(_SHADOW_CALIB_PATH):
        try:
            with open(_SHADOW_CALIB_PATH, encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict) and raw.get("source") == "shadow_only":
                _SHADOW_CACHE = raw
                _SHADOW_CACHE_TS = now
                return raw
        except Exception:
            pass
    # 2. Rebuild from shadow trades
    log.info("[CALIBRATION] shadow store missing — rebuilding from shadow trades")
    return rebuild_shadow_calibration()


# ════════════════════════════════════════════════════════════════════════════
# Core calibration function — LIVE path
# ════════════════════════════════════════════════════════════════════════════

def calibrate_confidence(
    raw_score: float,
    *,
    pair: str = "",
    regime: str = "UNKNOWN",
    market_uncertainty: float = 0.0,
) -> dict[str, Any]:
    """
    Map raw_score → calibrated_confidence using LIVE-ONLY historical precision.

    This function is the live decision engine consumer.
    It reads exclusively from live_confidence_calibration.json.
    Shadow trade precision does not influence this path.

    Backward safety: if the live file has no data (n=0 in all bins),
    the analytic fallback  calibrated ≈ raw * 0.85 + 0.08  is used.
    """
    if not bool(getattr(config, "CONFIDENCE_CALIBRATION_ENABLED", True)):
        return {
            "raw_score": round(_f(raw_score), 4),
            "calibrated_confidence": round(_clamp(raw_score), 4),
            "historical_precision": None,
            "market_uncertainty": round(_f(market_uncertainty), 4),
            "enabled": False,
            "source": "disabled",
        }

    cal = _get_live_calibration()
    raw = _clamp(_f(raw_score))
    idx = min(_BINS - 1, int(raw * _BINS))
    bins = cal.get("bins") or []
    prec = None
    n = 0
    if idx < len(bins) and isinstance(bins[idx], dict):
        prec = bins[idx].get("precision")
        n = int(bins[idx].get("n") or 0)

    reg_bins = (cal.get("regime_bins") or {}).get(str(regime).upper())
    if isinstance(reg_bins, list) and idx < len(reg_bins):
        rb = reg_bins[idx]
        if isinstance(rb, dict) and rb.get("n", 0) >= 5 and rb.get("precision") is not None:
            prec = rb.get("precision")

    # ── No live data → analytic fallback (Phase 5 safety) ────────────────
    total_live = int(cal.get("live_trade_count") or 0)
    if total_live == 0 or prec is None:
        # Conservative analytic slope: calibrated ≈ raw * 0.85 + 0.08
        calibrated = _clamp(raw * 0.85 + 0.08)
        out = {
            "enabled": True,
            "source": "live_fallback_analytic",
            "pair": pair,
            "raw_score": round(raw, 4),
            "historical_precision": None,
            "market_uncertainty": round(_f(market_uncertainty), 4),
            "calibrated_confidence": round(calibrated, 4),
            "bin_n": 0,
            "reliability": 0.2,
            "live_trade_count": total_live,
        }
        log.info(
            "[CALIBRATION_LIVE] raw=%.2f calibrated=%.2f source=analytic_fallback n=0",
            raw, calibrated,
        )
        return out

    hist_prec = _f(prec)
    uncertainty = _clamp(_f(market_uncertainty))
    min_n = int(getattr(config, "CALIBRATION_MIN_BIN_SAMPLES", 8) or 8)
    reliability = _clamp(n / 15.0) if n > 0 else 0.2

    if n < min_n:
        blend_raw = float(getattr(config, "CALIBRATION_COLD_START_RAW_BLEND", 0.72) or 0.72)
        calibrated = _clamp(raw * blend_raw + hist_prec * (1.0 - blend_raw))
        reliability = max(0.2, reliability * 0.5)
    else:
        decay_cap = float(getattr(config, "CALIBRATION_MAX_UNCERTAINTY_DECAY", 0.22) or 0.22)
        u_eff = min(decay_cap, uncertainty * 0.35)
        calibrated = _clamp(hist_prec * (1.0 - u_eff) + raw * u_eff)
        if reliability < 0.4:
            calibrated = calibrated * 0.72 + raw * 0.28

    floor_mult = float(getattr(config, "CALIBRATION_CONFIDENCE_FLOOR_MULT", 0.62) or 0.62)
    calibrated = max(calibrated, raw * floor_mult)
    calibrated = _clamp(calibrated)

    out = {
        "enabled": True,
        "source": "live_only",
        "pair": pair,
        "raw_score": round(raw, 4),
        "historical_precision": round(hist_prec, 4),
        "market_uncertainty": round(uncertainty, 4),
        "calibrated_confidence": round(calibrated, 4),
        "bin_n": n,
        "reliability": round(reliability, 4),
        "live_trade_count": total_live,
    }

    log.info(
        "[CALIBRATION_LIVE] raw=%.2f hist_prec=%.2f uncertainty=%.2f "
        "calibrated=%.2f n=%s source=live_only",
        raw, hist_prec, uncertainty, calibrated, n,
    )
    return out


# ════════════════════════════════════════════════════════════════════════════
# Shadow calibration function — SHADOW path
# ════════════════════════════════════════════════════════════════════════════

def calibrate_confidence_shadow(
    raw_score: float,
    *,
    pair: str = "",
    regime: str = "UNKNOWN",
    market_uncertainty: float = 0.0,
) -> dict[str, Any]:
    """
    Map raw_score → calibrated_confidence using SHADOW-ONLY historical precision.

    Used exclusively by the shadow execution confidence path.
    Live trade precision does not influence this path.
    """
    if not bool(getattr(config, "CONFIDENCE_CALIBRATION_ENABLED", True)):
        return {
            "raw_score": round(_f(raw_score), 4),
            "calibrated_confidence": round(_clamp(raw_score), 4),
            "historical_precision": None,
            "market_uncertainty": round(_f(market_uncertainty), 4),
            "enabled": False,
            "source": "disabled",
        }

    cal = _get_shadow_calibration()
    raw = _clamp(_f(raw_score))
    idx = min(_BINS - 1, int(raw * _BINS))
    bins = cal.get("bins") or []
    prec = None
    n = 0
    if idx < len(bins) and isinstance(bins[idx], dict):
        prec = bins[idx].get("precision")
        n = int(bins[idx].get("n") or 0)

    reg_bins = (cal.get("regime_bins") or {}).get(str(regime).upper())
    if isinstance(reg_bins, list) and idx < len(reg_bins):
        rb = reg_bins[idx]
        if isinstance(rb, dict) and rb.get("n", 0) >= 5 and rb.get("precision") is not None:
            prec = rb.get("precision")

    if prec is None:
        hist_prec = raw * 0.85 + 0.08
    else:
        hist_prec = _f(prec)

    uncertainty = _clamp(_f(market_uncertainty))
    min_n = int(getattr(config, "CALIBRATION_MIN_BIN_SAMPLES", 8) or 8)
    reliability = _clamp(n / 15.0) if n > 0 else 0.2

    if n < min_n:
        blend_raw = float(getattr(config, "CALIBRATION_COLD_START_RAW_BLEND", 0.72) or 0.72)
        calibrated = _clamp(raw * blend_raw + hist_prec * (1.0 - blend_raw))
        reliability = max(0.2, reliability * 0.5)
    else:
        decay_cap = float(getattr(config, "CALIBRATION_MAX_UNCERTAINTY_DECAY", 0.22) or 0.22)
        u_eff = min(decay_cap, uncertainty * 0.35)
        calibrated = _clamp(hist_prec * (1.0 - u_eff) + raw * u_eff)
        if reliability < 0.4:
            calibrated = calibrated * 0.72 + raw * 0.28

    floor_mult = float(getattr(config, "CALIBRATION_CONFIDENCE_FLOOR_MULT", 0.62) or 0.62)
    calibrated = max(calibrated, raw * floor_mult)
    calibrated = _clamp(calibrated)

    return {
        "enabled": True,
        "source": "shadow_only",
        "pair": pair,
        "raw_score": round(raw, 4),
        "historical_precision": round(hist_prec, 4) if prec is not None else None,
        "market_uncertainty": round(uncertainty, 4),
        "calibrated_confidence": round(calibrated, 4),
        "bin_n": n,
        "reliability": round(reliability, 4),
        "shadow_trade_count": int(cal.get("shadow_trade_count") or 0),
    }


# ════════════════════════════════════════════════════════════════════════════
# Phase 6 — Calibration health telemetry
# ════════════════════════════════════════════════════════════════════════════

def emit_calibration_health(cycle: int = 0) -> None:
    """
    Emit [CALIBRATION_HEALTH] log every 500 cycles.
    Shows live vs shadow trade counts and bin fill status.
    """
    try:
        live_cal   = _get_live_calibration()
        shadow_cal = _get_shadow_calibration()

        live_n    = int(live_cal.get("live_trade_count") or 0)
        shadow_n  = int(shadow_cal.get("shadow_trade_count") or 0)
        live_src  = str(live_cal.get("source") or "unknown")
        shadow_src = str(shadow_cal.get("source") or "unknown")

        live_bins_filled = sum(
            1 for b in (live_cal.get("bins") or []) if (b.get("n") or 0) > 0
        )
        shadow_bins_filled = sum(
            1 for b in (shadow_cal.get("bins") or []) if (b.get("n") or 0) > 0
        )

        log.info(
            "[CALIBRATION_HEALTH] cycle=%s "
            "live_trades=%s live_bins=%s live_source=%s "
            "shadow_trades=%s shadow_bins=%s shadow_source=%s",
            cycle,
            live_n, live_bins_filled, live_src,
            shadow_n, shadow_bins_filled, shadow_src,
        )
    except Exception:
        log.debug("[CALIBRATION_HEALTH] telemetry failed", exc_info=True)
