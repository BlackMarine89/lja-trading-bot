"""
Append-only live trade timeline ledger (brokerage-style audit trail).
"""

from __future__ import annotations

import csv
import json
import logging
import os
import tempfile
import time
from typing import Any

import config
from core.ops.paths_layout import DIR_DATA_LIVE

log = logging.getLogger(__name__)

_LEDGER_DIR = str(DIR_DATA_LIVE)
LEDGER_PATH = os.path.join(_LEDGER_DIR, "trade_ledger.jsonl")
INDEX_PATH = os.path.join(_LEDGER_DIR, "live_history_index.json")
CLOSED_POSITIONS_PATH = os.path.join(_LEDGER_DIR, "closed_positions.json")
REQUIRED_FIELDS = {
    "timestamp",
    "cycle",
    "trade_uuid",
    "position_uuid",
    "pair",
    "side",
    "strategy",
    "policy",
    "entry_price",
    "exit_price",
    "size",
    "notional",
    "pnl",
    "pnl_pct",
    "hold_seconds",
    "exit_reason",
    "market_regime",
    "expectancy",
    "confidence",
    "live_or_shadow",
    "status",
}


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _safe_line_to_obj(line: str) -> dict[str, Any] | None:
    try:
        obj = json.loads(line)
    except Exception:
        return None
    return obj if isinstance(obj, dict) else None




def _infer_currency(pair: str) -> str:
    """Infer quote currency from pair string. e.g. BTC/USDT → USDT, BTC/IDR → IDR."""
    if "/" in pair:
        return pair.split("/", 1)[1].upper()
    return "UNKNOWN"


def _infer_exchange(pair: str) -> str:
    """Active exchange from config (not inferred from pair)."""
    import config as _cfg

    return str(getattr(_cfg, "EXCHANGE", "binance") or "binance").strip().lower()


ALPHA_FORENSIC_FIELDS = (
    "sector",
    "relative_strength_rank",
    "relative_strength_percentile",
    "sector_breadth",
    "sector_state",
    "sector_leader",
    "leader_distance",
    "leader_follower_bonus",
    "alpha_score",
    "alpha_class",
    "mfe",
    "mae",
)


# G3 (21 Sep 2026): field audit yang selama ini DIBUANG oleh _default_event.
# Akibatnya field itu kosong di closed_positions.json -> label exit tak bisa
# diverifikasi (mis. asym_be_armed tidak tersimpan, sehingga INITIAL_STOP profit
# tidak bisa dibedakan dari stop murni).
# PENTING: salin apa adanya (termasuk None) supaya "tidak direkam" bisa
# dibedakan dari "bernilai 0".
AUDIT_FIELDS = (
    "asym_be_armed",
    "asym_trail_armed",
    "peak_profit_pct",
    "stop_loss",
    "hard_stop_loss",
    # H12 (22 Sep 2026): stop AWAL. `hard_stop_loss` sudah dimutasi
    # ratchet/BE saat posisi ditutup, jadi tanpa field ini R sebuah trade
    # tidak bisa dihitung ulang — dan bug BE-dini kemarin justru lolos
    # sekian lama karena R tidak pernah bisa diaudit.
    "asym_initial_sl",
    "trailing_stop",
    "entry_gate",
    "entry_tf",
    "rsi_at_entry",
    "adx_at_entry",
    "vol_ratio_at_entry",
    "vol_ratio_recorded",
    "funding_at_entry",
    "crowding_label",
    "strategy_name",
)


def _default_event(**kwargs: Any) -> dict[str, Any]:
    event = {
        "timestamp": float(kwargs.get("timestamp") or time.time()),
        "cycle": int(kwargs.get("cycle") or 0),
        "trade_uuid": str(kwargs.get("trade_uuid") or ""),
        "position_uuid": str(kwargs.get("position_uuid") or ""),
        "pair": str(kwargs.get("pair") or ""),
        "currency": str(kwargs.get("currency") or _infer_currency(str(kwargs.get("pair") or ""))),
        "exchange": str(kwargs.get("exchange") or _infer_exchange(str(kwargs.get("pair") or ""))),
        "side": str(kwargs.get("side") or "LONG"),
        "strategy": str(kwargs.get("strategy") or ""),
        "policy": str(kwargs.get("policy") or ""),
        "entry_price": _f(kwargs.get("entry_price")),
        "exit_price": _f(kwargs.get("exit_price")),
        "size": _f(kwargs.get("size")),
        "notional": _f(kwargs.get("notional")),
        "pnl": _f(kwargs.get("pnl")),
        "pnl_pct": _f(kwargs.get("pnl_pct")),
        "hold_seconds": _f(kwargs.get("hold_seconds")),
        "exit_reason": str(kwargs.get("exit_reason") or ""),
        "market_regime": str(kwargs.get("market_regime") or ""),
        "expectancy": _f(kwargs.get("expectancy")),
        "confidence": _f(kwargs.get("confidence")),
        "live_or_shadow": str(kwargs.get("live_or_shadow") or "live"),
        "status": str(kwargs.get("status") or "EXIT").upper(),
        "order_id": str(kwargs.get("order_id") or ""),
        "fill_count": int(kwargs.get("fill_count") or 0),
    }
    for field in REQUIRED_FIELDS:
        event.setdefault(field, "" if field in ("pair", "strategy", "policy", "exit_reason") else 0)
    for field in ALPHA_FORENSIC_FIELDS:
        if field in kwargs and kwargs[field] is not None:
            event[field] = kwargs[field]
    for field in (
        "fee_paid_quote",
        "fee_entry_quote",
        "fee_exit_quote",
        "slippage_cost_quote",
        "spread_cost_quote",
        "total_execution_drag_quote",
        "pnl_gross_quote",
    ):
        if field in kwargs and kwargs[field] is not None:
            event[field] = _f(kwargs[field])
    # G3 (21 Sep 2026): field audit — salin APA ADANYA (termasuk None),
    # supaya "tidak direkam" bisa dibedakan dari "bernilai 0".
    for field in AUDIT_FIELDS:
        if field in kwargs:
            event[field] = kwargs[field]
    return event


def is_phantom_close_row(row: dict[str, Any]) -> bool:
    """Wallet-reconcile phantom close — not an exchange fill; skews history/PnL."""
    try:
        from core.execution.exit_failure_classifier import is_reconciliation_phantom_trade

        return is_reconciliation_phantom_trade(row)
    except Exception:
        pass
    if not isinstance(row, dict):
        return False
    er = str(row.get("exit_reason") or "").upper()
    st = str(row.get("status") or "").upper()
    tid = str(
        row.get("trade_id")
        or row.get("trade_uuid")
        or row.get("position_uuid")
        or ""
    )
    if "MANUAL_OVERRIDE" in er:
        return True
    if st == "MANUAL_EXIT" and "MANUAL" in er:
        return True
    if tid.startswith("recv_"):
        return True
    return False


def _close_row_priority(row: dict[str, Any]) -> int:
    er = str(row.get("exit_reason") or "").upper()
    st = str(row.get("status") or "").upper()
    if is_phantom_close_row(row):
        return 0
    if "TAKE" in er and "PROFIT" in er:
        return 100
    if "STOP" in er or st == "STOPLOSS":
        return 90
    if "TRAIL" in er:
        return 80
    if st in ("EXIT", "MAX_HOLD", "PARTIAL_EXIT", "TRAIL"):
        return 70
    return 40


def _rewrite_ledger_rows(rows: list[dict[str, Any]]) -> bool:
    try:
        os.makedirs(os.path.dirname(LEDGER_PATH) or ".", exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(LEDGER_PATH) or ".", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1
            for r in rows:
                f.write(json.dumps(r, allow_nan=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, LEDGER_PATH)
        _refresh_index(rows)
        _persist_closed_positions_snapshot(rows)
        return True
    except Exception:
        log.warning("[LIVE_HISTORY] ledger rewrite failed", exc_info=True)
        return False


def purge_phantom_ledger_rows(*, dedupe_window_sec: float = 7200.0) -> dict[str, Any]:
    """
    Remove MANUAL_OVERRIDE phantoms and duplicate closes (keep highest-priority exit).

    Returns stats dict; rewrites ``trade_ledger.jsonl`` when rows were removed.
    """
    rows = _read_all_rows()
    if not rows:
        return {"removed_phantom": 0, "removed_duplicate": 0, "kept": 0}

    kept: list[dict[str, Any]] = []
    removed_phantom = 0
    for r in rows:
        st = str(r.get("status") or "").upper()
        if st in ("ENTRY", "OPEN"):
            kept.append(r)
            continue
        if is_phantom_close_row(r):
            removed_phantom += 1
            continue
        kept.append(r)

    # Dedupe closed rows: same pair + near timestamp → keep best exit source
    entries: list[dict[str, Any]] = []
    closes: list[dict[str, Any]] = []
    for r in kept:
        st = str(r.get("status") or "").upper()
        if st in ("ENTRY", "OPEN"):
            entries.append(r)
        else:
            closes.append(r)

    closes.sort(key=lambda r: _f(r.get("timestamp")))
    winners: list[dict[str, Any]] = []
    removed_duplicate = 0
    for r in closes:
        pair = str(r.get("pair") or "")
        ts = _f(r.get("timestamp"))
        merged = False
        for i, w in enumerate(winners):
            if str(w.get("pair") or "") != pair:
                continue
            if abs(_f(w.get("timestamp")) - ts) > dedupe_window_sec:
                continue
            if _close_row_priority(r) > _close_row_priority(w):
                winners[i] = r
            removed_duplicate += 1
            merged = True
            break
        if not merged:
            winners.append(r)

    out = entries + winners
    out.sort(key=lambda r: _f(r.get("timestamp")))
    removed_total = removed_phantom + removed_duplicate
    if removed_total > 0:
        _rewrite_ledger_rows(out)
    return {
        "removed_phantom": removed_phantom,
        "removed_duplicate": removed_duplicate,
        "removed_total": removed_total,
        "kept": len(out),
    }


def classify_status_from_exit_reason(reason: str) -> str:
    r = str(reason or "").upper()
    if "PARTIAL" in r:
        return "PARTIAL_EXIT"
    if "TRAIL" in r:
        return "TRAIL"
    if "STOP" in r or "SL" in r:
        return "STOPLOSS"
    if "MAX_HOLD" in r or "TIME" in r or "DEADLOCK" in r:
        return "MAX_HOLD"
    if "REGIME" in r:
        return "REGIME_EXIT"
    if "MANUAL" in r:
        return "MANUAL_EXIT"
    return "EXIT"


def _read_all_rows() -> list[dict[str, Any]]:
    if not os.path.isfile(LEDGER_PATH):
        return []
    rows: list[dict[str, Any]] = []
    try:
        with open(LEDGER_PATH, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                obj = _safe_line_to_obj(line)
                if obj:
                    rows.append(obj)
    except Exception:
        log.warning("[LIVE_HISTORY] read ledger failed", exc_info=True)
    return rows


def _write_index(index: dict[str, Any]) -> None:
    try:
        os.makedirs(os.path.dirname(INDEX_PATH) or ".", exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(INDEX_PATH) or ".", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1  # ownership transferred to file object
            json.dump(index, f, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, INDEX_PATH)
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        log.debug("[LIVE_HISTORY] write index failed", exc_info=True)


def _refresh_index(rows: list[dict[str, Any]]) -> None:
    seen: set[str] = set()
    first_ts = 0.0
    last_ts = 0.0
    for r in rows:
        tu = str(r.get("trade_uuid") or "")
        if tu:
            seen.add(tu)
        ts = _f(r.get("timestamp"))
        if first_ts <= 0 or (ts > 0 and ts < first_ts):
            first_ts = ts
        if ts > last_ts:
            last_ts = ts
    _write_index(
        {
            "schema_version": 1,
            "updated_at": time.time(),
            "rows_total": len(rows),
            "trade_uuid_count": len(seen),
            "first_trade_ts": first_ts,
            "last_trade_ts": last_ts,
        }
    )


def _maybe_export_swing_close(event: dict[str, Any]) -> None:
    status = str(event.get("status") or "").upper()
    if status in ("ENTRY", "OPEN", ""):
        return
    try:
        import config

        if not getattr(config, "CROSS_BOT_LEARNING_ENABLED", True):
            return
        sl_dir = getattr(config, "SHARED_LEARNING_DIR", "")
        if sl_dir:
            os.environ.setdefault("SHARED_LEARNING_DIR", str(sl_dir))
        from shared_learning.cross_bot_bridge import export_insight

        from core.exchange.trade_result_accounting import classify_trade_result

        pnl_q = float(event.get("pnl") or event.get("pnl_quote") or 0)
        notional = float(event.get("notional") or 0)
        pnl_pct = float(event.get("pnl_pct") or 0)
        result = classify_trade_result(pnl_q, notional_quote=notional)
        if result == "breakeven":
            result = "flat"
        export_insight(
            "swing",
            event="swing_close",
            pair=str(event.get("pair") or ""),
            payload={
                "result": result,
                "pnl_pct": pnl_pct,
                "exit_reason": event.get("exit_reason"),
                "market_regime": event.get("market_regime"),
                "strategy": event.get("strategy"),
                "confidence": event.get("confidence"),
                "exchange": str(getattr(config, "EXCHANGE", "binance") or "binance"),
            },
        )
    except Exception:
        log.debug("[CROSS_BOT] swing export skipped", exc_info=True)


def append_live_history_event(**kwargs: Any) -> bool:
    event = _default_event(**kwargs)
    try:
        os.makedirs(os.path.dirname(LEDGER_PATH) or ".", exist_ok=True)
        with open(LEDGER_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(event, allow_nan=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        rows = _read_all_rows()
        _refresh_index(rows)
        _persist_closed_positions_snapshot(rows)
        log.info(
            "[LIVE_HISTORY_APPEND] trade_uuid=%s pair=%s status=%s ledger_size=%s append_ok=%s",
            event.get("trade_uuid") or "-",
            event.get("pair") or "-",
            event.get("status") or "-",
            len(rows),
            True,
        )
        _maybe_export_swing_close(event)
        return True
    except Exception:
        log.warning("[LIVE_HISTORY_APPEND] append failed", exc_info=True)
        return False


def _persist_closed_positions_snapshot(rows: list[dict[str, Any]]) -> None:
    closed = [r for r in rows if str(r.get("status") or "").upper() not in ("ENTRY", "OPEN")]
    payload = {"schema_version": 1, "updated_at": time.time(), "closed_positions": closed}
    try:
        os.makedirs(os.path.dirname(CLOSED_POSITIONS_PATH) or ".", exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(CLOSED_POSITIONS_PATH) or ".", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1  # ownership transferred to file object
            json.dump(payload, f, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CLOSED_POSITIONS_PATH)
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        log.debug("[LIVE_HISTORY] closed snapshot persist failed", exc_info=True)


def load_live_history(limit: int = 0, offset: int = 0) -> list[dict[str, Any]]:
    rows = _read_all_rows()
    # P3: Backfill currency/exchange for legacy rows that predate this field
    for r in rows:
        if isinstance(r, dict) and "currency" not in r:
            pair = str(r.get("pair") or "")
            r["currency"] = _infer_currency(pair)
            r["exchange"] = _infer_exchange(pair)
    rows.sort(key=lambda r: _f(r.get("timestamp")), reverse=True)
    if offset > 0:
        rows = rows[offset:]
    if limit > 0:
        rows = rows[:limit]
    return rows


def validate_live_history() -> dict[str, Any]:
    rows_raw = _read_all_rows()
    duplicate = 0
    corrupt = 0
    missing = 0
    recovered = 0
    seen: set[str] = set()
    clean: list[dict[str, Any]] = []
    for r in rows_raw:
        if not isinstance(r, dict):
            corrupt += 1
            continue
        tu = str(r.get("trade_uuid") or "")
        if tu and tu in seen:
            duplicate += 1
        if tu:
            seen.add(tu)
        mf = REQUIRED_FIELDS.difference(set(r.keys()))
        if mf:
            missing += 1
            patched = _default_event(**r)
            clean.append(patched)
            recovered += 1
        else:
            clean.append(r)
    _refresh_index(clean)
    return {
        "ledger_rows": len(rows_raw),
        "duplicate_trade_uuid": duplicate,
        "corrupt_rows": corrupt,
        "missing_fields": missing,
        "recovered_rows": recovered,
    }


def hydrate_live_history() -> dict[str, Any]:
    t0 = time.time()
    rows = _read_all_rows()
    _refresh_index(rows)
    first_trade = rows[0].get("timestamp") if rows else 0
    last_trade = rows[-1].get("timestamp") if rows else 0
    out = {
        "loaded_rows": len(rows),
        "first_trade": first_trade,
        "last_trade": last_trade,
        "ledger_size": os.path.getsize(LEDGER_PATH) if os.path.isfile(LEDGER_PATH) else 0,
        "hydrate_ms": round((time.time() - t0) * 1000.0, 2),
    }
    log.info(
        "[LIVE_HISTORY_HYDRATION] loaded_rows=%s first_trade=%s last_trade=%s ledger_size=%s hydrate_ms=%s",
        out["loaded_rows"],
        out["first_trade"],
        out["last_trade"],
        out["ledger_size"],
        out["hydrate_ms"],
    )
    return out


def export_live_history_csv(path: str) -> bool:
    rows = _read_all_rows()
    if not rows:
        return False
    cols = list(REQUIRED_FIELDS)
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            for r in rows:
                w.writerow({k: r.get(k) for k in cols})
        return True
    except Exception:
        log.warning("[LIVE_HISTORY_EXPORT] csv failed path=%s", path, exc_info=True)
        return False
