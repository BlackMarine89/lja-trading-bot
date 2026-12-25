"""Tests for Jarvis Intelligence Platform layer."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from dashboard.platform.auth import ROLE_ADMIN, ROLE_PUBLIC, ROLE_SUBSCRIBER, AuthContext, resolve_auth
from dashboard.platform.intelligence_score import build_jarvis_intelligence_score
from dashboard.platform.reasoning_engine import explain_from_trace


def test_resolve_auth_public_default(monkeypatch):
    monkeypatch.delenv("JARVIS_PLATFORM_DEV_ADMIN", raising=False)
    monkeypatch.setenv("JARVIS_PLATFORM_DEFAULT_ROLE", "public")
    auth = resolve_auth(client_host="203.0.113.1")
    assert auth.role == ROLE_PUBLIC


def test_resolve_auth_token_subscriber(monkeypatch):
    monkeypatch.setenv("JARVIS_PLATFORM_SUBSCRIBER_TOKEN", "sub-secret")
    auth = resolve_auth(client_host="203.0.113.1", token_header="sub-secret")
    assert auth.role == ROLE_SUBSCRIBER


def test_resolve_auth_localhost_dev_admin(monkeypatch):
    monkeypatch.setenv("JARVIS_PLATFORM_DEV_ADMIN", "1")
    auth = resolve_auth(client_host="127.0.0.1")
    assert auth.role == ROLE_ADMIN


def test_jarvis_intelligence_score_shape():
    with patch("dashboard.platform.intelligence_score.build_market_conviction_panel") as mc:
        mc.return_value = {
            "market_conviction_score": 55.0,
            "should_deploy_capital": True,
            "market_state": "NEUTRAL",
            "inputs": {
                "market_breadth_score": 40.0,
                "risk_environment_score": 60.0,
                "hard_stop_environment_score": 50.0,
                "sector_health_score": 45.0,
                "volume_participation_score": 70.0,
            },
        }
        with patch("dashboard.platform.intelligence_score.build_capital_flow_panel") as cf:
            cf.return_value = {"flow_confidence": 62.0, "flow_bias": "BULLISH"}
            with patch("dashboard.platform.intelligence_score.build_news_intel_panel") as ni:
                ni.return_value = {"macro_risk": {"risk_level": "GREEN", "score": 15.0}, "brief": {}}
                with patch("dashboard.platform.intelligence_score.build_protection_market") as pm:
                    pm.return_value = {"sentiment_class": "NEUTRAL"}
                    with patch("dashboard.platform.intelligence_score.build_sector_rotation") as sr:
                        sr.return_value = {"strength_by_sector": {"DEFI": 0.6, "L1": 0.4}}
                        with patch("dashboard.platform.intelligence_score.build_scanner_snapshot") as sc:
                            sc.return_value = {"ranked_candidates": [{"liquidity_score": 0.8}]}
                            out = build_jarvis_intelligence_score()
    assert 0 <= out["score"] <= 100
    assert set(out["components"]) == {
        "market_health",
        "sector_strength",
        "capital_flow",
        "news_sentiment",
        "breadth",
        "liquidity",
    }


def test_reasoning_engine_entry_approved():
    trace = {
        "pair": "FET/USDT",
        "final_edge_score": 0.89,
        "trade_grade": "STRONG",
        "execution_allowed": True,
        "reject_reason": "",
        "structure_state": "TRENDING",
        "trap_probability": 0.2,
        "structure_snapshot": {"spread_pct": 0.001},
    }
    out = explain_from_trace(trace, sector="AI", conviction_score=81.0)
    assert out["action"] == "ENTRY"
    assert out["decision"] == "APPROVED"
    assert "FET/USDT" in out["asset"]


def test_reasoning_engine_reject():
    trace = {
        "pair": "DOGE/USDT",
        "final_edge_score": 0.71,
        "execution_allowed": False,
        "reject_reason": "edge_below_threshold",
        "trap_probability": 0.5,
    }
    out = explain_from_trace(trace, conviction_score=40.0)
    assert out["action"] == "REJECT"
    assert out["decision"] == "REJECTED"


def test_platform_api_me():
    from dashboard.platform.api import build_platform_payload

    auth = AuthContext(role=ROLE_PUBLIC)
    code, body = build_platform_payload("/intel/api/me", auth)
    assert code == 200
    assert body["role"] == ROLE_PUBLIC
