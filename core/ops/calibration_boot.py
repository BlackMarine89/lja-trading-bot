"""Boot-time calibration subsystem checks (logging only)."""

from __future__ import annotations

import logging

import config

log = logging.getLogger(__name__)


def run_calibration_boot_checks() -> bool:
    """Log [CHECK] lines for critical calibration subsystems. Returns True if all OK."""
    ok = True

    def _check(name: str, passed: bool, detail: str = "") -> None:
        nonlocal ok
        if not passed:
            ok = False
        level = logging.INFO if passed else logging.WARNING
        log.log(level, "[CHECK] %s %s%s", name, "OK" if passed else "FAIL", f" — {detail}" if detail else "")

    try:
        from core.analysis.asset_classifier import STABLECOIN_FX, classify_pair

        aci = classify_pair("USDT/IDR")
        _check(
            "stablecoin routing active",
            aci.asset_class == STABLECOIN_FX and aci.disable_trend_following,
        )
    except Exception as e:
        _check("stablecoin routing active", False, str(e))

    try:
        from core.analysis.directional_validation import assess_directional_long_risk
        from core.analysis.regime_detector import RegimeDetail, TRENDING

        rd = RegimeDetail(regime=TRENDING, trend_direction="down", adx=30.0)
        d = assess_directional_long_risk(rd)
        _check(
            "trend_direction integrated",
            d.get("direction_bias") == "bearish" and float(d.get("long_confidence_mult", 1)) < 1.0,
        )
    except Exception as e:
        _check("trend_direction integrated", False, str(e))

    try:
        thr = float(getattr(config, "PREDICTIVE_TRAP_HARD_VETO", 0.55) or 0.55)
        liq = float(getattr(config, "PREDICTIVE_HARD_VETO_TRAP", 0.72) or 0.72)
        _check(
            "predictive thresholds loaded",
            thr <= 0.58 and liq <= 0.80,
            f"trap_veto={thr} liq_trap={liq}",
        )
    except Exception as e:
        _check("predictive thresholds loaded", False, str(e))

    try:
        from core.prediction.continuation_exhaustion import assess_continuation_exhaustion
        import pandas as pd

        enabled = bool(getattr(config, "CONTINUATION_EXHAUSTION_ENABLED", True))
        df = pd.DataFrame(
            {
                "open": [100.0, 101.0, 102.0] * 20,
                "high": [101.0, 102.0, 103.0] * 20,
                "low": [99.0, 100.0, 101.0] * 20,
                "close": [100.5, 101.5, 102.5] * 20,
                "volume": [1000.0] * 60,
            }
        )
        r = assess_continuation_exhaustion(df)
        _check(
            "continuation exhaustion active",
            enabled and isinstance(r, dict) and "blocked" in r,
        )
    except Exception as e:
        _check("continuation exhaustion active", False, str(e))

    try:
        from core.analysis.universe_quality import pair_allowed_in_universe, resolve_universe_mode

        m = resolve_universe_mode(equity_quote=1_200_000)
        _ = pair_allowed_in_universe("BTC/IDR", m)
        _check("universe filter loaded", True, f"mode={m}")
    except Exception as e:
        _check("universe filter loaded", False, str(e))

    try:
        from core.ops.scanner_fallback import build_smart_fallback_watchlist

        fb = build_smart_fallback_watchlist(protected_pairs=["BTC/IDR"], max_size=5)
        wl = fb.get("watchlist") or []
        _check("scanner fallback operational", bool(wl), f"n={len(wl)}")
    except Exception as e:
        _check("scanner fallback operational", False, str(e))

    try:
        from core.risk.adaptive_compression import drawdown_compression_caps, log_compression_engine_status

        caps = drawdown_compression_caps(None)
        _check("compression engine active", isinstance(caps, dict), f"caps={caps}")
        log_compression_engine_status(None)
    except Exception as e:
        _check("compression engine active", False, str(e))

    try:
        import os
        from ui.utils.runtime_state import RUNTIME_STATE_PATH

        _check(
            "runtime_state path configured",
            bool(RUNTIME_STATE_PATH) and os.path.isdir(os.path.dirname(RUNTIME_STATE_PATH)),
            RUNTIME_STATE_PATH,
        )
    except Exception as e:
        _check("runtime_state path configured", False, str(e))

    if not ok:
        log.warning("[CHECK] One or more calibration subsystems FAILED — review before live test")
    return ok
