"""
Append-only closed-trade log for dashboard realized performance (``data/trade_history.json``).

Written from ``trade_memory.record_trade`` after CSV/JSONL succeed — failures are logged only
and never propagate (trading must continue).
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


def _active_exchange() -> str:
    return str(getattr(config, "EXCHANGE", "binance") or "binance").strip().lower()


def _is_usdt_spot_exchange() -> bool:
    return _active_exchange() in ("bybit", "binance")


_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_THIS_DIR, "..", ".."))


def _trade_history_path() -> str:
    env = (os.getenv("TRADE_HISTORY_JSON_PATH") or "").strip()
    if env:
        return env
    return os.path.join(_REPO_ROOT, "data", "trade_history.json")


TRADE_HISTORY_JSON_PATH = _trade_history_path()

MAX_TRADES = 2000

STANDARD_EXIT_REASONS = frozenset(
    {
        "TAKE_PROFIT",
        "STOP_LOSS",
        "TRAILING_STOP",
        "PROFIT_LOCK",
        "TIME_EXIT",
        "ROTATION_EXIT",
        "ADAPTIVE_EXIT",
        "MANUAL_EXIT",
        "MANUAL_OVERRIDE",
        "RECONCILE_CLOSE",
        "BOT_EXIT",
        "TESIS_BATAL",
        "HERMES_EXIT",
        "ENTRY_QUALITY_ABORT",
        "TREND_STALL_EXIT",
    }
)


def normalize_exit_reason(raw: str) -> str:
    """Map engine/legacy strings to canonical dashboard codes."""
    try:
        from core.execution.exit_layers import normalize_exit_reason as _layer_norm

        return _layer_norm(raw)
    except Exception:
        pass
    s = (raw or "").strip().upper()
    if not s:
        return "MANUAL_EXIT"
    if "TAKE" in s and "PROFIT" in s:
        return "TAKE_PROFIT"
    if "STOP" in s and "LOSS" in s:
        return "STOP_LOSS"
    if "TRAIL" in s:
        return "TRAILING_STOP"
    if "PROFIT LOCK" in s or "PROFIT_LOCK" in s:
        return "PROFIT_LOCK"
    if "MAX SWING" in s or "FUSE" in s or "TIME EXIT" in s or "HELD" in s or "DEADLOCK" in s:
        return "TIME_EXIT"
    if "ROTATION" in s:
        return "ROTATION_EXIT"
    if "PQS" in s or "QUALITY" in s or "ADAPTIVE" in s:
        return "ADAPTIVE_EXIT"
    if "MANUAL_OVERRIDE" in s or "EXTERNAL" in s:
        return "MANUAL_OVERRIDE"
    if s in STANDARD_EXIT_REASONS:
        return s
    if "MANUAL" in s and "OVERRIDE" not in s:
        return "MANUAL_EXIT"
    return "BOT_EXIT"


def _coerce_float(x: Any) -> float:
    try:
        v = float(x or 0)
        if math.isnan(v) or math.isinf(v):
            return 0.0
        return v
    except Exception:
        return 0.0


def _format_hold_minutes(m: float) -> str:
    """Compact hold duration for recent-exits panel."""
    x = max(0.0, float(m or 0))
    if x < 60:
        return f"{x:.0f}m"
    h = int(x // 60)
    rm = int(round(x - h * 60))
    if h < 48:
        return f"{h}h{rm:02d}m" if rm else f"{h}h"
    d = h // 24
    rh = h % 24
    return f"{d}d{rh}h"


def _iso(ts: Any) -> str:
    try:
        t = float(ts or 0)
        if t <= 0:
            return ""
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))
    except Exception:
        return ""


def build_dashboard_trade_row(rec_dict: dict[str, Any], pos: Any) -> dict[str, Any]:
    """Single JSON-safe closed-trade row for ``trade_history.json``."""
    direction = str(rec_dict.get("direction", "long") or "long").strip().lower()
    side = "LONG" if direction != "short" else "SHORT"
    qty = _coerce_float(getattr(pos, "qty", None) or rec_dict.get("qty"))
    entry = _coerce_float(rec_dict.get("entry_price"))
    exit_p = _coerce_float(rec_dict.get("exit_price"))
    pnl_quote = _coerce_float(rec_dict.get("pnl_quote"))
    pnl_pct = _coerce_float(rec_dict.get("pnl_pct"))
    opened = rec_dict.get("opened_at", 0)
    closed = rec_dict.get("closed_at", time.time())
    hold = _coerce_float(rec_dict.get("hold_minutes"))
    try:
        from core.persistence.dashboard_trade_events import infer_trade_source
        from core.ops.trading_mode import paper_trade_history_labels

        _src = infer_trade_source(rec_dict, pos=pos)
        _los_override, _src_override = paper_trade_history_labels()
        if _los_override == "live":
            _src = _src_override
    except Exception:
        _src = "PAPER"
        _los_override = ""
    _los = str(
        getattr(pos, "position_type", None)
        or rec_dict.get("live_or_shadow")
        or rec_dict.get("position_type")
        or ""
    )
    if _los_override == "live":
        _los = "live"
    sl_px = _coerce_float(getattr(pos, "stop_loss", None) or rec_dict.get("stop_loss"))
    tp_px = _coerce_float(
        getattr(pos, "take_profit", None) or rec_dict.get("take_profit")
    )
    strat = str(
        rec_dict.get("strategy")
        or rec_dict.get("strategy_name")
        or getattr(pos, "strategy_name", "")
        or getattr(pos, "strategy_type", "")
        or ""
    ).strip()
    pair = str(rec_dict.get("pair", "") or "")
    quote = "USDT" if str(pair).upper().endswith("/USDT") else (
        "IDR" if str(pair).upper().endswith("/IDR") else ""
    )
    if not quote and _is_usdt_spot_exchange():
        quote = "USDT"
    return {
        "pair": pair,
        "side": side,
        "quote": quote,
        "entry_price": round(entry, 8),
        "exit_price": round(exit_p, 8),
        "quantity": round(qty, 12),
        "realized_pnl_quote": round(pnl_quote, 2),
        "realized_pnl_pct": round(pnl_pct, 4),
        "exit_reason": normalize_exit_reason(str(rec_dict.get("exit_reason", "") or "")),
        "exit_reason_raw": str(rec_dict.get("exit_reason", "") or "").strip(),
        "btc_bias": str(rec_dict.get("btc_bias") or getattr(pos, "btc_bias", "") or "neutral")
        .strip()
        .lower()
        or "neutral",
        "result": str(rec_dict.get("result") or "").strip().lower(),
        "pnl_pct": round(pnl_pct, 4),
        "pnl_quote": round(pnl_quote, 4),
        "closed_at_str": str(rec_dict.get("closed_at_str") or _iso(closed)),
        "regime": str(rec_dict.get("regime") or getattr(pos, "regime", "") or "").strip(),
        "duration_minutes": round(hold, 2),
        "opened_at": _iso(opened),
        "closed_at": _iso(closed),
        "trade_id": str(rec_dict.get("trade_id", "") or ""),
        "source": _src,
        "live_or_shadow": _los,
        "strategy": strat or "UNKNOWN",
        "strategy_name": strat,
        "stop_loss": round(sl_px, 8) if sl_px > 0 else None,
        "take_profit": round(tp_px, 8) if tp_px > 0 else None,
        "sl_pct": round(_coerce_float(rec_dict.get("sl_pct")), 4),
        "tp_pct": round(_coerce_float(rec_dict.get("tp_pct")), 4),
        "trade_outcome_class": str(rec_dict.get("trade_outcome_class") or "clean"),
        "system_failure_reason": str(rec_dict.get("system_failure_reason") or ""),
        "counts_toward_strategy_learning": bool(
            rec_dict.get("counts_toward_strategy_learning", True)
        ),
        "order_id": str(rec_dict.get("order_id") or getattr(pos, "order_id", "") or ""),
        "fill_count": int(rec_dict.get("fill_count") or getattr(pos, "fill_count", 0) or 0),
    }


_SOURCE_PRIORITY: dict[str, int] = {
    "TAKE_PROFIT": 100,
    "STOP_LOSS": 90,
    "TRAILING_STOP": 80,
    "PROFIT_LOCK": 85,
    "TIME_EXIT": 70,
    "ROTATION_EXIT": 65,
    "ADAPTIVE_EXIT": 60,
    "WEAK_EXPECTANCY": 50,
    "MANUAL_EXIT": 20,
    "MANUAL_OVERRIDE": 20,
    "RECONCILE_CLOSE": 10,
}


def _source_priority(reason: str) -> int:
    norm = normalize_exit_reason(str(reason or ""))
    if "WEAK" in norm or norm == "ADAPTIVE_EXIT":
        return _SOURCE_PRIORITY.get("WEAK_EXPECTANCY", 50)
    return _SOURCE_PRIORITY.get(norm, 40)


def _close_ts_epoch(trade: dict[str, Any]) -> float:
    raw = trade.get("closed_at")
    if isinstance(raw, (int, float)):
        return float(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            return time.mktime(time.strptime(raw.strip()[:19], "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            pass
    return 0.0


def _duplicate_group_key(trade: dict[str, Any]) -> str:
    """Bucket rows that describe the same position close (geometry, not recv_* trade ids)."""
    pair = str(trade.get("pair") or "")
    entry = round(_coerce_float(trade.get("entry_price")), 4)
    opened = str(trade.get("opened_at") or "")
    # Hour-level open bucket groups SL + MANUAL_OVERRIDE on the same position.
    open_h = opened[:13] if len(opened) >= 13 else opened
    return f"pair:{pair}|entry:{entry}|openh:{open_h}"


def _pnl_similar(a: dict[str, Any], b: dict[str, Any]) -> bool:
    pa = _coerce_float(a.get("realized_pnl_quote") or a.get("pnl_quote"))
    pb = _coerce_float(b.get("realized_pnl_quote") or b.get("pnl_quote"))
    if pa == 0 and pb == 0:
        return True
    denom = max(abs(pa), abs(pb), 1.0)
    return abs(pa - pb) / denom < 0.35


def dedupe_dashboard_trades(
    trades: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """
    Keep one row per position close; prefer higher-priority exit source.

    Examples: STOP_LOSS beats MANUAL_OVERRIDE; TAKE_PROFIT beats MANUAL_OVERRIDE.
    """
    if not trades:
        return [], 0
    groups: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for idx, t in enumerate(trades):
        if not isinstance(t, dict):
            continue
        key = _duplicate_group_key(t)
        groups.setdefault(key, []).append((idx, t))

    kept_indices: set[int] = set()
    removed = 0
    for key, members in groups.items():
        if len(members) == 1:
            kept_indices.add(members[0][0])
            continue
        winner = max(
            members,
            key=lambda item: (_source_priority(str(item[1].get("exit_reason") or "")), -item[0]),
        )
        kept_indices.add(winner[0])
        removed += len(members) - 1

    out = [t for i, t in enumerate(trades) if i in kept_indices and isinstance(t, dict)]
    return out, removed


def pnl_stats_epoch_ts() -> float:
    """Unix ts (local) — closed trades before this are archived / excluded on Bybit."""
    return float(getattr(config, "LIVE_PNL_STATS_EPOCH_TS", 0) or 0)


def _archive_path_abs() -> str:
    rel = str(getattr(config, "LIVE_PNL_ARCHIVE_PATH", "") or "").strip()
    if not rel:
        rel = os.path.join("data", "archive", "trade_history_pre_bybit.json")
    if os.path.isabs(rel):
        return rel
    return os.path.join(_REPO_ROOT, rel)


def _system_failure_history_path() -> str:
    rel = str(getattr(config, "SYSTEM_FAILURE_HISTORY_PATH", "") or "").strip()
    if not rel:
        rel = os.path.join("data", "archive", "system_failure_trades.json")
    if os.path.isabs(rel):
        return rel
    return os.path.join(_REPO_ROOT, rel)


def trade_counts_toward_trading_history(trade: dict[str, Any]) -> bool:
    """
    True only for **clean** bot closes on the active live book.

    System failures and recovery/shadow rows are kept for forensic audit but must
    not appear in trading history, win rate, or strategy performance stats.
    """
    if not trade_counts_toward_live_realized_stats(trade):
        return False
    try:
        from core.execution.exit_failure_classifier import counts_toward_strategy_learning

        return counts_toward_strategy_learning(trade)
    except Exception:
        return True


def trade_counts_toward_live_realized_stats(trade: dict[str, Any]) -> bool:
    """
    Scope closed-trade stats to the active exchange book.

    On Bybit live, legacy Indodax ``/IDR`` rows and pre-epoch closes must not
    affect ``realized_pnl_quote`` or loss-streak confidence gates.
    """
    if not isinstance(trade, dict):
        return False
    try:
        from core.execution.exit_failure_classifier import is_reconciliation_phantom_trade

        if is_reconciliation_phantom_trade(trade):
            return False
    except Exception:
        pass
    pair = str(trade.get("pair") or "").strip().upper()
    src = str(trade.get("source") or "").strip().upper()
    los = str(trade.get("live_or_shadow") or "").strip().lower()
    if "SHADOW" in src:
        return False
    if not _is_usdt_spot_exchange():
        return True
    if pair.endswith("/IDR"):
        return False
    epoch = pnl_stats_epoch_ts()
    if epoch > 0 and _close_ts_epoch(trade) + 1e-6 < epoch:
        return False
    if pair.endswith("/USDT"):
        if str(trade.get("strategy") or "").upper() in ("TEST", "TESTHERMES"):
            return False
        if any(_k in pair for _k in ("TEST", "MAETEST", "DUMMY", "SAMPLE")):
            return False
        return los in ("", "live") or src in ("", "LIVE")
    entry = _coerce_float(trade.get("entry_price"))
    if entry > 500:
        return False
    if los == "live" or src == "LIVE":
        return True
    return False


def split_trades_by_pnl_scope(
    trades: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (active_book, archived_book) using ``trade_counts_toward_live_realized_stats``."""
    active: list[dict[str, Any]] = []
    archived: list[dict[str, Any]] = []
    for t in trades or []:
        if not isinstance(t, dict):
            continue
        if trade_counts_toward_live_realized_stats(t):
            active.append(t)
        else:
            archived.append(t)
    return active, archived


def load_archived_trade_history(path: str | None = None) -> list[dict[str, Any]]:
    """Read-only archive of pre-Bybit / legacy closed trades."""
    return load_trade_history_json(path or _archive_path_abs())


def recompute_consecutive_losses(trades: list[dict[str, Any]]) -> float:
    """Global live loss streak from clean scoped closed trades (chronological)."""
    scoped, _ = filter_trades_for_runtime_stats(trades)
    scoped, _ = filter_trades_for_trading_history(scoped)
    if not scoped:
        return 0.0
    ordered = sorted(scoped, key=_close_ts_epoch)
    streak = 0.0
    for t in ordered:
        pnl = _coerce_float(t.get("realized_pnl_quote"))
        if pnl == 0:
            pnl = _coerce_float(t.get("pnl_quote"))
        if pnl > 0:
            streak = 0.0
        elif pnl < 0:
            streak += 1.0
    return streak


def recompute_pair_consecutive_losses(trades: list[dict[str, Any]]) -> dict[str, int]:
    """Per-pair loss streaks from clean scoped closed trades."""
    scoped, _ = filter_trades_for_runtime_stats(trades)
    scoped, _ = filter_trades_for_trading_history(scoped)
    if not scoped:
        return {}
    ordered = sorted(scoped, key=_close_ts_epoch)
    out: dict[str, int] = {}
    for t in ordered:
        pair = str(t.get("pair") or "").strip()
        if not pair:
            continue
        pnl = _coerce_float(t.get("realized_pnl_quote"))
        if pnl == 0:
            pnl = _coerce_float(t.get("pnl_quote"))
        if pnl > 0:
            out[pair] = 0
        elif pnl < 0:
            out[pair] = out.get(pair, 0) + 1
    return {k: v for k, v in out.items() if v > 0}


def ensure_bybit_pnl_archive(*, force: bool = False) -> dict[str, Any]:
    """
    Move out-of-scope rows from ``trade_history.json`` into the archive file.

    Idempotent: safe to call on every boot when ``LIVE_PNL_AUTO_ARCHIVE_ON_BOOT`` is set.
    """
    if not _is_usdt_spot_exchange():
        return {"skipped": True, "reason": f"not_{_active_exchange()}"}

    active_path = os.path.abspath(TRADE_HISTORY_JSON_PATH)
    archive_path = _archive_path_abs()
    all_trades = load_trade_history_json(active_path, raw=True)
    active, to_archive = split_trades_by_pnl_scope(all_trades)

    if not to_archive and not force:
        return {
            "skipped": True,
            "reason": "already_clean",
            "active_trades": len(active),
            "archived_trades": len(load_archived_trade_history(archive_path)),
        }

    existing_archive = load_archived_trade_history(archive_path) if os.path.isfile(archive_path) else []
    merged_archive = list(existing_archive)
    seen = {_duplicate_group_key(t) for t in merged_archive if isinstance(t, dict)}
    added = 0
    for t in to_archive:
        key = _duplicate_group_key(t)
        if key in seen:
            continue
        merged_archive.append(t)
        seen.add(key)
        added += 1

    os.makedirs(os.path.dirname(archive_path) or ".", exist_ok=True)
    epoch = pnl_stats_epoch_ts()
    archive_payload = {
        "schema_version": 1,
        "archive_kind": "pre_bybit_pnl",
        "epoch_ts": epoch,
        "epoch_label": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(epoch)),
        "updated_at": time.time(),
        "trades": merged_archive,
        "note": "Legacy Indodax / pre-Bybit closes — excluded from bot PNL and loss-streak gates.",
    }
    archive_tmp = archive_path + ".tmp"
    with open(archive_tmp, "w", encoding="utf-8") as f:
        json.dump(archive_payload, f, indent=2, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(archive_tmp, archive_path)

    if not _atomic_write_trades(active, active_path):
        log.warning("[PNL_ARCHIVE] active book write failed path=%s", active_path)
        return {"ok": False, "reason": "active_write_failed"}

    stats = compute_realized_stats(active, net_invested_capital=0.0, scope_to_active_exchange=False)
    log.warning(
        "[PNL_ARCHIVE] moved=%s active=%s archive_total=%s scoped_pnl=%.2f epoch=%s",
        added,
        len(active),
        len(merged_archive),
        float(stats.get("total_realized_pnl_quote") or 0),
        archive_payload["epoch_label"],
    )
    return {
        "ok": True,
        "moved": added,
        "active_trades": len(active),
        "archive_trades": len(merged_archive),
        "scoped_pnl": float(stats.get("total_realized_pnl_quote") or 0),
        "epoch_ts": epoch,
        "archive_path": archive_path,
    }


def filter_trades_for_runtime_stats(
    trades: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Return (scoped_trades, legacy_excluded_count)."""
    scoped: list[dict[str, Any]] = []
    excluded = 0
    for t in trades or []:
        if trade_counts_toward_live_realized_stats(t):
            scoped.append(t)
        else:
            excluded += 1
    return scoped, excluded


def filter_trades_for_trading_history(
    trades: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Return (clean_history_trades, excluded_count)."""
    scoped: list[dict[str, Any]] = []
    excluded = 0
    for t in trades or []:
        if trade_counts_toward_trading_history(t):
            scoped.append(t)
        else:
            excluded += 1
    return scoped, excluded


def load_trade_history_json(
    path: str | None = None,
    *,
    clean_only: bool = True,
    raw: bool = False,
) -> list[dict[str, Any]]:
    """Return trades list (newest at end); empty on error.

    When ``clean_only`` (default), system_failure and excluded rows are omitted.
    Set ``raw=True`` to read the file verbatim (migration / audit).
    """
    p = os.path.abspath(path or TRADE_HISTORY_JSON_PATH)
    if not os.path.isfile(p):
        return []
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        rows: list[dict[str, Any]] = []
        if isinstance(data, list):
            rows = [x for x in data if isinstance(x, dict)]
        elif isinstance(data, dict):
            tr = data.get("trades")
            if isinstance(tr, list):
                rows = [x for x in tr if isinstance(x, dict)]
        if raw or not clean_only:
            return rows
        scoped, _ = filter_trades_for_trading_history(rows)
        return scoped
    except Exception:
        log.exception("[TRADE_HISTORY_JSON] load failed path=%s", p)
        return []


def cleanup_trade_history_file(path: str | None = None) -> dict[str, Any]:
    """
    Remove phantom / system-failure rows and dedupe position closes in trade_history.json.
    """
    p = os.path.abspath(path or TRADE_HISTORY_JSON_PATH)
    rows = load_trade_history_json(p, raw=True)
    if not rows:
        return {"removed": 0, "kept": 0}

    before = len(rows)
    clean, excluded = filter_trades_for_trading_history(rows)
    deduped, dup_removed = dedupe_dashboard_trades(clean)
    if len(deduped) != before:
        _atomic_write_trades(deduped, p)
    return {
        "removed": before - len(deduped),
        "kept": len(deduped),
        "excluded_system": excluded,
        "dedupe_removed": dup_removed,
    }


def load_system_failure_trade_history(path: str | None = None) -> list[dict[str, Any]]:
    """Forensic archive — closes excluded from trading history."""
    p = os.path.abspath(path or _system_failure_history_path())
    if not os.path.isfile(p):
        return []
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            tr = data.get("trades")
            if isinstance(tr, list):
                return [x for x in tr if isinstance(x, dict)]
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]
    except Exception:
        log.debug("[TRADE_HISTORY_JSON] system failure archive load failed", exc_info=True)
    return []


def _append_system_failure_history_row(row: dict[str, Any]) -> None:
    """Append to forensic archive (never raises)."""
    try:
        p = _system_failure_history_path()
        existing = load_system_failure_trade_history(p)
        existing.append(row)
        if len(existing) > MAX_TRADES:
            existing = existing[-MAX_TRADES:]
        payload = {
            "schema_version": 1,
            "archive_kind": "system_failure",
            "updated_at": time.time(),
            "note": "Exit/monitor infrastructure failures — excluded from trading history.",
            "trades": existing,
        }
        d = os.path.dirname(p) or "."
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".sysfail_", suffix=".tmp", dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, allow_nan=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, p)
        except Exception:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise
    except Exception:
        log.warning("[TRADE_HISTORY_JSON] system_failure archive append failed", exc_info=True)


def _load_jsonl_exit_index() -> dict[str, str]:
    """trade_id → raw exit_reason from trades.jsonl (source of truth for bot closes)."""
    path = os.path.join(_REPO_ROOT, "data", "trades.jsonl")
    if not os.path.isfile(path):
        return {}
    out: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(row, dict):
                    continue
                tid = str(row.get("trade_id") or "").strip()
                raw = str(row.get("exit_reason") or "").strip()
                if tid and raw:
                    out[tid] = raw
    except Exception:
        log.debug("[TRADE_HISTORY_JSON] jsonl exit index failed", exc_info=True)
    return out


def repair_exit_reasons_from_jsonl(*, apply: bool = True) -> dict[str, Any]:
    """
    Fix mislabeled MANUAL_EXIT rows using trades.jsonl raw exit_reason.

    PROFIT LOCK / micro-peak exits were mapped to MANUAL_EXIT before normalize fix.
    """
    index = _load_jsonl_exit_index()
    if not index:
        return {"skipped": True, "reason": "no_jsonl_index"}

    history_path = os.path.abspath(TRADE_HISTORY_JSON_PATH)
    trades = load_trade_history_json(history_path, raw=True)
    hist_fixed = 0
    for row in trades:
        if not isinstance(row, dict):
            continue
        tid = str(row.get("trade_id") or "").strip()
        if not tid or tid not in index:
            continue
        raw = index[tid]
        norm = normalize_exit_reason(raw)
        old = str(row.get("exit_reason") or "")
        if old == norm and str(row.get("exit_reason_raw") or "") == raw:
            continue
        if old in ("MANUAL_EXIT", "BOT_EXIT", "") or old != norm:
            row["exit_reason"] = norm
            row["exit_reason_raw"] = raw
            hist_fixed += 1

    events_fixed = 0
    try:
        from core.persistence.dashboard_trade_events import (
            TRADE_EXIT_EVENTS_PATH,
            _atomic_write_events,
            load_trade_exit_events,
        )

        events = load_trade_exit_events()
        for ev in events:
            if not isinstance(ev, dict):
                continue
            cu = str(ev.get("close_uuid") or ev.get("event_id") or "").strip()
            if not cu or cu not in index:
                continue
            raw = index[cu]
            norm = normalize_exit_reason(raw)
            if str(ev.get("exit_reason") or "") == norm:
                continue
            if str(ev.get("exit_reason") or "") in ("MANUAL_EXIT", "BOT_EXIT", ""):
                ev["exit_reason"] = norm
                events_fixed += 1
        if apply and events_fixed and not _atomic_write_events(events, TRADE_EXIT_EVENTS_PATH):
            events_fixed = 0
    except Exception:
        log.debug("[TRADE_HISTORY_JSON] exit events repair skipped", exc_info=True)

    if apply and hist_fixed and not _atomic_write_trades(trades, history_path):
        hist_fixed = 0

    if hist_fixed or events_fixed:
        log.warning(
            "[TRADE_HISTORY_REPAIR] history_fixed=%s events_fixed=%s",
            hist_fixed,
            events_fixed,
        )
    return {
        "ok": True,
        "history_fixed": hist_fixed,
        "events_fixed": events_fixed,
        "jsonl_index": len(index),
        "apply": apply,
    }


def ensure_trading_history_clean(*, force: bool = False) -> dict[str, Any]:
    """
    Remove system_failure / excluded rows from ``trade_history.json`` into archive.

    Idempotent — safe on every boot.
    """
    active_path = os.path.abspath(TRADE_HISTORY_JSON_PATH)
    if not os.path.isfile(active_path):
        return {"skipped": True, "reason": "no_active_file"}
    all_trades = load_trade_history_json(active_path, raw=True)
    if not all_trades:
        return {"skipped": True, "reason": "empty"}
    clean = [t for t in all_trades if isinstance(t, dict) and trade_counts_toward_trading_history(t)]
    to_archive = [t for t in all_trades if isinstance(t, dict) and not trade_counts_toward_trading_history(t)]
    if not to_archive and not force:
        return {"ok": True, "moved": 0, "active_trades": len(clean)}
    archive_path = _system_failure_history_path()
    merged = load_system_failure_trade_history(archive_path)
    seen = {_duplicate_group_key(t) for t in merged if isinstance(t, dict)}
    added = 0
    for t in to_archive:
        key = _duplicate_group_key(t)
        if key in seen:
            continue
        merged.append(t)
        seen.add(key)
        added += 1
    os.makedirs(os.path.dirname(archive_path) or ".", exist_ok=True)
    archive_payload = {
        "schema_version": 1,
        "archive_kind": "system_failure",
        "updated_at": time.time(),
        "trades": merged,
        "note": "Exit/monitor infrastructure failures — excluded from trading history.",
    }
    archive_tmp = archive_path + ".tmp"
    with open(archive_tmp, "w", encoding="utf-8") as f:
        json.dump(archive_payload, f, indent=2, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(archive_tmp, archive_path)
    if not _atomic_write_trades(clean, active_path):
        return {"ok": False, "reason": "active_write_failed"}
    log.warning(
        "[TRADE_HISTORY_CLEAN] moved=%s active=%s archive_total=%s",
        added,
        len(clean),
        len(merged),
    )
    return {"ok": True, "moved": added, "active_trades": len(clean), "archive_trades": len(merged)}


def _atomic_write_trades(trades: list[dict[str, Any]], path: str) -> bool:
    payload = {"schema_version": 1, "updated_at": time.time(), "trades": trades}
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".trade_history_", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1  # ownership transferred to file object
            json.dump(payload, f, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        with open(tmp, encoding="utf-8") as rf:
            replay = json.load(rf)
        if not isinstance(replay, dict) or not isinstance(replay.get("trades"), list):
            raise ValueError("invalid shape")
        os.replace(tmp, path)
        return True
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        log.exception("[TRADE_HISTORY_JSON] atomic write failed path=%s", path)
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False


def append_closed_trade_dashboard_row(rec_dict: dict[str, Any], pos: Any) -> None:
    """
    Append one normalized row to ``data/trade_history.json`` (trimmed, atomic).
    System failures go to ``data/archive/system_failure_trades.json`` only.
    Also appends an immutable row to ``data/trade_exit_events.json`` for Recent Exits.
    Never raises.
    """
    try:
        row = build_dashboard_trade_row(rec_dict, pos)
        if not trade_counts_toward_trading_history({**rec_dict, **row}):
            _append_system_failure_history_row(row)
            log.warning(
                "[TRADE_HISTORY] system_failure excluded from history | trade_id=%s pair=%s class=%s reason=%s",
                rec_dict.get("trade_id"),
                rec_dict.get("pair"),
                rec_dict.get("trade_outcome_class"),
                rec_dict.get("system_failure_reason"),
            )
            try:
                from core.persistence.dashboard_trade_events import record_live_close_event

                record_live_close_event(rec_dict, pos)
            except Exception:
                log.debug("[TRADE_EXIT_EVENTS] excluded close event skipped", exc_info=True)
            return
        p = os.path.abspath(TRADE_HISTORY_JSON_PATH)
        existing = load_trade_history_json(p, raw=True)
        existing = [t for t in existing if trade_counts_toward_trading_history(t)]
        existing.append(row)
        if len(existing) > MAX_TRADES:
            existing = existing[-MAX_TRADES:]
        if not _atomic_write_trades(existing, p):
            log.warning("[TRADE_HISTORY_JSON] append skipped (write failed)")
        try:
            from core.persistence.dashboard_trade_events import record_live_close_event

            record_live_close_event(rec_dict, pos)
        except Exception:
            log.debug("[TRADE_EXIT_EVENTS] live close event skipped", exc_info=True)
    except Exception:
        log.exception("[TRADE_HISTORY_JSON] append_closed_trade_dashboard_row failed")


def compute_realized_stats(
    trades: list[dict[str, Any]],
    *,
    net_invested_capital: float,
    scope_to_active_exchange: bool = True,
) -> dict[str, Any]:
    """Aggregate realized metrics for runtime_state / dashboard."""
    net = float(net_invested_capital or 0.0)
    legacy_excluded = 0
    system_failure_excluded = 0
    if scope_to_active_exchange and trades:
        live_scoped, legacy_excluded = filter_trades_for_runtime_stats(trades)
        trades, system_failure_excluded = filter_trades_for_trading_history(live_scoped)
    if not trades:
        return {
            "total_realized_pnl_quote": 0.0,
            "realized_pnl_pct_vs_net": 0.0,
            "total_trades": 0,
            "legacy_trades_excluded": legacy_excluded,
            "system_failure_excluded": system_failure_excluded,
            "stats_scope": _active_exchange(),
            "wins": 0,
            "losses": 0,
            "breakevens": 0,
            "win_rate": 0.0,
            "avg_win_quote": 0.0,
            "avg_loss_quote": 0.0,
            "best_trade_quote": 0.0,
            "worst_trade_quote": 0.0,
            "streak_type": "none",
            "streak_count": 0,
        }
    pnls: list[float] = []
    for t in trades:
        pnls.append(_coerce_float(t.get("realized_pnl_quote")))
    total_r = sum(pnls)
    wins = sum(1 for p in pnls if p > 0)
    losses = sum(1 for p in pnls if p < 0)
    be = sum(1 for p in pnls if p == 0)
    n = len(pnls)
    win_rate = wins / n if n else 0.0
    pos_pnls = [p for p in pnls if p > 0]
    neg_pnls = [p for p in pnls if p < 0]
    avg_win = sum(pos_pnls) / len(pos_pnls) if pos_pnls else 0.0
    avg_loss = sum(neg_pnls) / len(neg_pnls) if neg_pnls else 0.0
    best = max(pnls) if pnls else 0.0
    worst = min(pnls) if pnls else 0.0
    rpct = (total_r / net * 100.0) if net > 0 else 0.0

    streak_type = "none"
    streak_count = 0
    if pnls:
        last = pnls[-1]
        if last > 0:
            streak_type = "win"
            for p in reversed(pnls):
                if p > 0:
                    streak_count += 1
                else:
                    break
        elif last < 0:
            streak_type = "loss"
            for p in reversed(pnls):
                if p < 0:
                    streak_count += 1
                else:
                    break

    return {
        "total_realized_pnl_quote": round(total_r, 2),
        "realized_pnl_pct_vs_net": round(rpct, 4),
        "total_trades": n,
        "wins": wins,
        "losses": losses,
        "breakevens": be,
        "win_rate": round(win_rate * 100.0, 2),
        "avg_win_quote": round(avg_win, 2),
        "avg_loss_quote": round(avg_loss, 2),
        "best_trade_quote": round(best, 2),
        "worst_trade_quote": round(worst, 2),
        "streak_type": streak_type,
        "streak_count": streak_count,
        "legacy_trades_excluded": legacy_excluded,
        "system_failure_excluded": system_failure_excluded,
        "stats_scope": _active_exchange(),
    }


def recent_trades_for_dashboard(trades: list[dict[str, Any]], limit: int = 10) -> list[dict[str, Any]]:
    """
    Recent exit events for dashboard — newest first, same pair may repeat.

    Reads append-only ``trade_exit_events.json``; hydrates from ``trades`` when empty.
    Analytics dedupe (``dedupe_dashboard_trades``) is not applied here.
    """
    try:
        from core.persistence.dashboard_trade_events import (
            load_trade_exit_events,
            recent_exit_events_for_dashboard,
            sync_events_from_trade_history,
        )

        events = load_trade_exit_events()
        if not events and trades:
            sync_events_from_trade_history(trades)
            events = load_trade_exit_events()
        if events:
            return recent_exit_events_for_dashboard(events, limit=limit)
    except Exception:
        log.debug("[TRADE_EXIT_EVENTS] dashboard read failed; legacy fallback", exc_info=True)

    out: list[dict[str, Any]] = []
    tail = trades[-limit:] if trades else []
    for t in reversed(tail):
        if not isinstance(t, dict):
            continue
        try:
            from core.persistence.dashboard_trade_events import normalize_event_row

            out.append(normalize_event_row(t))
        except Exception:
            pnl = _coerce_float(t.get("realized_pnl_quote"))
            pct = _coerce_float(t.get("realized_pnl_pct"))
            win = "WIN" if pnl > 0 else ("LOSS" if pnl < 0 else "FLAT")
            try:
                from core.persistence.dashboard_trade_events import infer_trade_source

                _src = infer_trade_source(t)
            except Exception:
                _src = "PAPER"
            out.append(
                {
                    "pair": str(t.get("pair", "")),
                    "source": _src,
                    "result": win,
                    "pnl_pct": round(pct, 2),
                    "exit_reason": str(t.get("exit_reason", "")),
                    "realized_pnl_quote": round(pnl, 2),
                    "hold_minutes": round(_coerce_float(t.get("duration_minutes")), 2),
                    "hold_label": _format_hold_minutes(_coerce_float(t.get("duration_minutes"))),
                }
            )
    return out
