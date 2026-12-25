"""Edge longevity monitor — pure analytics tests."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from core.analytics.edge_longevity_monitor import (
    _normalize_trade_row,
    build_edge_longevity_view,
    compute_alarms,
    consecutive_stop_losses,
    load_trades,
    rolling_windows,
    trade_metrics,
)


def _trade(
    *,
    pair: str,
    result: str,
    pnl_pct: float,
    pnl_quote: float,
    closed_at: float,
    exit_reason: str = "PROFIT LOCK",
    btc_bias: str = "bullish",
    learning: bool = True,
) -> dict:
    return {
        "pair": pair,
        "strategy": "CONSENSUS_CONT",
        "result": result,
        "pnl_pct": pnl_pct,
        "pnl_quote": pnl_quote,
        "closed_at": closed_at,
        "closed_at_str": datetime.fromtimestamp(closed_at).strftime("%Y-%m-%d %H:%M:%S"),
        "exit_reason": exit_reason,
        "btc_bias": btc_bias,
        "regime": "TRENDING_VOLATILE",
        "counts_toward_strategy_learning": learning,
        "trade_outcome_class": "clean" if learning else "system_failure",
    }


def test_trade_metrics_empty():
    m = trade_metrics([])
    assert m["n"] == 0
    assert m["wr"] == 0.0


def test_rolling_windows_requires_min_sample():
    base = 1_780_800_000.0
    trades = [
        _trade(pair="A", result="win", pnl_pct=1.0, pnl_quote=1.0, closed_at=base + i * 60)
        for i in range(10)
    ]
    assert rolling_windows(trades, window=25) == []


def test_consecutive_stop_losses():
    base = 1_780_800_000.0
    trades = [
        _trade(pair="A", result="win", pnl_pct=1.0, pnl_quote=1.0, closed_at=base),
        _trade(
            pair="B",
            result="loss",
            pnl_pct=-3.0,
            pnl_quote=-1.0,
            closed_at=base + 60,
            exit_reason="STOP LOSS",
        ),
        _trade(
            pair="C",
            result="loss",
            pnl_pct=-3.0,
            pnl_quote=-1.0,
            closed_at=base + 120,
            exit_reason="STOP LOSS",
        ),
    ]
    assert consecutive_stop_losses(trades) == 2


def test_compute_alarms_critical_on_low_wr(tmp_path: Path):
    base = 1_780_800_000.0
    trades = []
    for i in range(25):
        trades.append(
            _trade(
                pair=f"P{i}",
                result="loss" if i < 10 else "win",
                pnl_pct=-1.0 if i < 10 else 0.5,
                pnl_quote=-1.0 if i < 10 else 0.2,
                closed_at=base + i * 60,
                exit_reason="STOP LOSS" if i < 10 else "PROFIT LOCK",
            )
        )
    alarms = compute_alarms(trades, window=25)
    codes = {a["code"] for a in alarms}
    assert "rolling_wr_low" in codes


def test_normalize_derives_pnl_from_prices():
    row = _normalize_trade_row(
        {
            "pair": "VVV/USDT",
            "strategy": "CONSENSUS_CONT",
            "realized_pnl_pct": -3.02,
            "entry_price": 18.274,
            "exit_price": 17.722,
            "quantity": 0.5,
            "closed_at": "2026-06-10 08:00:00",
            "exit_reason": "STOP_LOSS",
            "live_or_shadow": "live",
        }
    )
    assert row is not None
    assert row["result"] == "loss"
    assert row["pnl_quote"] < 0


def test_normalize_trade_history_row():
    row = _normalize_trade_row(
        {
            "pair": "NEAR/USDT",
            "strategy": "TREND",
            "realized_pnl_quote": 0.42,
            "realized_pnl_pct": 1.2,
            "closed_at": "2026-06-10 08:00:00",
            "exit_reason": "TRAILING_STOP",
            "live_or_shadow": "live",
            "source": "LIVE",
        }
    )
    assert row is not None
    assert row["result"] == "win"
    assert row["pnl_quote"] == 0.42
    assert row["strategy"] == "TREND"


def test_load_trades_full_scope_from_history(tmp_path: Path):
    path = tmp_path / "trade_history.json"
    rows = [
        {
            "pair": "NEAR/USDT",
            "strategy": "CONSENSUS_CONT",
            "realized_pnl_quote": 0.5,
            "realized_pnl_pct": 1.0,
            "closed_at": "2026-06-10 08:00:00",
            "exit_reason": "TAKE_PROFIT",
            "live_or_shadow": "live",
            "source": "LIVE",
            "counts_toward_strategy_learning": True,
            "trade_outcome_class": "clean",
        },
        {
            "pair": "ETH/USDT",
            "strategy": "TREND",
            "realized_pnl_quote": 0.3,
            "realized_pnl_pct": 0.8,
            "closed_at": "2026-06-10 09:00:00",
            "exit_reason": "TRAILING_STOP",
            "live_or_shadow": "live",
            "source": "LIVE",
            "counts_toward_strategy_learning": True,
            "trade_outcome_class": "clean",
        },
        {
            "pair": "BAD/USDT",
            "strategy": "EXCHANGE_RECOVERY",
            "realized_pnl_quote": -99.0,
            "realized_pnl_pct": -50.0,
            "closed_at": "2026-06-10 10:00:00",
            "exit_reason": "MANUAL_OVERRIDE",
            "live_or_shadow": "live",
            "source": "LIVE",
            "counts_toward_strategy_learning": False,
            "trade_outcome_class": "system_failure",
        },
    ]
    path.write_text(json.dumps(rows), encoding="utf-8")

    full = load_trades(scope="full_trade", learning_only=True, history_path=path, live_only=False)
    assert len(full) == 2
    strategies = {t["strategy"] for t in full}
    assert strategies == {"CONSENSUS_CONT", "TREND"}

    cons = load_trades(scope="consensus", learning_only=True, history_path=path, live_only=False)
    assert len(cons) == 1
    assert cons[0]["pair"] == "NEAR/USDT"


def test_load_trades_from_jsonl(tmp_path: Path):
    path = tmp_path / "trades.jsonl"
    rows = [
        _trade(pair="ETH/USDT", result="win", pnl_pct=1.0, pnl_quote=1.0, closed_at=1_780_900_000.0),
        _trade(
            pair="BAD/USDT",
            result="loss",
            pnl_pct=-1.0,
            pnl_quote=-1.0,
            closed_at=1_780_900_100.0,
            learning=False,
        ),
    ]
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")

    loaded = load_trades(
        scope="consensus",
        learning_only=True,
        trades_path=path,
        history_path=tmp_path / "missing_history.json",
        live_only=False,
    )
    assert len(loaded) == 1
    assert loaded[0]["pair"] == "ETH/USDT"


def test_build_edge_longevity_view_imports():
    view = build_edge_longevity_view(scope="full_trade", post_rr_fix_only=False)
    assert view.get("scope") == "full_trade"
    assert view.get("scope_label") == "SEMUA STRATEGI"
    assert "all_time" in view
    assert "alarms" in view
    assert "audit_cycle" in view
    assert "strategy" in (view.get("segments") or {})
