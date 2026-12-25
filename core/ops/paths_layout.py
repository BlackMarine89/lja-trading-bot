"""
Canonical directory layout for live / shadow / runtime / archive separation.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable

_REPO = Path(__file__).resolve().parents[2]

# ── Top-level operational zones ─────────────────────────────────────────
DIR_ARCHIVE = _REPO / "archive"
DIR_LIVE = _REPO / "live"
DIR_SHADOW = _REPO / "shadow"
DIR_TRAINING = _REPO / "training"
DIR_BACKTEST = _REPO / "backtest"
DIR_RUNTIME = _REPO / "runtime"
DIR_SNAPSHOTS = _REPO / "snapshots"
DIR_LOGS = _REPO / "logs"
DIR_HEALTH = _REPO / "health"
DIR_DATA = _REPO / "data"
DIR_DATA_LIVE = DIR_DATA / "live"
DIR_DATA_SHADOW = DIR_DATA / "shadow"
DIR_DATA_TRAINING = DIR_DATA / "training"
DIR_DATA_BACKTEST = DIR_DATA / "backtest"

# Isolated dashboard runtime (canonical)
LIVE_RUNTIME_STATE = DIR_DATA_LIVE / "runtime_state.json"
SHADOW_RUNTIME_STATE = DIR_DATA_SHADOW / "runtime_state.json"
SHADOW_PORTFOLIOS_DASHBOARD = DIR_DATA_SHADOW / "shadow_portfolios.json"
SHADOW_POLICY_STATE = DIR_DATA_SHADOW / "policy_state.json"

# Legacy data paths (strategy persistence / migration reads)
LEGACY_RUNTIME_STATE = DIR_DATA / "runtime_state.json"
LEGACY_LIVE_POSITIONS = DIR_DATA / "live_positions.json"
LEGACY_SHADOW_STORE = DIR_DATA / "ml" / "shadow_portfolios.json"

# Runtime sub-zones (active ephemeral state)
RUNTIME_COOLDOWN = DIR_RUNTIME / "cooldown_state"
RUNTIME_HOLD_TIMERS = DIR_RUNTIME / "hold_timers"
RUNTIME_TRAILING = DIR_RUNTIME / "trailing_state"
RUNTIME_ML = DIR_RUNTIME / "ml_runtime"
RUNTIME_SHADOW = DIR_RUNTIME / "shadow_runtime"
RUNTIME_EXEC_CACHE = DIR_RUNTIME / "execution_cache"
RUNTIME_FEATURE_CACHE = DIR_RUNTIME / "feature_cache"
RUNTIME_VETO_CACHE = DIR_RUNTIME / "veto_cache"
RUNTIME_TEMP = DIR_RUNTIME / "temp"
RUNTIME_WS_BUFFER = DIR_RUNTIME / "websocket_buffer"
RUNTIME_SIGNAL_BUFFER = DIR_RUNTIME / "signal_buffer"
RUNTIME_PENDING = DIR_RUNTIME / "pending_actions"
RUNTIME_RECON = DIR_RUNTIME / "reconciliation_cache"
RUNTIME_METADATA = DIR_RUNTIME / "metadata"

STRUCTURED_LOG_DIR = DIR_LOGS / "structured"

ALL_ZONE_DIRS: tuple[Path, ...] = (
    DIR_ARCHIVE,
    DIR_LIVE,
    DIR_SHADOW,
    DIR_TRAINING,
    DIR_BACKTEST,
    DIR_RUNTIME,
    DIR_SNAPSHOTS,
    DIR_LOGS,
    DIR_HEALTH,
    DIR_DATA,
    DIR_DATA_LIVE,
    DIR_DATA_SHADOW,
    DIR_DATA_TRAINING,
    DIR_DATA_BACKTEST,
    RUNTIME_COOLDOWN,
    RUNTIME_HOLD_TIMERS,
    RUNTIME_TRAILING,
    RUNTIME_ML,
    RUNTIME_SHADOW,
    RUNTIME_EXEC_CACHE,
    RUNTIME_FEATURE_CACHE,
    RUNTIME_VETO_CACHE,
    RUNTIME_TEMP,
    RUNTIME_WS_BUFFER,
    RUNTIME_SIGNAL_BUFFER,
    RUNTIME_PENDING,
    RUNTIME_RECON,
    RUNTIME_METADATA,
    STRUCTURED_LOG_DIR,
    DIR_DATA / "ml",
    DIR_DATA / "decision_traces",
    DIR_DATA / "analytics",
    DIR_DATA / "events",
    DIR_DATA / "events" / "created",
    DIR_DATA / "events" / "confirmed",
    DIR_DATA / "events" / "executed",
    DIR_DATA / "events" / "expired",
    DIR_DATA / "events" / "cancelled",
    DIR_DATA / "events" / "learned",
)

# Glob patterns (relative to repo) archived on full dev reset
ARCHIVE_GLOBS: tuple[str, ...] = (
    "logs/*.log",
    "logs/*.log.*",
    "logs/structured/*.log",
    "data/runtime_state.json",
    "data/live/runtime_state.json",
    "data/live/positions.json",
    "data/live/risk_state.json",
    "data/shadow/runtime_state.json",
    "data/shadow/shadow_portfolios.json",
    "data/shadow/policy_state.json",
    "data/position_runtime_state.json",
    "data/live_positions.json",
    "data/live_positions.json.*",
    "data/risk_state.json",
    "data/scanner_watchlist_state.json",
    "data/online_learning_state.json",
    "data/trade_quality_memory.json",
    "data/adaptive_feedback_state.json",
    "data/ml_adaptive_weights.json",
    "data/confidence_calibration.json",
    "data/post_trade_analytics.json",
    "data/pair_prediction_profile.json",
    "data/ml_market_memory.json",
    "data/ml_feature_snapshots.jsonl",
    "data/ml_trade_learning.jsonl",
    "data/ml_weekly_learning_summary.log*",
    "data/trade_history.json",
    "data/trade_exit_events.json",
    "data/trade_history.csv",
    "data/trades.jsonl",
    "data/trade_audit.log",
    "data/daily_summary.json",
    "data/setup_clusters.json",
    "data/pair_execution_intelligence.json",
    "data/equity_curve.csv",
    "data/prediction_accuracy_log.jsonl",
    "data/decision_traces/*.json",
    "data/analytics/*.jsonl",
    "data/ml/*",
    "data/shadow_portfolios.json*",
    "runtime/**/*",
    "snapshots/**/*",
    "health/*.json",
    "capital.json",
    ".pytest_cache/**/*",
)

# Never archive / delete (preserve list)
PRESERVE_RELATIVE: tuple[str, ...] = (
    "data/ml_dataset.csv",
    "data/ml_dataset.parquet",
    "backtest/**",
    "training/datasets/**",
    ".env",
    ".env.example",
    "config.py",
)


def repo_root() -> Path:
    return _REPO


def ensure_directories(extra: Iterable[Path] | None = None) -> list[str]:
    """Create zone directories; returns list of paths created."""
    created: list[str] = []
    for p in list(ALL_ZONE_DIRS) + list(extra or []):
        if not p.exists():
            p.mkdir(parents=True, exist_ok=True)
            gitkeep = p / ".gitkeep"
            if p.is_dir() and not any(p.iterdir()):
                gitkeep.touch(exist_ok=True)
            created.append(str(p))
    return created


def archive_dir_for_reset(ts: str) -> Path:
    return DIR_ARCHIVE / f"pre_reset_{ts}"
