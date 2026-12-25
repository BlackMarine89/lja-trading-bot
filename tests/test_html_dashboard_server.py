"""Tests for the standalone HTML dashboard HTTP server."""

from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from dashboard.data_bridge import (
    FILE_ROUTES,
    _base_coin_from_symbol,
    _pair_to_token_symbol,
    build_audit_snapshot,
    build_cockpit,
    build_daily_summary,
    build_protection_market,
    build_scanner_snapshot,
    build_shadow_summary,
    build_state_enriched,
    fetch_token_icon_bytes,
    token_icon_api_path,
)
from dashboard.server import Handler, _computed_body


def _mock_png_payload(size: int = 512) -> bytes:
    body = b"x" * max(0, size - 16)
    return b"\x89PNG\r\n\x1a\n" + body + b"IEND\xaeB`\x82"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _fetch(url: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=3) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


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


def test_file_routes_exist():
    assert "/api/state" in FILE_ROUTES
    assert FILE_ROUTES["/api/state"].name == "runtime_state.json"


def test_build_protection_market_shape():
    payload = build_protection_market()
    assert "market" in payload
    assert "guards" in payload
    assert "positions" in payload
    assert isinstance(payload["guards"], dict)
    assert "corr_bucket" in payload["guards"]


def test_computed_protection_endpoint():
    out = json.loads(_computed_body("protection").decode())
    assert "market" in out
    assert "guards" in out
    assert "positions" in out
    assert "corr_bucket" in out["guards"]


def test_http_protection_route(html_server: str):
    code, body = _fetch(f"{html_server}/api/protection")
    assert code == 200
    data = json.loads(body.decode())
    assert "market" in data
    assert "guards" in data
    assert "positions" in data


def test_http_static_logo(html_server: str):
    code, body = _fetch(f"{html_server}/static/bybit-logo.svg")
    assert code == 200
    assert len(body) > 100
    assert b"<svg" in body.lower()


def test_build_cockpit_shape():
    payload = build_cockpit()
    assert "equity" in payload
    assert "positions" in payload
    assert "ts" in payload
    assert "api_budget" in payload
    assert "wib_session" in payload
    assert "fed_macro" in payload
    fm = payload["fed_macro"]
    assert "enabled" in fm
    if fm.get("enabled"):
        assert "news_headlines" in fm


def test_build_shadow_summary_shape():
    payload = build_shadow_summary()
    assert "runtime" in payload
    assert "recent_decisions" in payload
    assert "portfolios" in payload
    if payload["portfolios"]:
        assert payload["portfolios"][0].get("pnl_pct") is not None


def test_shadow_pnl_from_equity():
    from dashboard.data_bridge import _shadow_portfolio_pnl_pct

    pnl = _shadow_portfolio_pnl_pct(
        {"equity_quote": 1001.11, "realized_pnl_quote": 1.04, "unrealized_pnl_quote": 0.07}
    )
    assert pnl is not None
    assert 0.0 < pnl < 1.0


def test_shadow_recent_decisions_events():
    from dashboard.data_bridge import _shadow_recent_decisions

    rows = _shadow_recent_decisions(
        {
            "events": [
                {"pair": "BTC/USDT", "shadow_action": "HOLD", "live_label": "aligned", "cycle": 1},
                {"pair": "ETH/USDT", "shadow_action": "OPEN", "regime": "TREND", "cycle": 2},
            ]
        },
        limit=5,
    )
    assert len(rows) == 2
    assert rows[0]["pair"] == "ETH/USDT"
    assert rows[0]["action"] == "OPEN"


def test_computed_endpoints_bytes():
    cockpit = json.loads(_computed_body("cockpit").decode())
    assert "equity" in cockpit
    audit = json.loads(_computed_body("audit").decode())
    assert "ts" in audit
    assert "error" not in audit or audit.get("metrics")
    if audit.get("metrics"):
        m = audit["metrics"]
        assert "win_rate" in m
        assert "profit_factor" in m
        assert m["win_rate"] == m.get("wr")
    assert isinstance(audit.get("drawdown_pct"), (int, float))
    scanner = json.loads(_computed_body("scanner").decode())
    assert "ts" in scanner
    assert "source" in scanner


def test_build_audit_snapshot_metrics_keys():
    payload = build_audit_snapshot()
    assert "error" not in payload, payload.get("error")
    m = payload["metrics"]
    assert m["win_rate"] is not None
    assert m["profit_factor"] is not None
    assert payload["drawdown_pct"] is not None
    json.dumps(payload)


def test_build_scanner_prefers_runtime_layer(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "dashboard.data_bridge._read_json",
        lambda path: (
            {
                "scanner_layer": {
                    "display_candidates": [
                        {"pair": "ETH/USDT", "consensus_score": 64.2, "final_edge_score": 0.71}
                    ],
                    "universe_layer1": 120,
                }
            }
            if "runtime_state" in str(path)
            else {"watchlist": ["BTC/USDT"]}
        ),
    )
    monkeypatch.setattr("dashboard.data_bridge._scanner_cache", {"ts": 0.0, "payload": {}})
    out = build_scanner_snapshot()
    assert out["source"] == "runtime_scanner_layer"
    assert out["display_candidates"][0]["consensus_score"] == 64.2


def test_computed_daily_summary_endpoint(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "dashboard.server.build_daily_summary",
        lambda: {
            "date": "2026-06-18",
            "total_trades": 2,
            "win_rate": 50.0,
            "total_pnl_quote": -0.05,
            "total_pnl_pct": -0.005,
            "method": "portfolio_quote",
            "strategies": {},
        },
    )
    out = json.loads(_computed_body("daily").decode())
    assert out["method"] == "portfolio_quote"
    assert out["total_pnl_pct"] == -0.005
    assert out["total_pnl_quote"] == -0.05


def test_build_market_overview_yfinance(monkeypatch: pytest.MonkeyPatch):
    import dashboard.data_bridge as db
    import dashboard.yahoo_market_overview as ymo

    ymo._CACHE.clear()
    monkeypatch.setattr(
        ymo,
        "fetch_yahoo_crypto_movers",
        lambda limit=10: (
            [
                {
                    "symbol": "BTCUSDT",
                    "base_asset": "BTC",
                    "yahoo_symbol": "BTC-USD",
                    "price": 100.0,
                    "day_change_pct": 5.0,
                    "volume": 1000.0,
                    "rank": 1,
                },
                {
                    "symbol": "ETHUSDT",
                    "base_asset": "ETH",
                    "yahoo_symbol": "ETH-USD",
                    "price": 10.0,
                    "day_change_pct": -1.0,
                    "volume": 500.0,
                    "rank": 2,
                },
            ],
            "",
        ),
    )
    monkeypatch.setattr(db, "token_icon_api_path", lambda sym: "/api/icon/BTCUSDT" if "BTC" in sym else "")

    out = db.build_market_overview()
    assert len(out["items"]) == 2
    assert out["items"][0]["symbol"] == "BTCUSDT"
    assert out["items"][0]["day_change_pct"] == pytest.approx(5.0)
    assert out["source"] == "yfinance"


def test_build_bybit_rankings_alias_returns_market_overview(monkeypatch: pytest.MonkeyPatch):
    import dashboard.data_bridge as db

    monkeypatch.setattr(db, "build_market_overview", lambda: {"ts": 1, "source": "yfinance", "items": []})
    assert db.build_bybit_rankings()["source"] == "yfinance"


def test_computed_market_overview_endpoint(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "dashboard.server.build_market_overview",
        lambda: {"ts": 1, "items": [{"symbol": "BTCUSDT", "day_change_pct": 1.2}], "source": "yfinance"},
    )
    out = json.loads(_computed_body("market_overview").decode())
    assert out["source"] == "yfinance"
    assert out["items"][0]["symbol"] == "BTCUSDT"


def test_state_enriched_skips_snapshot_refresh(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("dashboard.server.build_state_enriched", lambda: {"positions": [], "cycle": 1})
    monkeypatch.setattr("dashboard.server.resolve_state", lambda live: live)
    calls = {"n": 0}

    def _refresh():
        calls["n"] += 1

    monkeypatch.setattr("dashboard.server._refresh_dashboard_snapshot", _refresh)
    out = json.loads(_computed_body("state_enriched").decode())
    assert out.get("cycle") == 1
    assert calls["n"] == 0


def test_http_index_and_routes(html_server: str):
    code, body = _fetch(f"{html_server}/")
    assert code == 200
    assert b"ok" in body

    code, body = _fetch(f"{html_server}/api/cockpit")
    assert code == 200
    data = json.loads(body.decode())
    assert "positions" in data

    code, body = _fetch(f"{html_server}/api/icon/BTCUSDT")
    assert code in (200, 404)
    if code == 200:
        assert len(body) > 32

    code, body = _fetch(f"{html_server}/api/ops/status")
    assert code == 200
    ops = json.loads(body.decode())
    assert "jobs" in ops
    assert "running" in ops

    code, _ = _fetch(f"{html_server}/api/unknown")
    assert code == 404


def test_ops_trigger_post_localhost(html_server: str, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("DASHBOARD_OPS_TOKEN", raising=False)
    monkeypatch.setattr(
        "dashboard.ops_triggers.dispatch_trigger",
        lambda action, payload: {"ok": True, "job_id": action, "phase": "started"},
    )

    req = urllib.request.Request(
        f"{html_server}/api/trigger/epoch_complete",
        data=b"{}",
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode())
    assert data.get("ok") is True
    assert data.get("job_id") == "epoch_complete"


def test_pair_to_token_symbol():
    assert _pair_to_token_symbol("TRX/USDT") == "TRXUSDT"
    assert _pair_to_token_symbol("btc-usdt") == "BTCUSDT"


def test_binance_icon_paths():
    assert token_icon_api_path("BTCUSDT") == "/api/icon/BTCUSDT"
    assert token_icon_api_path("SOL/USDT") == "/api/icon/SOLUSDT"
    assert _base_coin_from_symbol("SOLUSDT") == "SOL"
    assert _base_coin_from_symbol("SOL/USDT") == "SOL"


def test_fetch_token_icon_bytes_binance(monkeypatch: pytest.MonkeyPatch):
    class _Resp:
        class _Headers:
            def get_content_type(self):
                return "image/png"

        headers = _Headers()

        def read(self):
            return _mock_png_payload()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("dashboard.data_bridge.fetch_bybit_icon_bytes", lambda sym: None)
    monkeypatch.setattr("dashboard.data_bridge._read_local_icon", lambda sym: None)
    monkeypatch.setattr("dashboard.data_bridge._ICON_MEM", {})
    monkeypatch.setattr("dashboard.data_bridge.urllib.request.urlopen", lambda *a, **k: _Resp())
    got = fetch_token_icon_bytes("BTCUSDT")
    assert got is not None
    data, ctype = got
    assert data.startswith(b"\x89PNG")
    assert ctype == "image/png"


def test_fetch_token_icon_bytes_local_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cache = tmp_path / "bybit"
    cache.mkdir()
    (cache / "SOLUSDT.svg").write_bytes(b"<svg/>")
    binance = tmp_path / "binance"
    binance.mkdir()
    (binance / "SOLUSDT.png").write_bytes(_mock_png_payload())
    monkeypatch.setattr("dashboard.data_bridge._ICON_CACHE_BYBIT", cache)
    monkeypatch.setattr("dashboard.data_bridge._ICON_CACHE_BINANCE", binance)
    monkeypatch.setattr("dashboard.data_bridge._ICON_MEM", {})
    got = fetch_token_icon_bytes("SOLUSDT")
    assert got is not None
    data, ctype = got
    assert data.startswith(b"\x89PNG")
    assert ctype == "image/png"


def test_fetch_token_icon_bytes_bybit_first(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("dashboard.data_bridge._read_local_icon", lambda sym: None)
    monkeypatch.setattr(
        "dashboard.data_bridge.fetch_bybit_icon_bytes",
        lambda sym: (b"<svg/>", "image/svg+xml") if sym == "ETHUSDT" else None,
    )
    monkeypatch.setattr(
        "dashboard.data_bridge._fetch_binance_icon",
        lambda sym: (_mock_png_payload(), "image/png"),
    )
    monkeypatch.setattr("dashboard.data_bridge._ICON_MEM", {})
    got = fetch_token_icon_bytes("ETHUSDT")
    assert got is not None
    assert got[0].startswith(b"\x89PNG")


def test_fetch_token_icon_skips_white_bybit_svg(monkeypatch: pytest.MonkeyPatch):
    white_svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg"><circle fill="white"/>'
        b'<path fill="black"/></svg>'
    )
    monkeypatch.setattr("dashboard.data_bridge._read_local_icon", lambda sym: None)
    monkeypatch.setattr("dashboard.data_bridge._ICON_MEM", {})
    monkeypatch.setattr(
        "dashboard.data_bridge.fetch_bybit_icon_bytes",
        lambda sym: (white_svg, "image/svg+xml"),
    )
    monkeypatch.setattr(
        "dashboard.data_bridge._fetch_binance_icon",
        lambda sym: (b"\x89PNGxlm", "image/png"),
    )
    monkeypatch.setattr("dashboard.data_bridge._fetch_cryptologos_icon", lambda sym: None)
    monkeypatch.setattr("dashboard.data_bridge._write_local_icon", lambda *a, **k: None)
    got = fetch_token_icon_bytes("XLMUSDT")
    assert got == (b"\x89PNGxlm", "image/png")


def test_build_state_enriched_adds_logo_url(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "dashboard.data_bridge._read_json",
        lambda path: {
            "positions": [
                {"pair": "BTC/USDT", "qty": 0.01, "entry": 100000, "current_price": 99000},
            ]
        },
    )
    out = build_state_enriched()
    pos = out["positions"][0]
    assert pos["entry_amount_quote"] == 1000.0
    assert pos["current_notional_quote"] == 990.0
    assert pos["token_logo_url"] == token_icon_api_path("BTCUSDT")
    assert pos["sector"] == "STORE_OF_VALUE"
    assert "sector_strength" in pos
    assert "exchange_sltp" in out
    assert "label" in out["exchange_sltp"]


def test_build_state_enriched_no_logo_for_invalid_pair(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "dashboard.data_bridge._read_json",
        lambda path: {
            "positions": [
                {"pair": "", "qty": 1, "entry": 1},
            ]
        },
    )
    out = build_state_enriched()
    assert out["positions"][0]["token_logo_url"] is None


def test_missing_json_returns_empty_object(html_server: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    missing = tmp_path / "missing.json"
    monkeypatch.setitem(FILE_ROUTES, "/api/test_missing", missing)
    code, body = _fetch(f"{html_server}/api/test_missing")
    assert code == 200
    assert body == b"{}"


def test_http_dashboard_bundle_core(html_server: str):
    code, body = _fetch(f"{html_server}/api/dashboard/bundle?sections=core")
    assert code == 200
    data = json.loads(body.decode())
    assert "sections" in data
    core = data["sections"].get("core") or {}
    assert "state" in core
    assert "cockpit" in core
    assert "exit" in core
    assert "trades" in core


def test_http_dashboard_bundle_multi_section(html_server: str):
    """
    Diperbarui 25 Sep 2026 — dulu memakai section `ml`.

    Dashboard dirombak untuk memantau Hermes sebagai pengambil keputusan,
    dan panel yang menjelaskan proses keputusan RULE ENGINE (`ml`,
    `signals`, `conviction`, `entryquality`, ...) dicabut dari bundel.
    Kodenya masih ada; hanya tidak lagi disertakan.

    Tes ini sekarang memakai `otak` — panel wewenang keputusan.
    """
    code, body = _fetch(f"{html_server}/api/dashboard/bundle?sections=core,otak&period=7d")
    assert code == 200
    data = json.loads(body.decode())
    assert "core" in data["sections"]
    otak = (data["sections"].get("otak") or {}).get("otak") or {}
    assert "wewenang" in otak
    assert "penolakan" in otak


def test_section_dicabut_pulang_kosong_bukan_error(html_server: str):
    """
    Section yang tidak ada di daftar putih pulang KOSONG TANPA ERROR.

    Sifat ini sudah pernah menggigit (17 Sep): sebuah tab terlihat
    "belum ada data" padahal panelnya berfungsi penuh — namanya saja yang
    tidak ada di daftar. Dikunci di sini supaya perilakunya diketahui,
    bukan ditemukan lagi lewat jam-jam pencarian.
    """
    code, body = _fetch(f"{html_server}/api/dashboard/bundle?sections=core,ml&period=7d")
    assert code == 200
    data = json.loads(body.decode())
    assert "core" in data["sections"]
    assert "ml" not in data["sections"], (
        "section tercabut seharusnya tidak muncul di bundel sama sekali"
    )
