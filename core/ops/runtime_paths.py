"""
Canonical runtime file paths — live vs shadow vs legacy.

Dashboard and ops code should import paths from here (not hard-coded ``data/runtime_state.json``).
"""

from __future__ import annotations

from pathlib import Path

from core.ops.paths_layout import DIR_DATA, DIR_DATA_LIVE, DIR_DATA_SHADOW, DIR_LOGS, repo_root

# ── Live operational runtime ────────────────────────────────────────────
LIVE_RUNTIME_STATE = DIR_DATA_LIVE / "runtime_state.json"
LIVE_POSITIONS = DIR_DATA_LIVE / "positions.json"
LIVE_RISK_STATE = DIR_DATA_LIVE / "risk_state.json"

# ── Shadow experimentation runtime ────────────────────────────────────────
SHADOW_RUNTIME_STATE = DIR_DATA_SHADOW / "runtime_state.json"
SHADOW_PORTFOLIOS_DASHBOARD = DIR_DATA_SHADOW / "shadow_portfolios.json"
SHADOW_POLICY_STATE = DIR_DATA_SHADOW / "policy_state.json"

# Canonical ML persistence (strategy) — dashboard may mirror read-only snapshot
SHADOW_STORE_ML = DIR_DATA / "ml" / "shadow_portfolios.json"
SHADOW_STORE_LEGACY = DIR_DATA / "shadow_portfolios.json"

# ── Legacy monolithic dashboard (deprecated — read-only migration) ────────
LEGACY_RUNTIME_STATE = DIR_DATA / "runtime_state.json"
LEGACY_LIVE_DASHBOARD = repo_root() / "live" / "runtime_dashboard.json"
LEGACY_BUS_SHADOW = repo_root() / "shadow" / "shadow_runtime.json"

# ── Observability ─────────────────────────────────────────────────────────
RUNTIME_ISOLATION_LOG = DIR_LOGS / "runtime_isolation.log"

# Env overrides (Streamlit / tests)
ENV_LIVE_RUNTIME_PATH = "LIVE_RUNTIME_STATE_PATH"
ENV_SHADOW_RUNTIME_PATH = "SHADOW_RUNTIME_STATE_PATH"
ENV_LEGACY_RUNTIME_PATH = "RUNTIME_STATE_PATH"


def ensure_runtime_dirs() -> None:
    DIR_DATA_LIVE.mkdir(parents=True, exist_ok=True)
    DIR_DATA_SHADOW.mkdir(parents=True, exist_ok=True)
    DIR_LOGS.mkdir(parents=True, exist_ok=True)


def resolve_live_runtime_path(explicit: str | Path | None = None) -> Path:
    import os

    if explicit:
        return Path(explicit).expanduser()
    env = (os.environ.get(ENV_LIVE_RUNTIME_PATH) or "").strip()
    if env:
        return Path(env).expanduser()
    legacy = (os.environ.get(ENV_LEGACY_RUNTIME_PATH) or "").strip()
    if legacy:
        return Path(legacy).expanduser()
    return LIVE_RUNTIME_STATE


def resolve_shadow_runtime_path(explicit: str | Path | None = None) -> Path:
    import os

    if explicit:
        return Path(explicit).expanduser()
    env = (os.environ.get(ENV_SHADOW_RUNTIME_PATH) or "").strip()
    if env:
        return Path(env).expanduser()
    return SHADOW_RUNTIME_STATE
