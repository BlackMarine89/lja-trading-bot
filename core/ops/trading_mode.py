"""Trading mode helpers — paper-as-live simulation for edge discovery."""

from __future__ import annotations

from typing import Any

import config


def paper_simulates_live() -> bool:
    return bool(getattr(config, "PAPER_SIMULATE_LIVE", False))


def is_live_trading() -> bool:
    return (
        str(getattr(config, "TRADING_MODE", "paper") or "paper").strip().lower()
        == "live"
    )


def strategy_gates_active(engine=None) -> bool:
    """Live entry/scoring/sizing gates — also when PAPER_SIMULATE_LIVE."""
    if is_live_trading():
        return True
    if not paper_simulates_live():
        return False
    if engine is None:
        return True
    return getattr(engine, "mode", "paper") == "paper"


def wallet_gates_active() -> bool:
    """Exchange wallet sync, orphan adoption — real live only."""
    return is_live_trading()


def executes_on_exchange(engine=None) -> bool:
    """Place real orders on the exchange."""
    if not is_live_trading():
        return False
    if engine is None:
        return True
    return getattr(engine, "mode", "live") == "live"


def risk_counts_position_type(position_type: str) -> bool:
    """Whether risk manager counts this position toward live slot limits."""
    if position_type == "live":
        return True
    return position_type == "paper" and paper_simulates_live()


def paper_presents_as_live() -> bool:
    """Paper trades/positions presented and recorded like live (recovery book)."""
    return paper_simulates_live()


def paper_trade_history_labels() -> tuple[str, str]:
    """(live_or_shadow, source) for trade_history.json when paper-as-live."""
    if paper_presents_as_live():
        return "live", "LIVE"
    return "paper", "PAPER"


def count_book_positions(engine: Any) -> int:
    """Open positions that consume the live/paper-as-live slot book."""
    try:
        from execution import _unwrap_position
    except Exception:
        _unwrap_position = lambda x: x  # type: ignore
    n = 0
    for raw in getattr(engine, "open_positions", []) or []:
        p = _unwrap_position(raw) or raw
        if p is None:
            continue
        pt = str(getattr(p, "position_type", "live") or "live").lower()
        if risk_counts_position_type(pt):
            n += 1
    return n


def live_learning_active(position_type: str) -> bool:
    """Phase-1 counters, quarantine streaks, recovery persistence."""
    return risk_counts_position_type(position_type)
