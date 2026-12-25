"""
Position reconciliation — exchange vs internal state before trading enabled.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import config
from core.ops.data_governance import stamp_payload
from core.ops.paths_layout import DIR_DATA, repo_root
from core.ops.structured_logging import log_event

log = logging.getLogger(__name__)

LIVE_POSITIONS_PATH = DIR_DATA / "live_positions.json"


@dataclass
class ReconciliationIssue:
    severity: str  # low | medium | high
    code: str
    detail: str


@dataclass
class ReconciliationReport:
    ok: bool
    severity: str = "low"
    issues: list[ReconciliationIssue] = field(default_factory=list)
    live_file_count: int = 0
    engine_count: int = 0
    pending_orders: int = 0

    def to_dict(self) -> dict[str, Any]:
        return stamp_payload(
            {
                "ok": self.ok,
                "severity": self.severity,
                "issues": [
                    {"severity": i.severity, "code": i.code, "detail": i.detail}
                    for i in self.issues
                ],
                "live_file_count": self.live_file_count,
                "engine_count": self.engine_count,
                "pending_orders": self.pending_orders,
                "ts": time.time(),
            }
        )


def _load_live_file() -> list[dict[str, Any]]:
    if not LIVE_POSITIONS_PATH.is_file():
        return []
    try:
        with open(LIVE_POSITIONS_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, list):
            return [p for p in raw if isinstance(p, dict)]
        if isinstance(raw, dict) and isinstance(raw.get("positions"), list):
            return [p for p in raw["positions"] if isinstance(p, dict)]
    except (OSError, json.JSONDecodeError):
        pass
    return []


def _load_book_file_for_mode() -> list[dict[str, Any]]:
    """Persisted position book for reconciliation — paper vs live file."""
    mode = str(getattr(config, "TRADING_MODE", "paper") or "paper").strip().lower()
    if mode == "paper":
        try:
            from core.persistence.live_positions_persistence import load_paper_positions_json

            return load_paper_positions_json()
        except Exception:
            log.debug("[RECONCILE] paper positions load failed", exc_info=True)
            return []
    return _load_live_file()


def _merge_position_objects(positions: list[Any]) -> Any:
    """Merge same-pair in-memory positions (qty-weighted entry)."""
    if not positions:
        return None
    if len(positions) == 1:
        return positions[0]

    def _qty(p: Any) -> float:
        return float(getattr(p, "real_qty", 0) or getattr(p, "qty", 0) or 0)

    total_qty = sum(_qty(p) for p in positions)
    if total_qty <= 0:
        return positions[0]
    w_entry = sum(float(getattr(p, "entry_price", 0) or 0) * _qty(p) for p in positions) / total_qty
    base = min(positions, key=lambda p: float(getattr(p, "opened_at", 0) or 0))
    base.qty = total_qty
    base.real_qty = total_qty
    base.entry_price = w_entry
    if hasattr(base, "avg_entry"):
        base.avg_entry = w_entry
    return base


def dedupe_engine_open_positions(engine: Any) -> list[str]:
    """Collapse duplicate pair rows in engine.open_positions."""
    try:
        from execution import _unwrap_position
    except Exception:
        _unwrap_position = lambda x: x  # type: ignore

    from collections import defaultdict

    by_pair: dict[str, list[Any]] = defaultdict(list)
    for raw in list(getattr(engine, "open_positions", []) or []):
        pos = _unwrap_position(raw) or raw
        pair = str(getattr(pos, "pair", "") or "").strip()
        qty = float(getattr(pos, "real_qty", 0) or getattr(pos, "qty", 0) or 0)
        if pair and qty > 0:
            by_pair[pair].append(pos)

    merged_notes: list[str] = []
    rebuilt: list[Any] = []
    for pair in sorted(by_pair.keys()):
        group = by_pair[pair]
        if len(group) > 1:
            merged_notes.append(f"{pair} x{len(group)}")
            rebuilt.append(_merge_position_objects(group))
        else:
            rebuilt.append(group[0])
    engine.open_positions = rebuilt
    return merged_notes


def repair_paper_position_duplicates(engine: Any) -> dict[str, Any]:
    """
    Merge duplicate same-pair rows in paper book + engine memory.

    Idempotent — safe to call each cycle while trading is paused.
    """
    mode = str(getattr(config, "TRADING_MODE", "paper") or "paper").strip().lower()
    if mode != "paper":
        return {"repaired": False, "reason": "not_paper"}

    from core.persistence.live_positions_persistence import (
        PAPER_POSITIONS_FILE,
        atomic_write_paper_positions,
        merge_duplicate_position_records,
        normalize_position_record,
        persist_paper_positions_from_engine,
    )

    raw_file: list[dict] = []
    try:
        if Path(PAPER_POSITIONS_FILE).is_file():
            loaded = json.loads(Path(PAPER_POSITIONS_FILE).read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                raw_file = [
                    normalize_position_record(r) for r in loaded if isinstance(r, dict)
                ]
    except Exception:
        log.debug("[PAPER RECONCILE] raw paper file read failed", exc_info=True)

    merged_file, file_notes = merge_duplicate_position_records(raw_file)
    engine_notes = dedupe_engine_open_positions(engine)
    notes = sorted(set(file_notes + engine_notes))

    if not notes:
        return {"repaired": False, "merged": []}

    ok = atomic_write_paper_positions(merged_file, log_tag="[PAPER RECONCILE]")
    if not ok:
        persist_paper_positions_from_engine(
            getattr(engine, "open_positions", []) or [],
            log_tag="[PAPER RECONCILE]",
        )
    log.warning("[PAPER RECONCILE] merged duplicate positions: %s", ", ".join(notes))
    return {"repaired": True, "merged": notes, "file_rows": len(merged_file)}


def run_position_reconciliation(
    engine: Any,
    *,
    exchange_balances: dict[str, Any] | None = None,
) -> ReconciliationReport:
    """
    Compare persisted live positions, engine memory, and optional exchange balances.
    """
    report = ReconciliationReport(ok=True)
    file_positions = _load_book_file_for_mode()
    try:
        from execution import _unwrap_position
    except Exception:
        _unwrap_position = lambda x: x  # type: ignore
    engine_positions = []
    for raw in getattr(engine, "open_positions", []) or []:
        p = _unwrap_position(raw) or raw
        if p is not None:
            engine_positions.append(p)

    file_pairs = {
        str(p.get("pair") or ""): p
        for p in file_positions
        if float(p.get("real_qty") or p.get("qty") or 0) > 0
    }
    engine_pairs = {str(getattr(p, "pair", "")): p for p in engine_positions}

    report.live_file_count = len(file_pairs)
    report.engine_count = len(engine_pairs)
    report.pending_orders = sum(1 for p in file_positions if p.get("pending"))

    for pair, fp in file_pairs.items():
        if pair not in engine_pairs:
            report.issues.append(
                ReconciliationIssue(
                    "medium",
                    "orphan_in_file",
                    f"{pair} in persisted book but not in engine",
                )
            )

    for pair in engine_pairs:
        if pair not in file_pairs:
            report.issues.append(
                ReconciliationIssue(
                    "medium",
                    "ghost_in_engine",
                    f"{pair} in engine but missing from persisted book",
                )
            )

    if report.pending_orders > 0:
        report.issues.append(
            ReconciliationIssue(
                "high",
                "pending_orders",
                f"{report.pending_orders} pending order(s)",
            )
        )

    dup_pairs: dict[str, int] = {}
    for p in file_positions:
        pr = str(p.get("pair") or "")
        dup_pairs[pr] = dup_pairs.get(pr, 0) + 1
    for pr, n in dup_pairs.items():
        if n > 1:
            report.issues.append(
                ReconciliationIssue("high", "duplicate_tracked", f"{pr} x{n}")
            )

    if exchange_balances and isinstance(exchange_balances, dict):
        crypto = exchange_balances.get("crypto") or exchange_balances
        if isinstance(crypto, dict) and file_pairs and not crypto:
            report.issues.append(
                ReconciliationIssue(
                    "medium",
                    "exchange_empty_but_file_open",
                    "file has positions, exchange crypto empty",
                )
            )

    high = [i for i in report.issues if i.severity == "high"]
    med = [i for i in report.issues if i.severity == "medium"]
    if high:
        report.ok = False
        report.severity = "high"
    elif med:
        report.severity = "medium"
        if len(med) >= 3:
            report.ok = False

    log_event(
        "reconciliation",
        "position_reconcile",
        f"ok={report.ok} severity={report.severity}",
        file=len(file_pairs),
        engine=len(engine_pairs),
    )
    if not report.ok:
        log.warning(
            "[RECONCILE] FAILED severity=%s issues=%s",
            report.severity,
            [i.code for i in report.issues],
        )
    return report


def try_release_paper_trading_gate(engine: Any) -> bool:
    """
    Re-run book reconciliation in paper mode and open the trading gate when clean.

    Clears reconciliation safe mode and re-enables entries without a full restart
    when the only blocker was live-vs-paper book mismatch at boot.
    """
    mode = str(getattr(config, "TRADING_MODE", "paper") or "paper").strip().lower()
    if mode != "paper":
        return False

    repair_paper_position_duplicates(engine)
    report = run_position_reconciliation(engine)
    if not report.ok:
        return False

    reasons = [str(x) for x in (getattr(engine, "_safe_mode_reasons", None) or [])]
    if reasons and any("reconciliation" not in r.lower() for r in reasons):
        return False

    from core.ops.safe_mode import SafeModeReason, get_safe_mode

    sm = get_safe_mode()
    sm.clear(SafeModeReason.RECONCILIATION_FAILURE)
    if sm.active:
        sm.clear()
    sm.apply_to_engine(engine)
    if sm.active:
        return False

    setattr(engine, "_trading_eligible_after_warmup", True)
    setattr(engine, "_trading_enabled", True)
    log.warning(
        "[PAPER GATE] trading OPEN — reconciliation ok file=%s engine=%s",
        report.live_file_count,
        report.engine_count,
    )
    return True
