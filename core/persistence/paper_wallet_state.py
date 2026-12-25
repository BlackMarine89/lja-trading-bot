"""Persist paper engine cash balance across restarts."""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_STATE_PATH = os.path.join(_REPO, "data", "paper_wallet_state.json")


def _read_json(path: str) -> dict[str, Any]:
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def load_paper_wallet_state() -> dict[str, Any]:
    return _read_json(_STATE_PATH)


def modal_awal_paper() -> float:
    """Modal awal simulasi: yang tercatat saat dompet dibuat, atau setelan config bila belum ada."""
    try:
        v = float(load_paper_wallet_state().get("starting_balance") or 0.0)
        if v > 0:
            return v
    except (TypeError, ValueError):
        pass
    return float(getattr(config, "PAPER_STARTING_BALANCE_QUOTE", 0) or 0.0)


def save_paper_wallet_state(
    *,
    cash_quote: float,
    realized_pnl: float = 0.0,
    starting_balance: float | None = None,
) -> None:
    os.makedirs(os.path.dirname(_STATE_PATH) or ".", exist_ok=True)
    payload = {
        "cash_quote": round(float(cash_quote or 0.0), 4),
        "realized_pnl": round(float(realized_pnl or 0.0), 4),
        "starting_balance": round(
            float(
                starting_balance
                if starting_balance is not None
                else modal_awal_paper()
            ),
            4,
        ),
        "updated_at": time.time(),
    }
    tmp = _STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp, _STATE_PATH)


def restore_paper_engine_balance(engine: Any) -> float:
    """
    Set engine._balance (and _paper_pnl) from disk or derive from starting capital
  minus open position cost basis.
    """
    state = load_paper_wallet_state()
    if state.get("cash_quote") is not None:
        cash = float(state.get("cash_quote") or 0.0)
        pnl = float(state.get("realized_pnl") or 0.0)
        setattr(engine, "_balance", cash)
        setattr(engine, "_paper_pnl", pnl)
        log.warning(
            "[PAPER WALLET] restored cash=%.2f realized_pnl=%+.2f",
            cash,
            pnl,
        )
        return cash

    starting = float(getattr(config, "PAPER_STARTING_BALANCE_QUOTE", 0) or 0.0)
    deployed = 0.0
    try:
        from execution import _unwrap_position
    except Exception:
        _unwrap_position = lambda x: x  # type: ignore
    for raw in getattr(engine, "open_positions", []) or []:
        p = _unwrap_position(raw) or raw
        if p is None:
            continue
        ep = float(getattr(p, "entry_price", 0) or 0)
        qty = float(getattr(p, "qty", 0) or 0)
        deployed += ep * qty
    cash = max(0.0, starting - deployed)
    setattr(engine, "_balance", cash)
    setattr(engine, "_paper_pnl", 0.0)
    save_paper_wallet_state(cash_quote=cash, realized_pnl=0.0, starting_balance=starting)
    log.warning(
        "[PAPER WALLET] seeded cash=%.2f (starting=%.2f deployed=%.2f)",
        cash,
        starting,
        deployed,
    )
    return cash


def persist_paper_engine_balance(engine: Any) -> None:
    save_paper_wallet_state(
        cash_quote=float(getattr(engine, "_balance", 0) or 0.0),
        realized_pnl=float(getattr(engine, "_paper_pnl", 0) or 0.0),
    )


def _open_mtm_from_paper_positions(path: str | None = None) -> tuple[float, float]:
    """Return (open_market_value, cost_basis) from persisted paper positions file."""
    ppath = path or os.path.join(_REPO, "data", "paper_positions.json")
    if not os.path.isfile(ppath):
        return 0.0, 0.0
    try:
        with open(ppath, encoding="utf-8") as f:
            rows = json.load(f)
    except (OSError, json.JSONDecodeError):
        return 0.0, 0.0
    if not isinstance(rows, list):
        return 0.0, 0.0

    open_val = 0.0
    cost = 0.0
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        qty = float(raw.get("qty") or raw.get("real_qty") or 0)
        entry = float(raw.get("entry_price") or raw.get("avg_entry") or 0)
        if qty <= 0:
            continue
        cost += qty * entry if entry > 0 else 0.0
        pair = str(raw.get("pair") or "")
        current = entry
        if pair:
            try:
                import data as d

                tick = d.fetch_ticker(pair)
                current = float(tick.get("last") or tick.get("bid") or 0) or entry
            except Exception:
                current = entry
        if str(raw.get("direction") or "long").strip().lower() == "short" and entry > 0:
            open_val += qty * (2.0 * entry - current)                  # short: margin + pnl belum terealisasi
        else:
            open_val += qty * current
    return round(open_val, 4), round(cost, 4)


def reset_paper_equity_baseline(
    *,
    target_equity: float | None = None,
    target_realized_pnl: float = 0.0,
    paper_positions_path: str | None = None,
) -> dict[str, Any]:
    """
    Reset paper wallet monitoring baseline without modifying trade history.

    Sets realized PnL counter to ``target_realized_pnl`` (default 0) and adjusts
    cash so total equity (cash + open MTM) equals ``target_equity`` (default
    PAPER_STARTING_BALANCE_QUOTE or 20_000 USDT).
    """
    target_eq = float(
        target_equity
        if target_equity is not None
        else getattr(config, "PAPER_STARTING_BALANCE_QUOTE", 20_000) or 20_000
    )
    open_mtm, cost_basis = _open_mtm_from_paper_positions(paper_positions_path)
    cash = round(max(0.0, target_eq - open_mtm), 4)
    payload = {
        "cash_quote": cash,
        "realized_pnl": round(float(target_realized_pnl or 0.0), 4),
        "starting_balance": round(target_eq, 4),
        "updated_at": time.time(),
        "baseline_reset_at": time.time(),
        "baseline_reset_note": (
            f"Monitoring baseline reset: equity={target_eq:.2f} USDT, "
            f"realized_pnl={float(target_realized_pnl or 0.0):+.2f}, "
            f"open_mtm={open_mtm:.2f}, open_cost={cost_basis:.2f}"
        ),
    }
    os.makedirs(os.path.dirname(_STATE_PATH) or ".", exist_ok=True)
    tmp = _STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp, _STATE_PATH)
    log.warning(
        "[PAPER WALLET] baseline reset equity=%.2f cash=%.2f realized_pnl=%+.2f open_mtm=%.2f",
        target_eq,
        cash,
        float(target_realized_pnl or 0.0),
        open_mtm,
    )
    return {
        "target_equity": target_eq,
        "cash_quote": cash,
        "realized_pnl": float(target_realized_pnl or 0.0),
        "open_mtm": open_mtm,
        "open_cost_basis": cost_basis,
        "state_path": _STATE_PATH,
    }
