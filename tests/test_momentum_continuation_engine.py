"""Momentum Continuation Engine — unit tests."""

import pandas as pd

from core.momentum.governance import apply_mce_exhaustion_governance
from core.momentum.momentum_continuation_engine import (
    evaluate_momentum_continuation,
    expansion_quality_score,
    relative_volume_score,
)


def _trend_df(n: int = 80, *, drift: float = 0.003) -> pd.DataFrame:
    import numpy as np

    close = 1000.0 * (1 + np.arange(n) * drift)
    high = close * 1.002
    low = close * 0.998
    open_ = close * 0.999
    vol = np.full(n, 1000.0)
    vol[-1] = 3500.0
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": vol}
    )


def test_relative_volume_spike():
    df = _trend_df()
    rv, _diag = relative_volume_score(df, log_diagnostics=False)
    assert rv >= 2.0


def test_relative_volume_partial_bar_guard():
    df = _trend_df()
    df.loc[df.index[-2], "volume"] = 3500.0
    df.loc[df.index[-1], "volume"] = 50.0
    rv_live, diag = relative_volume_score(df, log_diagnostics=False)
    assert diag.get("partial_guard") is True
    assert rv_live >= 2.5


def test_collapsing_requires_deterioration():
    from core.momentum.momentum_continuation_engine import _classify_momentum_state

    state = _classify_momentum_state(
        continuation_score=0.36,
        euphoria_risk=0.3,
        expansion_quality=0.55,
        rv_score=1.4,
        trend_score=0.58,
        liquidity_score=0.62,
    )
    assert state != "COLLAPSING"


def test_healthy_expansion_scores_close_near_high():
    df = _trend_df()
    q, euph, _strength = expansion_quality_score(df, spread_frac=0.001, trap_probability=0.2)
    assert q > 0.5
    assert euph < 0.6


def test_mce_governance_relieves_exhaustion_block():
    cex = {"blocked": True, "penalty": 0.12, "reasons": ["body>1.5×ATR"]}
    mce = {
        "enabled": True,
        "continuation_allow": True,
        "continuation_score": 0.72,
        "momentum_state": "HEALTHY_RUNNER",
        "euphoria_risk": 0.25,
    }
    out = apply_mce_exhaustion_governance(
        cex,
        mce,
        spread_frac=0.001,
        predictive_pre={"trap_probability": 0.34, "allow_entry": True},
    )
    assert out.get("blocked") is False
    assert "mce_governance_relief" in (out.get("reasons") or [])


def test_evaluate_returns_required_keys():
    df = _trend_df()
    out = evaluate_momentum_continuation(
        df,
        df_1h=df,
        df_4h=df,
        predictive_pre={
            "trap_probability": 0.3,
            "execution_quality_prediction": 0.8,
            "allow_entry": True,
        },
        spread_frac=0.001,
        pair="SOL/IDR",
    )
    for k in (
        "continuation_score",
        "continuation_quality",
        "momentum_state",
        "continuation_allow",
        "euphoria_risk",
        "pullback_quality",
        "rv_score",
    ):
        assert k in out
