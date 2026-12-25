"""
Startup health checks — integrity, stale feeds, candle gaps. Fail → SAFE MODE (no trading).
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import config
from core.ops.engine_metadata import load_metadata
from core.ops.paths_layout import DIR_DATA, DIR_HEALTH, repo_root
from core.ops.structured_logging import log_event

log = logging.getLogger(__name__)


@dataclass
class HealthCheckResult:
    name: str
    ok: bool
    detail: str = ""


@dataclass
class HealthReport:
    ok: bool
    checks: list[HealthCheckResult] = field(default_factory=list)
    safe_mode: bool = False
    trading_allowed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "safe_mode": self.safe_mode,
            "trading_allowed": self.trading_allowed,
            "checks": [
                {"name": c.name, "ok": c.ok, "detail": c.detail} for c in self.checks
            ],
            "ts": time.time(),
            "engine_version": load_metadata().get("ENGINE_VERSION"),
        }


def _parse_json(path: Path) -> tuple[bool, str]:
    if not path.is_file():
        return True, "missing_ok"
    try:
        with open(path, encoding="utf-8") as f:
            json.load(f)
        return True, "ok"
    except (OSError, json.JSONDecodeError) as e:
        return False, str(e)


def check_state_integrity() -> list[HealthCheckResult]:
    root = repo_root()
    critical = [
        "data/live_positions.json",
        "data/risk_state.json",
        "data/live/runtime_state.json",
        "data/shadow/runtime_state.json",
        "data/ml/shadow_portfolios.json",
    ]
    results: list[HealthCheckResult] = []
    for rel in critical:
        ok, detail = _parse_json(root / rel)
        results.append(HealthCheckResult(f"json:{rel}", ok, detail))
    return results


def check_websocket_stale(engine: Any | None, *, max_age_s: float = 120.0) -> HealthCheckResult:
    last = 0.0
    if engine is not None:
        last = float(getattr(engine, "_last_market_tick_ts", 0) or 0)
    if last <= 0:
        return HealthCheckResult("websocket_stale", True, "no_tick_tracker")
    age = time.time() - last
    ok = age <= max_age_s
    return HealthCheckResult(
        "websocket_stale",
        ok,
        f"age_s={age:.0f} max={max_age_s:.0f}",
    )


def check_candle_gap(pair: str = "BTC/IDR", *, max_stale_s: float = 900.0) -> HealthCheckResult:
    """Best-effort: fetch one candle and verify recency."""
    try:
        import data as d

        rows = d.fetch_ohlcv(pair, getattr(config, "TIMEFRAME_PRIMARY", "15m"), 3)
        if rows is None or len(rows) < 1:
            return HealthCheckResult("candle_gap", False, "no_rows")
        last_ts = float(rows.iloc[-1].name) if hasattr(rows.iloc[-1], "name") else 0
        if last_ts > 1e12:
            last_ts /= 1000.0
        age = time.time() - last_ts if last_ts > 0 else 0
        ok = age <= max_stale_s
        return HealthCheckResult("candle_gap", ok, f"pair={pair} age_s={age:.0f}")
    except Exception as e:
        return HealthCheckResult("candle_gap", True, f"bypass:{e}")


def check_exchange_sync(engine: Any | None) -> HealthCheckResult:
    mode = str(getattr(config, "TRADING_MODE", "paper")).lower()
    if mode != "live" or engine is None:
        return HealthCheckResult("exchange_sync", True, "paper_skip")
    try:
        bal = engine.get_balance()
        ok = float(bal or 0) >= 0
        return HealthCheckResult("exchange_sync", ok, f"balance={bal}")
    except Exception as e:
        return HealthCheckResult("exchange_sync", False, str(e))


def run_startup_validation(
    engine: Any | None = None,
    *,
    require_exchange: bool | None = None,
) -> HealthReport:
    checks: list[HealthCheckResult] = []
    checks.extend(check_state_integrity())
    checks.append(check_websocket_stale(engine))
    if bool(getattr(config, "HEALTH_CHECK_CANDLE_GAP", True)):
        checks.append(check_candle_gap(str(getattr(config, "BTC_PAIR", "BTC/IDR"))))
    if require_exchange is None:
        require_exchange = str(getattr(config, "TRADING_MODE", "paper")).lower() == "live"
    if require_exchange:
        checks.append(check_exchange_sync(engine))

    ok = all(c.ok for c in checks)
    safe = not ok
    report = HealthReport(
        ok=ok,
        checks=checks,
        safe_mode=safe,
        trading_allowed=ok and not bool(getattr(config, "SAFE_MODE", False)),
    )

    DIR_HEALTH.mkdir(parents=True, exist_ok=True)
    try:
        path = DIR_HEALTH / "last_integrity.json"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(report.to_dict(), f, indent=2)
    except OSError:
        pass

    log_event(
        "health",
        "startup_validation",
        f"ok={ok} safe_mode={safe}",
        failed=",".join(c.name for c in checks if not c.ok) or "-",
    )
    if safe:
        log.warning("[HEALTH] SAFE MODE — integrity check failed")
    return report


def apply_safe_mode(engine: Any, report: HealthReport) -> None:
    setattr(engine, "_safe_mode_trading_blocked", report.safe_mode)
    setattr(engine, "_health_report", report.to_dict())
