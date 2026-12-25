"""Overnight stability patch — scanner bug, fallback, continuation exhaustion."""

from __future__ import annotations

import pandas as pd

from core.ops.scanner_fallback import build_smart_fallback_watchlist
from core.prediction.continuation_exhaustion import assess_continuation_exhaustion


def _sample_df(n: int = 60) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "open": [100.0 + i * 0.1 for i in range(n)],
            "high": [101.0 + i * 0.1 for i in range(n)],
            "low": [99.0 + i * 0.1 for i in range(n)],
            "close": [100.5 + i * 0.1 for i in range(n)],
            "volume": [1000.0 + i for i in range(n)],
        }
    )


def test_continuation_exhaustion_no_name_error():
    """Regression: 'c' was undefined in wick ratio (must use close `cl`)."""
    r = assess_continuation_exhaustion(_sample_df())
    assert isinstance(r, dict)
    assert "blocked" in r


def test_smart_fallback_includes_protected():
    fb = build_smart_fallback_watchlist(
        protected_pairs=["SOL/IDR", "BTC/IDR"],
        max_size=8,
        reason="test",
    )
    wl = fb.get("watchlist") or []
    assert "BTC/IDR" in wl
    assert fb.get("scan_meta", {}).get("fallback_active") is True


def test_overnight_mode_detect():
    from core.ops.overnight_safety import compute_live_status, is_overnight_safe_mode

    assert isinstance(is_overnight_safe_mode(), bool)
    st = compute_live_status(
        api_healthy=True,
        trading_paused=False,
        scanner_meta={"fallback_active": True, "fallback_reason": "test"},
        skip_stats={"signals_generated": 0, "_total_blocked": 0},
        cycles_since_signal=10,
    )
    assert st.get("live_status") == "FALLBACK"
    assert st.get("signal_starvation") is True


def test_crypto_24_7_disables_local_overnight(monkeypatch):
    import config

    monkeypatch.setattr(config, "CRYPTO_MARKET_24_7", True, raising=False)
    monkeypatch.setattr(config, "OVERNIGHT_SAFE_MODE_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "OVERNIGHT_SAFE_MODE_FORCE", "on", raising=False)
    from core.ops.overnight_safety import is_overnight_safe_mode

    assert is_overnight_safe_mode() is False


def test_overnight_major_spread_relax_and_trap_exempt(monkeypatch):
    import core.ops.overnight_safety as os_mod

    monkeypatch.setattr(os_mod, "is_overnight_safe_mode", lambda now=None: True)

    base_mult = os_mod.overnight_spread_mult()
    maj = os_mod.overnight_spread_mult_for_pair("SOL/IDR")
    assert maj >= base_mult

    tv = 0.52
    assert os_mod.overnight_trap_veto_threshold(tv, "SOL/IDR") == tv
    tightened = os_mod.overnight_trap_veto_threshold(tv, "SHIB/IDR")
    assert tightened < tv
