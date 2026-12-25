"""Dashboard trade history — live exchange filter, period windows, CSV export."""

from __future__ import annotations

import json
import socket
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import config
import pytest

from dashboard.data_bridge import (
    build_trade_history,
    build_trade_history_csv,
    build_trades_enriched,
    is_binance_dashboard_trade,
    is_live_dashboard_trade,
)
from dashboard.server import Handler


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _fetch(url: str) -> tuple[int, bytes, dict[str, str]]:
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(url, timeout=3) as resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, resp.read(), headers
    except urllib.error.HTTPError as exc:
        headers = {k.lower(): v for k, v in exc.headers.items()}
        return exc.code, exc.read(), headers


@pytest.fixture()
def html_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    html = tmp_path / "index.html"
    html.write_text("<html>ok</html>", encoding="utf-8")
    monkeypatch.setattr("dashboard.server._HTML", html)
    port = _free_port()
    monkeypatch.setattr("dashboard.server._PORT", port)
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    time.sleep(0.15)
    base = f"http://127.0.0.1:{port}"
    yield base
    srv.shutdown()


def test_is_live_dashboard_trade_bybit_excludes_legacy(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "LIVE_PNL_STATS_EPOCH_TS", 0.0)
    assert not is_live_dashboard_trade({"pair": "HBAR/IDR", "live_or_shadow": "live"})
    assert not is_live_dashboard_trade(
        {"pair": "BTC/USDT", "reconciled_bybit": True, "live_or_shadow": "live"}
    )
    assert not is_live_dashboard_trade(
        {"pair": "ETH/USDT", "_source_exchange": "binance", "live_or_shadow": "live"}
    )
    assert not is_live_dashboard_trade(
        {"pair": "SOL/USDT", "source": "SHADOW", "live_or_shadow": "shadow"}
    )
    assert is_live_dashboard_trade(
        {
            "pair": "LINK/USDT",
            "pnl_quote": 0.12,
            "live_or_shadow": "live",
            "closed_at": "2026-06-18 12:00:00",
            "exit_reason": "TAKE_PROFIT",
        }
    )


def test_is_binance_dashboard_trade_binance_mode(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "EXCHANGE", "binance")
    monkeypatch.setattr(config, "LIVE_PNL_STATS_EPOCH_TS", 0.0)
    assert not is_binance_dashboard_trade(
        {"pair": "ETH/USDT", "_source_exchange": "bybit", "live_or_shadow": "live"}
    )
    assert is_binance_dashboard_trade(
        {
            "pair": "LINK/USDT",
            "pnl_quote": 0.12,
            "live_or_shadow": "live",
            "closed_at": "2026-06-18 12:00:00",
            "exit_reason": "TAKE_PROFIT",
        }
    )


def test_build_trade_history_period_window(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "LIVE_PNL_STATS_EPOCH_TS", 0.0)
    now = time.time()
    old = now - 10 * 86400
    recent = now - 3600
    trades = [
        {
            "pair": "OLD/USDT",
            "pnl_quote": -0.1,
            "closed_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(old)),
            "live_or_shadow": "live",
            "exit_reason": "STOP_LOSS",
        },
        {
            "pair": "NEW/USDT",
            "pnl_quote": 0.2,
            "closed_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(recent)),
            "live_or_shadow": "live",
            "exit_reason": "TAKE_PROFIT",
        },
    ]

    import dashboard.data_bridge as db

    monkeypatch.setattr(db, "_load_bybit_ledger_trades", lambda: [])
    monkeypatch.setattr(db, "_load_live_dashboard_trades", lambda: trades)

    p24 = build_trade_history("24h")
    assert p24["period"] == "24h"
    assert p24["count"] == 1
    assert p24["rows"][0]["pair"] == "NEW/USDT"
    assert p24["source"] == "bybit_live_only"

    p30 = build_trade_history("30d")
    assert p30["count"] == 2
    assert p30["summary"]["total_pnl_quote"] == pytest.approx(0.1, abs=0.01)


def test_build_trade_history_csv_header(monkeypatch: pytest.MonkeyPatch):
    import dashboard.data_bridge as db

    monkeypatch.setattr(db, "_load_bybit_ledger_trades", lambda: [])
    monkeypatch.setattr(
        db,
        "_load_live_dashboard_trades",
        lambda: [
            {
                "pair": "BTC/USDT",
                "pnl_quote": 1.0,
                "pnl_pct": 2.0,
                "closed_at": "2026-06-18 10:00:00",
                "live_or_shadow": "live",
                "exit_reason": "TAKE_PROFIT",
                "entry_price": 100,
                "exit_price": 102,
                "quantity": 0.01,
                "side": "LONG",
            }
        ],
    )
    csv_text = build_trade_history_csv("7d")
    lines = csv_text.strip().splitlines()
    assert lines[0].startswith("closed_at,pair,sector,side")
    assert "BTC/USDT" in lines[1]
    assert "STORE_OF_VALUE" in lines[1]


def test_build_trade_history_includes_sector(monkeypatch: pytest.MonkeyPatch):
    import dashboard.data_bridge as db

    monkeypatch.setattr(db, "_load_bybit_ledger_trades", lambda: [])
    monkeypatch.setattr(
        db,
        "_load_live_dashboard_trades",
        lambda: [
            {
                "pair": "TAO/USDT",
                "pnl_quote": 1.0,
                "pnl_pct": 2.0,
                "closed_at": "2026-06-18 10:00:00",
                "live_or_shadow": "live",
                "exit_reason": "TAKE_PROFIT",
                "entry_price": 100,
                "exit_price": 102,
                "quantity": 0.01,
                "side": "LONG",
            }
        ],
    )
    row = build_trade_history("7d")["rows"][0]
    assert row["sector"] == "AI"


def test_build_trades_enriched_adds_sector(monkeypatch: pytest.MonkeyPatch):
    import dashboard.data_bridge as db

    monkeypatch.setattr(
        db,
        "_read_json",
        lambda path: {
            "trades": [{"pair": "SUI/USDT", "pnl_quote": 0.5}],
        },
    )
    out = build_trades_enriched()
    assert out["trades"][0]["sector"] == "L1"
    assert "sector_strength" in out["trades"][0]


def test_http_trade_history_routes(html_server: str, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    import dashboard.data_bridge as db

    monkeypatch.setattr(db, "_load_bybit_ledger_trades", lambda: [])
    code, body, _ = _fetch(f"{html_server}/api/trade_history?period=7d")
    assert code == 200
    data = json.loads(body.decode())
    assert data["source"] == "bybit_live_only"
    assert "rows" in data
    assert "summary" in data

    code, body, headers = _fetch(f"{html_server}/api/trade_history.csv?period=24h")
    assert code == 200
    assert "text/csv" in headers.get("content-type", "")
    assert "attachment" in headers.get("content-disposition", "")
    assert body.decode().splitlines()[0].startswith("closed_at,")
