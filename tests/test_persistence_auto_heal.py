"""Persistence auto-heal on small engine↔persist drift."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from core.recovery.trade_memory import _try_persistence_auto_heal


def test_auto_heal_resyncs_small_persist_drift() -> None:
    engine = SimpleNamespace(open_positions=[{"pair": "BTC/USDT"}])
    with patch(
        "core.persistence.live_positions_persistence.persist_open_positions_from_engine"
    ) as mock_persist:
        _try_persistence_auto_heal(
            engine,
            engine_count=8,
            exchange_count=8,
            persist_count=10,
            open_positions=engine.open_positions,
        )
        mock_persist.assert_called_once()
        assert mock_persist.call_args.kwargs.get("log_tag") == "[PERSISTENCE_AUTO_HEAL]"


def test_skips_heal_when_exchange_drift_too_large() -> None:
    engine = SimpleNamespace(open_positions=[])
    with patch(
        "core.persistence.live_positions_persistence.persist_open_positions_from_engine"
    ) as mock_persist:
        _try_persistence_auto_heal(
            engine,
            engine_count=10,
            exchange_count=5,
            persist_count=10,
            open_positions=[],
        )
        mock_persist.assert_not_called()
