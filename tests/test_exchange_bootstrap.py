"""Exchange bootstrap and quote-aware correlation groups (Phase 1 hardening)."""

from __future__ import annotations

import pytest


def test_default_exchange_is_binance(monkeypatch):
    monkeypatch.delenv("EXCHANGE", raising=False)
    import importlib

    import config

    importlib.reload(config)
    assert config.EXCHANGE == "binance"


def test_correlation_groups_usdt(monkeypatch):
    monkeypatch.setenv("EXCHANGE", "binance")
    import importlib

    import config

    importlib.reload(config)
    assert "BTC/USDT" in config.CORR_GROUP_HIGH
    assert "ETH/USDT" in config.CORR_GROUP_HIGH
    assert not any("/IDR" in p for p in config.CORR_GROUP_HIGH)


def test_validate_exchange_rejects_unknown(monkeypatch):
    import config
    from core.ops import exchange_bootstrap

    monkeypatch.setattr(config, "EXCHANGE", "kraken")
    with pytest.raises(SystemExit):
        exchange_bootstrap.validate_exchange_or_exit()


def test_run_exchange_startup_audit_binance(monkeypatch, caplog):
    monkeypatch.setenv("EXCHANGE", "binance")
    import importlib
    import logging

    import config

    importlib.reload(config)
    from core.ops import exchange_bootstrap

    importlib.reload(exchange_bootstrap)
    with caplog.at_level(logging.INFO):
        ex = exchange_bootstrap.run_exchange_startup_audit()
    assert ex == "binance"
    joined = "\n".join(r.message for r in caplog.records)
    assert "[EXCHANGE_VALIDATED]" in joined
    assert "[CORRELATION_GROUPS]" in joined
    assert "[BINANCE_ENV_AUDIT]" in joined
