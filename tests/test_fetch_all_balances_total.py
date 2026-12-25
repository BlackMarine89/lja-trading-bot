"""fetch_all_balances must use total (free+used), not free-only."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import config
from execution import LiveExecutionEngine


def test_fetch_all_balances_uses_total_not_free_only(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit", raising=False)
    monkeypatch.setattr(config, "TRADING_MODE", "live", raising=False)

    eng = LiveExecutionEngine.__new__(LiveExecutionEngine)
    eng._exchange_ready = True
    eng._all_balances_cache = {}
    eng._all_balances_cache_ts = 0.0

    mock_ex = MagicMock()
    mock_ex.fetch_balance.return_value = {
        "IO": {"free": 0.01, "used": 299.34, "total": 299.35},
        "SEI": {"free": 566.45, "used": 0.0, "total": 566.45},
        "free": {"IO": 0.01, "SEI": 566.45},
        "used": {"IO": 299.34},
        "total": {"IO": 299.35, "SEI": 566.45},
    }

    with patch("exchange_executor.get_live_exchange", return_value=mock_ex):
        with patch("core.data.api_budget.is_ip_banned", return_value=False):
            with patch("core.data.api_budget.can_request", return_value=True):
                with patch(
                    "core.recovery.position_recovery.filter_dust_wallet_balances",
                    side_effect=lambda b, **kw: (dict(b), 0),
                ):
                    out = LiveExecutionEngine.fetch_all_balances(eng)

    assert out["IO"] == 299.35
    assert out["SEI"] == 566.45
