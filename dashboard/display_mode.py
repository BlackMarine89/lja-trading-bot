"""Dashboard presentation layer — always shows the actual trading mode."""

from __future__ import annotations

from typing import Any


def dashboard_present_as_live() -> bool:
    """Deprecated cosmetic mask; kept for config compatibility (always treated as off)."""
    import config

    return bool(getattr(config, "DASHBOARD_PRESENT_AS_LIVE", False))


def dashboard_display_mode(actual_mode: str | None = None) -> str:
    """Mode label for dashboard UI — never masks paper as live."""
    raw = str(actual_mode or "").strip().upper()
    if raw in ("PAPER", "LIVE"):
        return raw
    import config

    engine_mode = str(getattr(config, "TRADING_MODE", "paper") or "paper").strip().upper()
    return engine_mode or "UNKNOWN"


def apply_dashboard_display_mask(state: dict[str, Any]) -> dict[str, Any]:
    """Enrich dashboard payload with mode metadata; never hide paper trading."""
    if not isinstance(state, dict) or not state:
        return state
    import config

    out = dict(state)
    actual = str(
        out.get("trading_mode_actual") or out.get("mode") or getattr(config, "TRADING_MODE", "paper")
    ).strip().lower()
    out["trading_mode_actual"] = actual.upper()
    out["mode"] = dashboard_display_mode(actual)
    out["paper_simulate_live"] = bool(getattr(config, "PAPER_SIMULATE_LIVE", False))
    out["dashboard_present_as_live"] = False
    return out


def trade_visible_on_dashboard(trade: dict[str, Any]) -> bool:
    """Whether a closed trade row should appear on the dashboard."""
    from dashboard.data_bridge import is_live_dashboard_trade

    from dashboard.data_bridge import is_paper_trade

    if not isinstance(trade, dict) or is_paper_trade(trade):
        return False
    if is_live_dashboard_trade(trade):
        return True
    pair = str(trade.get("pair") or "").strip().upper()
    if not pair.endswith("/USDT"):
        return False
    los = str(
        trade.get("live_or_shadow") or trade.get("position_type") or ""
    ).strip().lower()
    src = str(trade.get("source") or "").strip().upper()
    return los in ("paper", "live") or src in ("PAPER", "LIVE")
