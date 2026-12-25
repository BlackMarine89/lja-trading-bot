"""
Authoritative runtime snapshot for live positions (``data/position_runtime_state.json``).

Mirrors the same canonical rows as ``live_positions.json`` (from ``position_to_snapshot_record``)
so TP/SL/trailing/strategy survive restarts even if an older thin row was written first.

All public writers are best-effort (log on failure, never raise) except where noted.
"""

from __future__ import annotations

import json
import logging
import math
import os
import tempfile
import time
from typing import Any, Optional

log = logging.getLogger(__name__)

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
POSITION_RUNTIME_STATE_FILE = os.path.join(_ROOT, "data", "position_runtime_state.json")

SCHEMA_VERSION = 1


def _ensure_dir(path: str) -> None:
    d = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(d, exist_ok=True)


def _atomic_write_json(path: str, payload: dict[str, Any]) -> bool:
    _ensure_dir(path)
    fd, tmp = tempfile.mkstemp(prefix=".position_runtime_", suffix=".tmp", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1  # ownership transferred to file object
            json.dump(payload, f, indent=2, allow_nan=False, default=str)
            f.flush()
            os.fsync(f.fileno())
        with open(tmp, encoding="utf-8") as rf:
            replay = json.load(rf)
        if not isinstance(replay, dict):
            raise ValueError("not a dict")
        os.replace(tmp, path)
        return True
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        log.exception("[POSITION_STATE_STORE] atomic write failed path=%s", path)
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False


def load_snapshot(path: Optional[str] = None) -> dict[str, dict[str, Any]]:
    """Load persisted rows keyed by ``id`` (empty if missing/corrupt)."""
    p = os.path.abspath(path or POSITION_RUNTIME_STATE_FILE)
    if not os.path.isfile(p):
        return {}
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        rows = data.get("positions") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            if not isinstance(r, dict):
                continue
            pid = str(r.get("id") or "").strip()
            if pid:
                out[pid] = dict(r)
        return out
    except Exception:
        log.exception("[POSITION_STATE_STORE] load failed path=%s", p)
        return {}


def write_snapshot_from_rows(rows: list[dict[str, Any]], *, path: Optional[str] = None) -> bool:
    """
    Write full snapshot (same schema as ``live_positions.json`` rows + optional flags).

    Called after a successful live snapshot commit — failures are non-fatal.
    """
    p = os.path.abspath(path or POSITION_RUNTIME_STATE_FILE)
    try:
        clean: list[dict[str, Any]] = []
        for r in rows or []:
            if not isinstance(r, dict):
                continue
            if str(r.get("mode", "live")).lower() == "paper":
                continue
            clean.append(dict(r))
        payload = {
            "schema_version": SCHEMA_VERSION,
            "updated_at": time.time(),
            "positions": clean,
        }
        return _atomic_write_json(p, payload)
    except Exception:
        log.exception("[POSITION_STATE_STORE] write_snapshot_from_rows failed")
        return False


def merge_store_into_record(
    rec: dict[str, Any],
    store_by_id: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """
    Overlay richer runtime fields from the last committed snapshot onto ``rec``.

    Prefer store values for trailing / snapshot_version when ``rec`` is thin.
    """
    if not isinstance(rec, dict):
        return {}
    pid = str(rec.get("id") or "").strip()
    if not pid or pid not in store_by_id:
        return dict(rec)
    base = dict(rec)
    snap = dict(store_by_id[pid])
    merge_keys = (
        "snapshot_version",
        "strategy_version",
        "stop_loss",
        "take_profit",
        "initial_take_profit",
        "trailing_active",
        "trailing_stop",
        "trailing_anchor",
        "peak_profit_pct",
        "partial_tp_done",
        "highest_price_seen",
        "lowest_price_seen",
        "risk_reward",
        "timeframe",
        "safe_mode",
        "metadata_reconstructed",
        "last_pqs_score",
        "last_pqs_state",
        "last_rebound_check",
        "rebound_score",
        "strategy_name",
        "regime",
        "signal_score",
        "final_score",
        "btc_bias",
        "recovery_confidence",
    )
    for k in merge_keys:
        if k not in base or base.get(k) in (None, "", 0, 0.0, False):
            if k in snap and snap[k] not in (None, ""):
                base[k] = snap[k]
    for oa_src in (base.get("opened_at"), snap.get("opened_at")):
        try:
            oa_f = float(oa_src or 0)
        except (TypeError, ValueError):
            continue
        if oa_f <= 0:
            continue
        cur = float(base.get("opened_at") or 0)
        if cur <= 0 or oa_f < cur:
            base["opened_at"] = oa_f
    return base


def _f(x: Any) -> float:
    try:
        v = float(x or 0)
        if math.isnan(v) or math.isinf(v):
            return 0.0
        return v
    except Exception:
        return 0.0


def risk_reward_ratio(entry: float, sl: float, tp: float) -> float:
    """Planned R:R from entry / stop / take (long)."""
    e = max(_f(entry), 1e-12)
    risk = max(e - _f(sl), 1e-9)
    reward = max(_f(tp) - e, 0.0)
    return round(reward / risk, 4) if risk > 0 else 0.0


def enrich_row_for_extended_store(rec: dict[str, Any]) -> dict[str, Any]:
    """Add dashboard / ops fields derived from a canonical snapshot row."""
    out = dict(rec)
    entry = _f(out.get("entry_price") or out.get("avg_entry"))
    sl = _f(out.get("stop_loss"))
    tp = _f(out.get("take_profit"))
    out.setdefault("risk_reward", risk_reward_ratio(entry, sl, tp))
    try:
        import config as _cfg

        out.setdefault(
            "timeframe",
            f"{getattr(_cfg, 'TIMEFRAME_PRIMARY', '?')}_{getattr(_cfg, 'TIMEFRAME_TREND', '?')}",
        )
    except Exception:
        out.setdefault("timeframe", "")
    out.setdefault("position_id", str(out.get("id", "")))
    out.setdefault("symbol", str(out.get("pair", "")))
    side = str(out.get("direction", "long") or "long").upper()
    out.setdefault("side", "SHORT" if side == "SHORT" else "LONG")
    out.setdefault("status", "OPEN")
    for k in ("partial_tp_done", "metadata_reconstructed", "safe_mode"):
        out.setdefault(k, False)
    for k in ("highest_price_seen", "lowest_price_seen"):
        if k not in out or out[k] is None:
            out[k] = None
    return out


def assess_post_merge_metadata(rec: dict[str, Any]) -> tuple[bool, str]:
    """
    Return (needs_safe_mode, reason).

    ``needs_safe_mode`` is True when TP/SL are missing or degenerate after merge.
    """
    entry = _f(rec.get("entry_price") or rec.get("avg_entry"))
    sl = _f(rec.get("stop_loss"))
    tp = _f(rec.get("take_profit"))
    if entry <= 0:
        return True, "missing_entry"
    if sl <= 0 or tp <= 0:
        return True, "missing_tp_sl"
    # Degenerate: SL above entry for long or TP below entry
    direction = str(rec.get("direction", "long") or "long").lower()
    if direction != "short":
        if tp <= entry:
            return True, "invalid_tp_sl_geometry"
        # Profit-watch / trail lock may place SL above entry (breakeven+ protection).
        if sl >= entry and not (
            rec.get("profit_watch_active") or rec.get("trailing_active")
        ):
            return True, "invalid_tp_sl_geometry"
    else:
        if sl <= entry or tp >= entry:
            return True, "invalid_tp_sl_geometry_short"
    return False, ""


def attempt_metadata_reconstruction(rec: dict[str, Any]) -> dict[str, Any]:
    """
    Optional hook: estimate missing fields from history (non-invasive).

    Currently returns ``rec`` unchanged — extend with trade-history heuristics later.
    """
    return dict(rec)


def remove_position_from_store(
    *,
    position_id: str = "",
    pair: str = "",
    path: Optional[str] = None,
) -> None:
    """Drop one position from the runtime snapshot (best-effort)."""
    p = os.path.abspath(path or POSITION_RUNTIME_STATE_FILE)
    try:
        data = load_snapshot(p)
        if not data:
            return
        rows = list(data.values())
        if position_id:
            rows = [r for r in rows if str(r.get("id", "")) != position_id]
        elif pair:
            rows = [r for r in rows if str(r.get("pair", "")) != pair]
        else:
            return
        write_snapshot_from_rows(rows, path=p)
    except Exception:
        log.warning(
            "[POSITION_STATE_STORE] remove failed id=%s pair=%s",
            position_id,
            pair,
            exc_info=True,
        )
