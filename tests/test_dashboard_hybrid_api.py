"""Dashboard hybrid API / WS payload tests."""

from __future__ import annotations

from dashboard.data_bridge import build_cockpit, build_state_enriched


def test_build_cockpit_hybrid_api_budget(monkeypatch, tmp_path):
    runtime = tmp_path / "runtime_state.json"
    runtime.write_text(
        """
        {
          "api_health": {
            "hybrid": true,
            "degraded": false,
            "binance": {"used_weight": 1200, "limit_weight": 5500, "remaining_weight": 4300},
            "bybit": {"used": 45, "limit": 800, "remaining": 755},
            "ascendex": {"used": 9, "limit": 120, "remaining": 111, "source": "ascendex"},
            "budget": {
              "hybrid_split_budget": true,
              "weight_used_last_minute": 1200,
              "weight_limit_per_minute": 5500,
              "execution_used_last_minute": 45,
              "execution_limit_per_minute": 800,
              "ascendex": {"used_last_minute": 9, "limit_per_minute": 120, "remaining": 111}
            }
          }
        }
        """,
        encoding="utf-8",
    )
    monkeypatch.setattr("dashboard.data_bridge._RUNTIME", runtime)
    payload = build_cockpit()
    ab = payload["api_budget"]
    assert ab["hybrid"] is True
    assert ab["binance"]["used_weight"] == 1200
    assert ab["bybit"]["used"] == 45
    assert ab["ascendex"]["used"] == 9
    assert ab["ascendex"]["limit"] == 120


def test_enrich_ws_health_hybrid(monkeypatch, tmp_path):
    runtime = tmp_path / "runtime_state.json"
    runtime.write_text(
        """
        {
          "ws_health": {
            "hybrid": true,
            "binance": {"public_ws_status": "connected"},
            "bybit": {"ws_connected": true}
          }
        }
        """,
        encoding="utf-8",
    )
    monkeypatch.setattr("dashboard.data_bridge._RUNTIME", runtime)
    state = build_state_enriched()
    wh = state["ws_health"]
    assert wh["hybrid"] is True
    assert wh["binance"]["public_ws_connected"] is True
    assert wh["bybit"]["private_ws_connected"] is True
