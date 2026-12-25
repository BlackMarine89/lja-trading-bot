"""
Adaptive risk compression — loss streak / drawdown driven sizing and concurrency.

Does not alter exchange-facing code; adjusts operational targets and sizing multipliers only.
Recovery / reconciliation paths unchanged (they use hard safety ceilings separately).

``risk`` may be ``None`` (boot checks, degraded paths): drawdown streak treated as absent
rather than crashing on missing `_max_drawdown_pct`.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Optional

import config

if TYPE_CHECKING:
    from core.risk.risk import RiskManager

from core.risk.exposure_governance import soft_limit_open_positions, target_open_positions

log = logging.getLogger(__name__)

_USING_COMPRESSION_FALLBACK: bool = False


def compression_using_fallback() -> bool:
    """True when sizing/caps fell back due to missing or broken RiskManager."""
    return bool(_USING_COMPRESSION_FALLBACK)


def peak_to_trough_drawdown_fraction(risk: Optional["RiskManager"]) -> float:
    """Live equity drawdown from peak (0..1). Uses RiskManager internals (MTM-aware)."""
    global _USING_COMPRESSION_FALLBACK
    if risk is None:
        return 0.0
    try:
        return float(risk._max_drawdown_pct())
    except Exception:
        _USING_COMPRESSION_FALLBACK = True
        log.warning("[COMPRESSION] peak drawdown read failed — using 0%", exc_info=True)
        return 0.0


def log_compression_engine_status(
    risk: Optional["RiskManager"] = None,
    *,
    startup: bool = False,
    engine: Any | None = None,
) -> None:
    """One-line telemetry: real engine vs fallback-safe path."""
    prefix = "[COMPRESSION]"
    try:
        if risk is None:
            log.warning("%s fallback-safe mode enabled (no RiskManager bound)", prefix)
            return
        dd = peak_to_trough_drawdown_fraction(risk)
        caps = drawdown_compression_caps(risk)
        fb = " (mtd fallback)" if compression_using_fallback() else ""
        log.info(
            "%s engine initialized dd_frac=%.4f max_pos_cap=%s%s",
            prefix,
            float(dd or 0),
            caps.get("max_positions_cap", "—"),
            fb,
        )
        if engine is not None:
            from core.risk.exposure_governance import (
                count_wallet_sourced_positions,
                effective_exposure_count,
            )

            eff = effective_exposure_count(risk=risk, engine=engine)
            wallet_n = count_wallet_sourced_positions(engine)
            tracked = max(0, eff - wallet_n) if eff >= wallet_n else eff
            log.info(
                "[COMPRESSION_EXPOSURE] tracked=%s wallet_reconstructed=%s "
                "effective_open_positions=%s",
                tracked,
                wallet_n,
                eff,
            )
    except Exception:
        log.warning("%s status probe failed (non-fatal)", prefix, exc_info=True)


def reset_compression_fallback_flag_for_tests() -> None:
    global _USING_COMPRESSION_FALLBACK
    _USING_COMPRESSION_FALLBACK = False


def drawdown_compression_caps(risk: Optional["RiskManager"]) -> dict[str, int | float]:
    """
    Drawdown-adaptive caps — tighter book and quality floor as DD rises.

    DD > 15% → max 3 positions; DD > 25% → max 2 (configurable).
    """
    dd = peak_to_trough_drawdown_fraction(risk)
    max_pos = int(getattr(config, "MAX_OPEN_POSITIONS", 4) or 4)
    tq_delta = 0.0
    if dd >= float(getattr(config, "COMPRESS_DD_FRAC_SEVERE", 0.25) or 0.25):
        max_pos = min(max_pos, int(getattr(config, "COMPRESS_DD_MAX_POSITIONS_SEVERE", 2) or 2))
        tq_delta = float(getattr(config, "COMPRESS_DD_TQ_DELTA_SEVERE", 0.06) or 0.06)
    elif dd >= float(getattr(config, "COMPRESS_DD_FRAC_MODERATE", 0.15) or 0.15):
        max_pos = min(max_pos, int(getattr(config, "COMPRESS_DD_MAX_POSITIONS_MODERATE", 3) or 3))
        tq_delta = float(getattr(config, "COMPRESS_DD_TQ_DELTA_MODERATE", 0.03) or 0.03)
    return {"dd_frac": dd, "max_positions_cap": max_pos, "trade_quality_delta": tq_delta}


def compressed_operational_target(risk: Optional["RiskManager"]) -> int:
    """
    Ideal concurrent book target under stress — may sit below TARGET_OPEN_POSITIONS.

    Compress when global loss streak or peak drawdown imply capital preservation mode.
    """
    base_cfg = target_open_positions()
    n = base_cfg

    streak = (
        float(getattr(risk.state, "consecutive_losses", 0) or 0) if risk is not None else 0.0
    )
    if streak >= float(getattr(config, "COMPRESS_TARGET_STREAK4", 4) or 4):
        n -= int(getattr(config, "COMPRESS_TARGET_DELTA_STRONG", 2) or 2)
    elif streak >= float(getattr(config, "COMPRESS_TARGET_STREAK2", 2) or 2):
        n -= int(getattr(config, "COMPRESS_TARGET_DELTA_SOFT", 1) or 1)

    dd = peak_to_trough_drawdown_fraction(risk)
    if dd >= float(getattr(config, "COMPRESS_DD_FRAC_HARD", 0.08) or 0.08):
        n -= int(getattr(config, "COMPRESS_TARGET_DD_STEP", 1) or 1)
    elif dd >= float(getattr(config, "COMPRESS_DD_FRAC_SOFT", 0.05) or 0.05):
        n -= int(getattr(config, "COMPRESS_TARGET_DD_STEP", 1) or 1)

    caps = drawdown_compression_caps(risk)
    n = min(n, int(caps.get("max_positions_cap", n) or n))

    floor_t = max(1, int(getattr(config, "COMPRESS_TARGET_MIN_FLOOR", 1) or 1))
    return max(floor_t, n)


def adaptive_soft_limit_open_positions(risk: Optional["RiskManager"]) -> int:
    """
    Stress-adjusted soft exposure band (congestion / score floors tie to this).

    When streak or drawdown compress, pulls the soft ceiling down so congestion logic
    engages earlier — without changing HARD_SAFETY (recovery/orphans still permitted).
    """
    s = soft_limit_open_positions()
    if risk is None:
        return s
    t = target_open_positions()
    if float(getattr(risk.state, "consecutive_losses", 0) or 0) >= float(
        getattr(config, "COMPRESS_SOFT_STREAK_MIN", 2) or 2
    ):
        s = max(t, s - int(getattr(config, "COMPRESS_SOFT_LIMIT_DELTA", 1) or 1))
    dd = peak_to_trough_drawdown_fraction(risk)
    if dd >= float(getattr(config, "COMPRESS_DD_FRAC_SOFT", 0.05) or 0.05):
        s = max(t, s - int(getattr(config, "COMPRESS_SOFT_LIMIT_DELTA", 1) or 1))
    return s


def position_size_compression_multiplier(risk: Optional["RiskManager"]) -> float:
    """Multiply IDR allocation (paper sizing + optional live scaling on Signal)."""
    if risk is None:
        return 1.0
    streak = float(getattr(risk.state, "consecutive_losses", 0) or 0)
    m_streak = 1.0
    if streak >= float(getattr(config, "SIZE_MULT_STREAK4", 4) or 4):
        m_streak = float(getattr(config, "SIZE_MULT_STREAK4_VALUE", 0.52) or 0.52)
    elif streak >= float(getattr(config, "SIZE_MULT_STREAK2", 2) or 2):
        m_streak = float(getattr(config, "SIZE_MULT_STREAK2_VALUE", 0.72) or 0.72)

    dd = peak_to_trough_drawdown_fraction(risk)
    m_dd = 1.0
    if dd >= float(getattr(config, "SIZE_MULT_DD_HARD", 0.08) or 0.08):
        m_dd = float(getattr(config, "SIZE_MULT_DD_HARD_VALUE", 0.65) or 0.65)
    elif dd >= float(getattr(config, "SIZE_MULT_DD_SOFT", 0.05) or 0.05):
        m_dd = float(getattr(config, "SIZE_MULT_DD_SOFT_VALUE", 0.80) or 0.80)

    combined = m_streak * m_dd
    lo = float(getattr(config, "SIZE_MULT_FLOOR", 0.45) or 0.45)
    hi = float(getattr(config, "SIZE_MULT_CAP", 1.0) or 1.0)
    return max(lo, min(hi, combined))


def trade_quality_min_final_score(
    effective_open_count: int,
    *,
    risk: Optional["RiskManager"] = None,
    market_regime: str = "",
    predictive_confidence: float = 0.0,
    trend_direction: str = "",
) -> float:
    """
    Dynamic quality floor (live entries).

    - Crowded book → higher floor
    - Trending regime → slightly lower
    - Volatile regime / loss streak → higher
    - High predictive confidence → slightly lower
    """
    base = float(getattr(config, "TRADE_QUALITY_MIN_FINAL_SCORE", 0.78) or 0.78)
    crowded_n = int(getattr(config, "TRADE_QUALITY_CROWDED_POSITIONS_GT", 3) or 3)
    crowded_min = float(
        getattr(config, "TRADE_QUALITY_MIN_FINAL_SCORE_CROWDED", 0.82) or 0.82
    )
    floor = max(base, crowded_min) if int(effective_open_count) > crowded_n else base

    regime_u = str(market_regime or "").upper()
    td = str(trend_direction or "").lower()
    if td == "down":
        floor += float(getattr(config, "TRADE_QUALITY_FLOOR_BEARISH_DELTA", 0.05) or 0.05)
    elif any(x in regime_u for x in ("TREND", "BULL", "UP")) or td == "up":
        floor += float(getattr(config, "TRADE_QUALITY_FLOOR_TREND_DELTA", -0.03) or -0.03)
    if any(x in regime_u for x in ("VOLATILE", "CHOP", "HIGH_VOL")):
        floor += float(getattr(config, "TRADE_QUALITY_FLOOR_VOLATILE_DELTA", 0.04) or 0.04)

    if risk is not None:
        streak = float(getattr(risk.state, "consecutive_losses", 0) or 0)
        if streak >= 2:
            floor += float(getattr(config, "TRADE_QUALITY_FLOOR_STREAK_DELTA", 0.03) or 0.03)
        dd = peak_to_trough_drawdown_fraction(risk)
        if dd >= float(getattr(config, "COMPRESS_DD_FRAC_SOFT", 0.05) or 0.05):
            floor += 0.02
        caps = drawdown_compression_caps(risk)
        floor += float(caps.get("trade_quality_delta", 0) or 0)

    hi_conf = float(getattr(config, "TRADE_QUALITY_HIGH_CONF_THRESHOLD", 0.65) or 0.65)
    if float(predictive_confidence or 0.0) >= hi_conf:
        floor += float(getattr(config, "TRADE_QUALITY_FLOOR_HIGH_CONF_DELTA", -0.04) or -0.04)

    lo = float(getattr(config, "TRADE_QUALITY_FLOOR_MIN", 0.68) or 0.68)
    hi = float(getattr(config, "TRADE_QUALITY_FLOOR_MAX", 0.88) or 0.88)
    return max(lo, min(hi, floor))


def should_block_standard_entry_for_compression(
    risk: Optional["RiskManager"],
    open_live_count: int,
    *,
    btc_bias: str = "neutral",
) -> tuple[bool, str]:
    """
    When the book already matches the stress-compressed operational target, block
    additional *speculative* scans — unless bullish reserve headroom is available.
    """
    if not bool(getattr(config, "ADAPTIVE_COMPRESSION_ENTRY_CAP_ENABLED", True)):
        return False, ""
    if risk is None:
        return False, ""

    from core.risk.exposure_governance import standard_entry_ceiling, using_bullish_reserve_band

    ceiling, tgt, reserve, _ml_reserved = standard_entry_ceiling(risk=risk, btc_bias=btc_bias)
    if open_live_count >= ceiling:
        return (
            True,
            f"SQ_REJ_EXPOSURE_CEILING open={open_live_count} ceiling={ceiling} "
            f"base={tgt} reserve={reserve} btc={btc_bias}",
        )
    if open_live_count >= tgt:
        if using_bullish_reserve_band(eff=open_live_count, risk=risk, btc_bias=btc_bias):
            return False, ""
        return (
            True,
            f"SQ_REJ_COMPRESSION_CAP open={open_live_count} compressed_target={tgt} "
            f"streak={getattr(risk.state, 'consecutive_losses', 0)}",
        )
    return False, ""
