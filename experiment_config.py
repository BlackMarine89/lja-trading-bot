"""
Experiment phase control — affinity routing rollout (Bybit USDT spot).

Phase A: TREND-only baseline with MFE profit lock.
Phase B: full pair-affinity strategy routing.
OFF:    legacy regime→strategy flat mapping (affinity engine bypassed).

Daily trade caps are disabled; live entry limits use portfolio/risk gates only.
"""

from __future__ import annotations

EXPERIMENT_CONFIG: dict = {
    "phase": "A",  # 'A' = TREND only | 'B' = affinity routing | 'OFF' = legacy
    "phase_a_trade_limit": 50,
    "phase_b_trade_limit": 50,
    "mfe_profit_lock_pct": 0.005,  # 0.5% MFE → tighten SL to breakeven + 0.2%
    # Phase B: block noisy/choppy types; allow UNKNOWN + HIGH_VOL_BREAK (most alts classify UNKNOWN).
    "consensus_cont_blocked_types": ["VOLATILE_MEME", "CHOPPY_LOW"],
    "consensus_cont_allowed_types": [
        "TRENDING_CLEAN",
        "UNKNOWN",
        "HIGH_VOL_BREAK",
    ],
}
