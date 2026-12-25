"""
Separate Bybit trade books: strategy PnL vs system-failure PnL.

After Bybit CSV reconciliation, EXCHANGE_RECONCILE rows duplicate native bot
closes and bypass exit_failure_classifier. This module:

1. Dedupes reconcile imports vs native bot records (prefer native + Bybit PnL).
2. Enriches rows from system_failure archive (exit_reason, MFE, strategy).
3. Re-applies exit_failure_classifier tags.
4. Moves system_failure / excluded rows out of active trade_history.json.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Any

import config

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def _close_ts(trade: dict[str, Any]) -> float:
    from core.persistence.trade_history_json import _close_ts_epoch

    return _close_ts_epoch(trade)


def _close_day(trade: dict[str, Any]) -> str:
    raw = str(trade.get("closed_at") or "")
    return raw[:10] if len(raw) >= 10 else ""


def _is_reconcile_row(trade: dict[str, Any]) -> bool:
    strat = str(trade.get("strategy") or trade.get("strategy_name") or "").upper()
    tid = str(trade.get("trade_id") or "")
    return strat == "EXCHANGE_RECONCILE" or tid.startswith("bybit_")


def _bybit_sell(trade: dict[str, Any]) -> str:
    return str(trade.get("bybit_order_sell") or "").strip()


def _bybit_buy(trade: dict[str, Any]) -> str:
    return str(trade.get("bybit_order_buy") or "").strip()


def _archive_match_key(trade: dict[str, Any]) -> tuple[str, str, str]:
    pair = str(trade.get("pair") or "")
    day = _close_day(trade)
    sell = _bybit_sell(trade)
    return pair, day, sell


def _build_archive_index(archive: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Index archive rows by trade_id and pair+close_day."""
    by_id: dict[str, dict[str, Any]] = {}
    by_pair_day: dict[tuple[str, str], dict[str, Any]] = {}
    for row in archive or []:
        if not isinstance(row, dict):
            continue
        tid = str(row.get("trade_id") or "")
        if tid:
            by_id[tid] = row
        key = (str(row.get("pair") or ""), _close_day(row))
        if key[0] and key[1]:
            # Prefer row that already has system_failure tag
            prev = by_pair_day.get(key)
            if prev is None or row.get("trade_outcome_class") == "system_failure":
                by_pair_day[key] = row
    out: dict[str, dict[str, Any]] = {}
    for tid, row in by_id.items():
        out[f"id:{tid}"] = row
    for key, row in by_pair_day.items():
        out[f"pd:{key[0]}|{key[1]}"] = row
    return out


def _lookup_archive(trade: dict[str, Any], index: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    tid = str(trade.get("trade_id") or "")
    if tid and f"id:{tid}" in index:
        return index[f"id:{tid}"]
    if not _is_reconcile_row(trade):
        return None
    key = f"pd:{trade.get('pair')}|{_close_day(trade)}"
    match = index.get(key)
    if match is None:
        return None
    if abs(_close_ts(trade) - _close_ts(match)) > 7200:
        return None
    return match


def _enrich_from_archive(trade: dict[str, Any], archive_row: dict[str, Any]) -> dict[str, Any]:
    """Copy bot metadata from forensic archive; keep Bybit PnL when reconciled."""
    out = dict(trade)
    for field in (
        "exit_reason",
        "strategy",
        "strategy_name",
        "stop_loss",
        "take_profit",
        "sl_pct",
        "tp_pct",
        "source",
        "live_or_shadow",
    ):
        val = archive_row.get(field)
        if val not in (None, ""):
            out[field] = val
    for field in ("max_profit_pct", "mfe_pct", "peak_profit_pct"):
        val = _f(archive_row.get(field))
        if val > 0 and _f(out.get(field)) <= 0:
            out[field] = val
    arch_tid = str(archive_row.get("trade_id") or "")
    if arch_tid and _is_reconcile_row(out):
        out["trade_id"] = arch_tid
        out["reconciled_bybit"] = True
        out["bybit_trade_id"] = str(trade.get("trade_id") or "")
    out["archive_enriched"] = True
    return out


def _apply_known_peaks(trade: dict[str, Any]) -> dict[str, Any]:
    out = dict(trade)
    peaks = getattr(config, "KNOWN_TRADE_PEAK_PCT", None) or {}
    if not isinstance(peaks, dict):
        return out
    tid = str(out.get("trade_id") or "")
    if tid in peaks and _f(out.get("max_profit_pct")) <= 0:
        pct = _f(peaks[tid])
        out["max_profit_pct"] = pct
        out["mfe_pct"] = pct
    return out


def patch_native_pnl_from_bybit_ledger(
    trades: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Align native bot PnL with exchange ledger (audit file), keep strategy metadata."""
    import json
    import os

    from core.persistence.bybit_transaction_reconcile import bybit_trade_ledger_path

    path = bybit_trade_ledger_path()
    if not os.path.isfile(path):
        return trades, 0
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        ledger_rows = raw.get("rows") if isinstance(raw, dict) else raw
    except Exception:
        return trades, 0
    if not isinstance(ledger_rows, list) or not ledger_rows:
        return trades, 0

    by_sell: dict[str, dict[str, Any]] = {}
    by_trip: list[dict[str, Any]] = []
    for row in ledger_rows:
        if not isinstance(row, dict):
            continue
        sell = str(row.get("bybit_order_sell") or "").strip()
        if sell:
            by_sell[sell] = row
        by_trip.append(row)

    patched = 0
    out: list[dict[str, Any]] = []
    for t in trades:
        row = dict(t)
        if _is_reconcile_row(row):
            out.append(row)
            continue
        sell = _bybit_sell(row)
        match = by_sell.get(sell) if sell else None
        if match is None:
            pair = str(row.get("pair") or "")
            qty = _f(row.get("quantity"))
            ts = _close_ts(row)
            for lr in by_trip:
                if str(lr.get("pair") or "") != pair:
                    continue
                if abs(_f(lr.get("quantity")) - qty) >= max(qty * 0.02, 0.5):
                    continue
                if abs(_parse_ledger_ts(lr) - ts) >= 10800:
                    continue
                match = lr
                break
        if match is None:
            out.append(row)
            continue
        new_pnl = round(_f(match.get("pnl_quote") or match.get("realized_pnl_quote")), 4)
        old_pnl = round(_f(row.get("realized_pnl_quote") or row.get("pnl_quote")), 4)
        if abs(old_pnl - new_pnl) > 0.015:
            row["realized_pnl_quote"] = new_pnl
            row["pnl_quote"] = new_pnl
            pct = _f(match.get("pnl_pct") or match.get("realized_pnl_pct"))
            if pct != 0.0:
                row["realized_pnl_pct"] = round(pct, 4)
            patched += 1
        sell_id = str(match.get("bybit_order_sell") or "").strip()
        if sell_id and not _bybit_sell(row):
            row["bybit_order_sell"] = sell_id
        row["bybit_pnl_synced"] = True
        out.append(row)
    return out, patched


def _parse_ledger_ts(row: dict[str, Any]) -> float:
    from core.persistence.trade_history_json import _close_ts_epoch

    return _close_ts_epoch(row)


def dedupe_reconcile_vs_native(trades: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """
    Drop EXCHANGE_RECONCILE rows superseded by native bot closes.

    Native wins when it shares bybit_order_sell, or same pair+close window with
    larger qty (aggregate bot close vs Bybit partial fill).
    """
    native = [t for t in trades if isinstance(t, dict) and not _is_reconcile_row(t)]
    native_sells = {_bybit_sell(t) for t in native if _bybit_sell(t)}

    native_by_pair_day: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for t in native:
        key = (str(t.get("pair") or ""), _close_day(t))
        native_by_pair_day.setdefault(key, []).append(t)

    kept: list[dict[str, Any]] = list(native)
    removed = 0

    for rec in trades:
        if not isinstance(rec, dict) or not _is_reconcile_row(rec):
            continue
        sell = _bybit_sell(rec)
        if sell and sell in native_sells:
            removed += 1
            continue
        pair = str(rec.get("pair") or "")
        day = _close_day(rec)
        qty = _f(rec.get("quantity"))
        natives = native_by_pair_day.get((pair, day), [])
        # Same-day dust partial when native aggregate exists
        if natives:
            max_native_qty = max(_f(n.get("quantity")) for n in natives)
            if qty > 0 and max_native_qty > 0 and qty < max_native_qty * 0.15:
                removed += 1
                continue
            # Close within 3h of a native row on same pair/day
            rec_ts = _close_ts(rec)
            for n in natives:
                if abs(_close_ts(n) - rec_ts) < 10800 and _f(n.get("quantity")) >= qty * 0.85:
                    removed += 1
                    break
            else:
                kept.append(rec)
                continue
            continue
        # Reconcile-only (no native) — keep for enrichment
        kept.append(rec)

    return kept, removed


def _prefer_native_dedupe_key(trade: dict[str, Any]) -> tuple[int, int, int]:
    """Sort key: prefer native over reconcile, then exit priority, then recency."""
    from core.persistence.trade_history_json import _source_priority

    native_bonus = 1000 if not _is_reconcile_row(trade) else 0
    reason_pri = _source_priority(str(trade.get("exit_reason") or ""))
    tagged_sf = 100 if trade.get("trade_outcome_class") == "system_failure" else 0
    return native_bonus + reason_pri + tagged_sf, int(_close_ts(trade)), -int(_f(trade.get("quantity")) * 1e6)


def dedupe_position_closes(trades: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """One row per position close; native/strategy row beats reconcile duplicate."""
    from core.persistence.trade_history_json import _duplicate_group_key

    groups: dict[str, list[dict[str, Any]]] = {}
    for t in trades:
        if not isinstance(t, dict):
            continue
        groups.setdefault(_duplicate_group_key(t), []).append(t)

    out: list[dict[str, Any]] = []
    removed = 0
    for members in groups.values():
        if len(members) == 1:
            out.append(members[0])
            continue
        winner = max(members, key=_prefer_native_dedupe_key)
        out.append(winner)
        removed += len(members) - 1
    out.sort(key=_close_ts)
    return out, removed


def _recover_from_trades_jsonl(existing_ids: set[str]) -> list[dict[str, Any]]:
    """Restore clean bot closes present in trades.jsonl but missing from JSON books."""
    import json
    import os

    path = os.path.join(
        os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")),
        "data",
        "trades.jsonl",
    )
    if not os.path.isfile(path):
        return []
    from core.persistence.trade_history_json import normalize_exit_reason, pnl_stats_epoch_ts

    epoch = pnl_stats_epoch_ts()
    recovered: list[dict[str, Any]] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict):
                continue
            tid = str(row.get("trade_id") or "")
            pair = str(row.get("pair") or "")
            if not tid or tid in existing_ids:
                continue
            if not pair.endswith("/USDT"):
                continue
            closed_str = str(row.get("closed_at_str") or "")
            opened_ts = _f(row.get("opened_at"))
            if closed_str:
                try:
                    ts = time.mktime(time.strptime(closed_str[:19], "%Y-%m-%d %H:%M:%S"))
                except ValueError:
                    ts = _f(row.get("closed_at"))
            else:
                ts = _f(row.get("closed_at"))
            opened_at = (
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(opened_ts))
                if opened_ts > 0
                else ""
            )
            if epoch > 0 and ts + 1e-6 < epoch:
                continue
            if str(row.get("trade_outcome_class") or "") == "system_failure":
                continue
            recovered.append(
                {
                    "pair": pair,
                    "side": "LONG",
                    "quote": "USDT",
                    "entry_price": _f(row.get("entry_price")),
                    "exit_price": _f(row.get("exit_price")),
                    "quantity": _f(row.get("quantity") or row.get("qty")),
                    "realized_pnl_quote": round(_f(row.get("pnl_quote")), 4),
                    "realized_pnl_pct": round(_f(row.get("pnl_pct")), 4),
                    "exit_reason": normalize_exit_reason(str(row.get("exit_reason") or "")),
                    "exit_reason_raw": str(row.get("exit_reason") or "").strip(),
                    "duration_minutes": _f(row.get("hold_minutes")),
                    "opened_at": opened_at,
                    "closed_at": closed_str or time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)),
                    "trade_id": tid,
                    "source": "LIVE",
                    "live_or_shadow": "live",
                    "strategy": str(row.get("strategy") or "TREND"),
                    "strategy_name": str(row.get("strategy") or "TREND"),
                    "recovered_from_jsonl": True,
                }
            )
            existing_ids.add(tid)
    return recovered


def _merge_scoped_books() -> list[dict[str, Any]]:
    """Recombine active + system-failure archive for idempotent re-separation."""
    from core.persistence.trade_history_json import (
        filter_trades_for_runtime_stats,
        load_system_failure_trade_history,
        load_trade_history_json,
        pnl_stats_epoch_ts,
    )

    active = load_trade_history_json(raw=True)
    sf = load_system_failure_trade_history()
    epoch = pnl_stats_epoch_ts()
    combined = list(active)
    seen_ids: set[str] = {str(t.get("trade_id") or "") for t in active if t.get("trade_id")}
    seen_sells: set[str] = {_bybit_sell(t) for t in active if _bybit_sell(t)}
    for row in sf:
        if not isinstance(row, dict):
            continue
        if epoch > 0 and _close_ts(row) + 1e-6 < epoch:
            continue
        if not str(row.get("pair") or "").endswith("/USDT"):
            continue
        tid = str(row.get("trade_id") or "")
        sell = _bybit_sell(row)
        if tid and tid in seen_ids:
            continue
        if sell and sell in seen_sells:
            continue
        combined.append(row)
        if tid:
            seen_ids.add(tid)
        if sell:
            seen_sells.add(sell)
    recovered = _recover_from_trades_jsonl(seen_ids)
    combined.extend(recovered)
    return combined


def separate_bybit_trade_books(*, apply: bool = True) -> dict[str, Any]:
    """
    Full pipeline: dedupe → enrich → classify → clean active book.

    When ``apply=True``, writes trade_history.json and syncs risk streak.
    """
    from core.execution.exit_failure_classifier import apply_outcome_tags
    from core.persistence.trade_history_json import (
        TRADE_HISTORY_JSON_PATH,
        _atomic_write_trades,
        ensure_trading_history_clean,
        filter_trades_for_runtime_stats,
        filter_trades_for_trading_history,
        load_system_failure_trade_history,
        load_trade_history_json,
        recompute_consecutive_losses,
    )

    raw = _merge_scoped_books()
    archive = load_system_failure_trade_history()
    arch_index = _build_archive_index(archive)

    step1, removed_reconcile = dedupe_reconcile_vs_native(raw)
    step2, removed_dupes = dedupe_position_closes(step1)
    step3, patched_pnl = patch_native_pnl_from_bybit_ledger(step2)

    enriched: list[dict[str, Any]] = []
    enriched_count = 0
    for t in step3:
        row = dict(t)
        match = _lookup_archive(row, arch_index)
        if match:
            row = _enrich_from_archive(row, match)
            enriched_count += 1
        row = _apply_known_peaks(row)
        row = apply_outcome_tags(row)
        enriched.append(row)

    report: dict[str, Any] = {
        "input_trades": len(raw),
        "removed_reconcile_duplicates": removed_reconcile,
        "removed_position_duplicates": removed_dupes,
        "pnl_patched_from_ledger": patched_pnl,
        "archive_enriched": enriched_count,
        "after_dedupe": len(enriched),
    }

    if not apply:
        scoped, _ = filter_trades_for_runtime_stats(enriched)
        clean, sf_excl = filter_trades_for_trading_history(scoped)
        sf_rows = [t for t in scoped if t not in clean]
        report["dry_run"] = True
        report["clean_trades"] = len(clean)
        report["system_failure_trades"] = len(sf_rows)
        report["clean_pnl_usdt"] = round(
            sum(_f(t.get("realized_pnl_quote")) for t in clean), 4
        )
        report["system_failure_pnl_usdt"] = round(
            sum(_f(t.get("realized_pnl_quote")) for t in sf_rows), 4
        )
        report["all_scoped_pnl_usdt"] = round(
            sum(_f(t.get("realized_pnl_quote")) for t in scoped), 4
        )
        return report

    if not _atomic_write_trades(enriched, TRADE_HISTORY_JSON_PATH):
        report["ok"] = False
        report["reason"] = "write_failed"
        return report

    clean_result = ensure_trading_history_clean(force=True)
    report["clean_result"] = clean_result

    # Dedupe forensic archive (same trade_id or bybit sell may appear twice).
    try:
        from core.persistence.trade_history_json import (
            _system_failure_history_path,
            load_system_failure_trade_history,
        )
        import json
        import os

        sf_rows = load_system_failure_trade_history()
        deduped: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in sorted(
            sf_rows,
            key=lambda r: (
                0 if str(r.get("trade_outcome_class") or "") == "system_failure" else 1,
                0 if not str(r.get("trade_id") or "").startswith(("bybit_", "recv_")) else 1,
            ),
        ):
            if not isinstance(row, dict):
                continue
            pair = str(row.get("pair") or "")
            day = _close_day(row)
            tid = str(row.get("trade_id") or "")
            sell = _bybit_sell(row)
            key = tid or sell or f"{pair}|{day}|{_f(row.get('quantity'))}"
            if key in seen:
                continue
            # Drop reconcile OPN if bot-native OPN same day already kept
            dup_key = f"{pair}|{day}"
            if any(k.startswith(dup_key) for k in seen) and key.startswith("bybit_"):
                continue
            seen.add(key)
            if pair and day:
                seen.add(f"{pair}|{day}")
            deduped.append(row)
        if len(deduped) < len(sf_rows):
            p = _system_failure_history_path()
            payload = {
                "schema_version": 1,
                "archive_kind": "system_failure",
                "updated_at": time.time(),
                "note": "Exit/monitor infrastructure failures — excluded from trading history.",
                "trades": deduped,
            }
            with open(p + ".tmp", "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
            os.replace(p + ".tmp", p)
            report["archive_deduped"] = len(sf_rows) - len(deduped)
    except Exception as e:
        report["archive_dedupe_error"] = str(e)

    final = load_trade_history_json(TRADE_HISTORY_JSON_PATH, raw=True)
    scoped, _ = filter_trades_for_runtime_stats(final)
    clean, sf_excl = filter_trades_for_trading_history(scoped)
    sf_rows = [t for t in scoped if t not in clean]

    report["ok"] = True
    report["active_trades"] = len(clean)
    report["system_failure_excluded"] = sf_excl
    report["clean_pnl_usdt"] = round(sum(_f(t.get("realized_pnl_quote")) for t in clean), 4)
    report["system_failure_pnl_usdt"] = round(
        sum(_f(t.get("realized_pnl_quote")) for t in sf_rows), 4
    )
    report["all_scoped_pnl_usdt"] = round(sum(_f(t.get("realized_pnl_quote")) for t in scoped), 4)

    try:
        from core.risk.risk import RiskManager

        risk = RiskManager()
        risk.sync_streak_from_trade_history()
        report["risk_consecutive_losses"] = risk.state.consecutive_losses
    except Exception as e:
        report["risk_sync_error"] = str(e)

    log.warning(
        "[TRADE_BOOK_SEPARATION] active=%s sf_pnl=%.4f clean_pnl=%.4f removed=%s+%s",
        report.get("active_trades"),
        report.get("system_failure_pnl_usdt"),
        report.get("clean_pnl_usdt"),
        removed_reconcile,
        removed_dupes,
    )
    return report
