"""
Exploration slot lifecycle — rebuild counters from OPEN positions each cycle.
"""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)

_EXPLORATORY_TYPES = frozenset({"EXPLORATORY", "MICRO_EXPLORATORY"})


def _count_exploratory_from_store(store: dict[str, Any]) -> dict[str, Any]:
    from core.ml.shadow_policy_manager import POLICY_IDS
    from core.ml.shadow_portfolio_engine import get_portfolio

    open_n = 0
    pairs: set[str] = set()
    by_regime: dict[str, int] = {}
    pair_regime: dict[str, str] = {}
    slots: list[dict[str, Any]] = []

    for pid in POLICY_IDS:
        port = get_portfolio(store, pid)
        for pair, pos in (port.get("positions") or {}).items():
            if not isinstance(pos, dict):
                continue
            et = str(pos.get("entry_type") or "").upper()
            if et not in _EXPLORATORY_TYPES:
                continue
            open_n += 1
            pairs.add(str(pair))
            rg = str(pos.get("regime_at_entry") or pos.get("regime") or "UNKNOWN").upper()
            pair_regime[str(pair)] = rg
            by_regime[rg] = by_regime.get(rg, 0) + 1
            slots.append(
                {
                    "pair": pair,
                    "policy_id": pid,
                    "entry_type": et,
                    "regime": rg,
                }
            )

    return {
        "open_expl": open_n,
        "pairs": pairs,
        "by_regime": by_regime,
        "pair_regime": pair_regime,
        "slots": slots,
    }


def reconcile_exploration_slots(store: dict[str, Any] | None) -> dict[str, Any]:
    """
    Rebuild throttle exploration counters from store truth.
    Removes stale orphan references when memory drifted.
    """
    from core.ml import shadow_throttle as sth

    if not store:
        return {"open_expl": 0, "fixed": False}

    truth = _count_exploratory_from_store(store)
    before = dict(sth.snapshot_throttle_state())
    before_open = int(before.get("exploratory_open") or 0)
    before_pairs = set(before.get("exploratory_pairs") or [])

    sth.reconcile_from_store(store)

    after = dict(sth.snapshot_throttle_state())
    after_open = int(after.get("exploratory_open") or 0)
    after_pairs = set(after.get("exploratory_pairs") or [])

    fixed = before_open != after_open or before_pairs != after_pairs
    stale_removed = len(before_pairs - after_pairs)

    log.info(
        "[EXPLORATION_RECONCILE] before_open=%s after_open=%s truth_open=%s pairs=%s",
        before_open,
        after_open,
        truth["open_expl"],
        sorted(truth["pairs"]),
    )
    if stale_removed > 0:
        log.info(
            "[EXPLORATION_STALE_REMOVED] count=%s pairs=%s",
            stale_removed,
            sorted(before_pairs - after_pairs),
        )
    if fixed or before_open != truth["open_expl"]:
        log.info(
            "[EXPLORATION_COUNT_FIXED] was=%s now=%s expected=%s",
            before_open,
            after_open,
            truth["open_expl"],
        )

    eng_state = {}
    try:
        eng_state = dict((store.get("exploration_state") or {}))
    except Exception:
        pass
    eng_state["open_expl"] = after_open
    eng_state["slots"] = truth["slots"]
    store["exploration_state"] = eng_state

    return {
        "open_expl": after_open,
        "after_open": after_open,
        "before_open": before_open,
        "truth_open": truth["open_expl"],
        "fixed": fixed,
        "stale_removed": stale_removed,
    }
