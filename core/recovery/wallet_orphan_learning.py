"""
Wallet orphan adoption — persist system-failure lessons for desync recovery.
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_LESSONS_PATH = os.path.join(_REPO, "data", "ml", "wallet_orphan_lessons.jsonl")


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def _append_jsonl(path: str, row: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def ingest_wallet_orphan_adoption(
    *,
    pair: str,
    qty: float,
    entry_price: float,
    notional_quote: float,
    recovery_source: str = "startup_wallet_orphan_adoption",
    entry_inference: str = "",
    recovery_confidence: float = 0.0,
) -> dict[str, Any]:
    """
    Record a wallet-desync orphan adoption as a system lesson (pre-exit).
    """
    if not bool(getattr(config, "WALLET_ORPHAN_LEARNING_ENABLED", True)):
        return {}
    now = time.time()
    lesson = {
        "lesson_id": uuid.uuid4().hex[:12],
        "ts": now,
        "ts_str": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
        "kind": "wallet_desync_orphan_adoption",
        "pair": str(pair or "").strip(),
        "qty": round(_f(qty), 8),
        "entry_price": round(_f(entry_price), 8),
        "notional_quote": round(_f(notional_quote), 2),
        "recovery_source": recovery_source,
        "entry_inference": entry_inference,
        "recovery_confidence": round(_f(recovery_confidence), 3),
        "system_failure_reason": "wallet_desync_orphan",
        "loss_drivers": [
            "wallet_desync",
            "buy_storm_or_partial_exit",
            "untracked_exchange_balance",
        ],
        "pattern_key": f"wallet_desync|pair|{pair}",
        "action": "adopted_for_managed_exit",
        "counts_toward_strategy_learning": True,
    }
    try:
        _append_jsonl(_LESSONS_PATH, lesson)
    except Exception:
        log.debug("[WALLET_ORPHAN_LEARN] jsonl write failed", exc_info=True)

    try:
        from core.ml import trade_lesson_shared as tls

        pb_path = os.path.join(_REPO, "data", "ml", "lose_playbook.json")
        pb = {}
        if os.path.isfile(pb_path):
            with open(pb_path, encoding="utf-8") as fh:
                pb = json.load(fh)
        if not isinstance(pb, dict):
            pb = {}
        pb.setdefault("version", 1)
        pb.setdefault("patterns", {})
        patterns = pb["patterns"]
        if not isinstance(patterns, dict):
            patterns = {}
            pb["patterns"] = patterns
        key = lesson["pattern_key"]
        bucket = patterns.get(key) if isinstance(patterns.get(key), dict) else {}
        bucket["wallet_desync_adoptions"] = int(bucket.get("wallet_desync_adoptions") or 0) + 1
        bucket["last_notional_quote"] = lesson["notional_quote"]
        bucket["last_pair"] = lesson["pair"]
        bucket["updated_at"] = now
        patterns[key] = bucket
        pb["updated_at"] = now
        pb["lesson_count"] = int(pb.get("lesson_count") or 0) + 1
        tls.atomic_write_json(pb_path, pb)
    except Exception:
        log.debug("[WALLET_ORPHAN_LEARN] playbook update failed", exc_info=True)

    log.warning(
        "[WALLET_ORPHAN_LEARN] pair=%s notional=%.2f qty=%.4f inference=%s — "
        "adopted for managed exit",
        pair,
        notional_quote,
        qty,
        entry_inference or "-",
    )
    return lesson


def ingest_adoption_batch(adopted_rows: list[dict[str, Any]]) -> int:
    n = 0
    for row in adopted_rows or []:
        if not isinstance(row, dict):
            continue
        pair = str(row.get("pair") or "").strip()
        if not pair:
            continue
        qty = _f(row.get("qty") or row.get("real_qty"))
        entry = _f(row.get("entry_price") or row.get("avg_entry"))
        px = entry
        if px <= 0:
            try:
                import data as d

                t = d.fetch_ticker(pair)
                px = _f(t.get("last") or t.get("bid"))
            except Exception:
                px = 0.0
        notional = qty * px if px > 0 else 0.0
        ingest_wallet_orphan_adoption(
            pair=pair,
            qty=qty,
            entry_price=entry or px,
            notional_quote=notional,
            recovery_source=str(row.get("recovery_source") or "startup_wallet_orphan_adoption"),
            entry_inference=str(row.get("entry_inference") or ""),
            recovery_confidence=_f(row.get("recovery_confidence")),
        )
        n += 1
    return n
