"""Tests for portfolio-correct daily summary metrics."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from core.recovery.trade_memory import compute_daily_summary, write_daily_summary


@pytest.fixture
def trades_jsonl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data" / "live"
    data_dir.mkdir(parents=True)
    trades_file = tmp_path / "data" / "trades.jsonl"
    runtime_file = data_dir / "runtime_state.json"
    runtime_file.write_text(
        json.dumps({"starting_capital": 1000.0, "net_invested_capital": 1000.0}),
        encoding="utf-8",
    )

    rows = [
        {
            "trade_id": "a1",
            "pair": "AAA/USDT",
            "strategy": "TREND",
            "closed_at_str": "2026-06-18 10:00:00",
            "pnl_quote": -0.10,
            "pnl_pct": -1.0,
            "result": "loss",
        },
        {
            "trade_id": "a2",
            "pair": "BBB/USDT",
            "strategy": "TREND",
            "closed_at_str": "2026-06-18 11:00:00",
            "pnl_quote": 0.05,
            "pnl_pct": 0.5,
            "result": "breakeven",
        },
        {
            "trade_id": "a3",
            "pair": "CCC/USDT",
            "strategy": "TREND",
            "closed_at_str": "2026-06-17 12:00:00",
            "pnl_quote": -5.0,
            "pnl_pct": -5.0,
            "result": "loss",
        },
    ]
    trades_file.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    monkeypatch.setattr("core.recovery.trade_memory._DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr("core.recovery.trade_memory._TRADES_FILE", str(trades_file))
    monkeypatch.setattr("core.recovery.trade_memory._RUNTIME_STATE_FILE", str(runtime_file))
    monkeypatch.setattr("core.recovery.trade_memory._DAILY_FILE", str(tmp_path / "data" / "daily_summary.json"))
    monkeypatch.setattr("core.recovery.trade_memory._is_phantom_daily_trade", lambda _r: False)
    return tmp_path


def test_compute_daily_summary_portfolio_not_sum_of_trade_pct(trades_jsonl: Path):
    summary = compute_daily_summary(for_date=date(2026, 6, 18))

    assert summary["total_trades"] == 2
    assert summary["wins"] == 1
    assert summary["win_rate"] == 50.0
    assert summary["total_pnl_quote"] == pytest.approx(-0.05)
    assert summary["total_pnl_pct"] == pytest.approx(-0.005)
    assert summary["method"] == "portfolio_quote"
    # Old bug would have reported -0.5% (-1.0 + 0.5)
    assert summary["total_pnl_pct"] != pytest.approx(-0.5)

    trend = summary["strategies"]["TREND"]
    assert trend["trades"] == 2
    assert trend["wins"] == 1
    assert trend["pnl_quote"] == pytest.approx(-0.05)


def test_write_daily_summary_persists_portfolio_metrics(trades_jsonl: Path):
    write_daily_summary()
    out = json.loads((trades_jsonl / "data" / "daily_summary.json").read_text(encoding="utf-8"))
    assert out["total_pnl_quote"] == pytest.approx(-0.05)
    assert out["total_pnl_pct"] == pytest.approx(-0.005)


def test_build_daily_summary_endpoint(trades_jsonl: Path, monkeypatch: pytest.MonkeyPatch):
    from dashboard.data_bridge import build_daily_summary

    monkeypatch.setattr(
        "core.recovery.trade_memory.compute_daily_summary",
        lambda for_date=None: compute_daily_summary(for_date=date(2026, 6, 18)),
    )
    out = build_daily_summary()
    assert out["total_trades"] == 2
    assert "total_pnl_quote" in out
