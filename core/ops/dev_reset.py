"""
Full development environment reset — archive first, then rebuild clean active state.

Safe: aborts when live exchange positions or pending orders detected (unless forced).
Idempotent: re-running on clean tree is a no-op archive of empty dirs + default re-seed.
"""

from __future__ import annotations

import json
import os
import shutil
import tarfile
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import config
from core.ops.engine_metadata import bump_dataset_epoch, ensure_metadata_exists, persist_metadata
from core.ops.paths_layout import (
    ARCHIVE_GLOBS,
    DIR_DATA,
    PRESERVE_RELATIVE,
    archive_dir_for_reset,
    ensure_directories,
    repo_root,
)

# ── Default empty active state (recreated after reset) ───────────────────

DEFAULT_LIVE_POSITIONS: list[Any] = []
DEFAULT_RISK_STATE: dict[str, Any] = {
    "open_positions": 0,
    "consecutive_losses": 0,
    "current_capital": 0.0,
    "live_peak_capital": 0.0,
    "shadow_peak_capital": 0.0,
    "daily_pnl": 0.0,
    "last_reset_epoch": 0,
}
DEFAULT_RUNTIME_STATE: dict[str, Any] = {
    "cycle": 0,
    "mode": str(getattr(config, "TRADING_MODE", "paper")),
    "reset_marker": True,
    "shadow_portfolios": [],
    "policy_rankings": [],
    "ml_learning": {},
}
def _fresh_shadow_store() -> dict[str, Any]:
    try:
        from core.ml.shadow_policy_manager import POLICY_IDS
        from core.ml import shadow_portfolio_engine as spe

        store = spe._default_store()
        for pid in POLICY_IDS:
            store["portfolios"][pid] = spe._empty_portfolio(pid)
        store["reset_by"] = "dev_reset"
        return store
    except Exception:
        return {
            "version": 2,
            "schema": "shadow_portfolios_v2",
            "updated_at": time.time(),
            "portfolios": {},
        }
DEFAULT_ONLINE_LEARNING: dict[str, Any] = {
    "version": 1,
    "trap_soft_adj": 0.0,
    "continuation_penalty_mult": 1.0,
    "shadow_close_count": 0,
    "shadow_closes": [],
    "history": [],
}
DEFAULT_CAPITAL: dict[str, Any] = {
    "starting_capital": float(getattr(config, "PAPER_STARTING_BALANCE_QUOTE", 10_000_000)),
    "current_equity": float(getattr(config, "PAPER_STARTING_BALANCE_QUOTE", 10_000_000)),
    "note": "reset_by_dev_reset",
}


@dataclass
class ResetReport:
    ok: bool
    aborted: bool
    abort_reason: str = ""
    archive_path: str = ""
    archived_files: list[str] = field(default_factory=list)
    reset_files: list[str] = field(default_factory=list)
    preserved: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    dataset_epoch: int = 0
    compress_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "aborted": self.aborted,
            "abort_reason": self.abort_reason,
            "archive_path": self.archive_path,
            "archived_count": len(self.archived_files),
            "reset_count": len(self.reset_files),
            "preserved": self.preserved,
            "warnings": self.warnings,
            "dataset_epoch": self.dataset_epoch,
            "compress_path": self.compress_path,
            "archived_files": self.archived_files[:200],
            "reset_files": self.reset_files,
        }


def _is_preserved(rel: str) -> bool:
    rel = rel.replace("\\", "/")
    for pat in PRESERVE_RELATIVE:
        pat = pat.replace("\\", "/")
        if pat.endswith("/**"):
            if rel.startswith(pat[:-3]):
                return True
        elif rel == pat or rel.endswith("/" + pat):
            return True
    return False


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = _mkstemp(path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1  # ownership transferred
            json.dump(data, f, indent=2, default=str)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise


def _mkstemp(parent: Path) -> tuple[int, str]:
    return tempfile.mkstemp(prefix=".reset_", suffix=".json", dir=parent)


def check_position_safety(
    *,
    check_exchange: bool = False,
    engine: Any = None,
) -> tuple[bool, list[str]]:
    """
    Returns (safe_to_reset, messages).
    Unsafe when live positions or pending orders exist.
    """
    messages: list[str] = []
    root = repo_root()
    live_path = root / "data" / "live_positions.json"
    open_live: list[dict[str, Any]] = []

    if live_path.is_file():
        try:
            with open(live_path, encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, list):
                open_live = [p for p in raw if isinstance(p, dict)]
            elif isinstance(raw, dict) and isinstance(raw.get("positions"), list):
                open_live = [p for p in raw["positions"] if isinstance(p, dict)]
        except (OSError, json.JSONDecodeError) as e:
            messages.append(f"live_positions.json unreadable: {e}")

    active = []
    pending_orders = []
    for p in open_live:
        qty = float(p.get("real_qty") or p.get("qty") or 0)
        if qty > 1e-12:
            active.append(p)
        if p.get("pending"):
            pending_orders.append(p)

    if active:
        pairs = ", ".join(str(p.get("pair", "?")) for p in active[:8])
        messages.append(f"ABORT: {len(active)} active live position(s): {pairs}")
    if pending_orders:
        messages.append(f"ABORT: {len(pending_orders)} pending order(s) in live_positions.json")

    mode = str(getattr(config, "TRADING_MODE", "paper")).lower()
    if check_exchange and mode == "live" and engine is not None:
        try:
            balances = engine.fetch_all_balances() if hasattr(engine, "fetch_all_balances") else {}
            crypto = balances.get("crypto") or {}
            for asset, amt in crypto.items():
                if float(amt or 0) > 1e-8 and str(asset).upper() not in ("IDR",):
                    messages.append(f"ABORT: exchange balance {asset}={amt}")
        except Exception as e:
            messages.append(f"WARN: exchange balance check failed: {e}")

    safe = not any(m.startswith("ABORT:") for m in messages)
    return safe, messages


def _collect_archive_paths() -> list[Path]:
    root = repo_root()
    found: list[Path] = []
    seen: set[str] = set()
    for pattern in ARCHIVE_GLOBS:
        for p in root.glob(pattern):
            if not p.is_file():
                continue
            rel = str(p.relative_to(root)).replace("\\", "/")
            if _is_preserved(rel):
                continue
            key = str(p.resolve())
            if key in seen:
                continue
            seen.add(key)
            found.append(p)
    return sorted(found)


def _archive_files(paths: list[Path], archive_root: Path) -> list[str]:
    archived: list[str] = []
    root = repo_root()
    for src in paths:
        rel = src.relative_to(root)
        dest = archive_root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            if src.exists():
                shutil.move(str(src), str(dest))
                archived.append(str(rel))
        except OSError as e:
            archived.append(f"FAILED:{rel}:{e}")
    return archived


def _compress_archive(archive_root: Path) -> str | None:
    if not archive_root.is_dir():
        return None
    out = archive_root.with_suffix(".tar.gz")
    try:
        with tarfile.open(out, "w:gz") as tar:
            tar.add(archive_root, arcname=archive_root.name)
        return str(out)
    except OSError:
        return None


def _seed_defaults(report: ResetReport) -> None:
    root = repo_root()
    seeds: list[tuple[Path, Any]] = [
        (root / "data" / "live_positions.json", DEFAULT_LIVE_POSITIONS),
        (root / "data" / "live_positions.json.shadow.json", DEFAULT_LIVE_POSITIONS),
        (root / "data" / "risk_state.json", DEFAULT_RISK_STATE),
        (root / "data" / "runtime_state.json", DEFAULT_RUNTIME_STATE),
        (root / "data" / "live" / "runtime_state.json", {**DEFAULT_RUNTIME_STATE, "runtime_type": "live", "owner": "LiveRuntimeManager"}),
        (root / "data" / "shadow" / "runtime_state.json", {
            "schema_version": 1,
            "runtime_type": "shadow",
            "owner": "ShadowRuntimeManager",
            "shadow_portfolios": [],
            "policy_rankings": [],
            "shadow_positions": [],
            "ml_learning": {},
        }),
        (root / "data" / "position_runtime_state.json", {}),
        (root / "data" / "ml" / "shadow_portfolios.json", _fresh_shadow_store()),
        (root / "data" / "online_learning_state.json", DEFAULT_ONLINE_LEARNING),
        (root / "data" / "trade_quality_memory.json", {"trades": [], "version": 1}),
        (root / "data" / "adaptive_feedback_state.json", {"version": 1, "history": []}),
        (root / "data" / "ml_adaptive_weights.json", {"version": 1, "weights": {}}),
        (root / "data" / "scanner_watchlist_state.json", {"pairs": [], "updated_at": 0}),
        (root / "data" / "ml" / "pair_intelligence.json", {"version": 1, "pairs": {}}),
        (root / "data" / "ml" / "regime_learning.json", {"version": 1, "regimes": {}}),
        (root / "capital.json", DEFAULT_CAPITAL),
        (root / "health" / "last_integrity.json", {"ok": True, "fresh_reset": True}),
    ]
    for path, data in seeds:
        try:
            _atomic_write_json(path, data)
            report.reset_files.append(str(path.relative_to(root)))
        except OSError as e:
            report.warnings.append(f"seed failed {path}: {e}")

    # Empty jsonl / logs placeholders
    for rel in (
        "data/ml/missed_opportunities.jsonl",
        "data/ml/shadow_missed_opportunities.jsonl",
        "data/analytics/missed_edge.jsonl",
    ):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if not p.exists():
            p.write_text("", encoding="utf-8")
            report.reset_files.append(rel)


def run_full_dev_reset(
    *,
    reason: str = "development_cycle",
    dry_run: bool = False,
    force: bool = False,
    compress: bool = True,
    check_exchange: bool = False,
    engine: Any = None,
) -> ResetReport:
    """
    Execute MODE A full development reset.

    Phases: safety check → archive → wipe active → seed defaults → bump epoch → report.
    """
    report = ResetReport(ok=False, aborted=False)
    root = repo_root()
    report.preserved = list(PRESERVE_RELATIVE)

    safe, safety_msgs = check_position_safety(check_exchange=check_exchange, engine=engine)
    report.warnings.extend(safety_msgs)
    if not safe and not force and not dry_run:
        report.aborted = True
        report.abort_reason = "; ".join(m for m in safety_msgs if m.startswith("ABORT:"))
        return report
    if not safe and dry_run:
        report.warnings.append("DRY_RUN would ABORT without --force (active positions)")

    if force and not safe:
        report.warnings.append("FORCE applied — reset proceeded despite active positions")

    ts = time.strftime("%Y%m%d_%H%M%S")
    archive_root = archive_dir_for_reset(ts)
    report.archive_path = str(archive_root)

    paths = _collect_archive_paths()
    if dry_run:
        report.archived_files = [str(p.relative_to(root)) for p in paths]
        report.ok = True
        report.warnings.append("DRY_RUN — no files moved or reset")
        return report

    ensure_directories()
    archive_root.mkdir(parents=True, exist_ok=True)
    report.archived_files = _archive_files(paths, archive_root)

    # Clear runtime zone directories (contents only)
    from core.ops.paths_layout import ALL_ZONE_DIRS, DIR_RUNTIME, DIR_SNAPSHOTS

    for zone in (DIR_RUNTIME, DIR_SNAPSHOTS):
        if zone.exists():
            for child in zone.rglob("*"):
                if child.is_file() and child.name != ".gitkeep":
                    try:
                        child.unlink()
                        report.reset_files.append(str(child.relative_to(root)))
                    except OSError:
                        pass

    _seed_defaults(report)
    meta = bump_dataset_epoch(reset_reason=reason)
    report.dataset_epoch = int(meta.get("DATASET_EPOCH") or 0)
    ensure_metadata_exists()

    if compress:
        cp = _compress_archive(archive_root)
        if cp:
            report.compress_path = cp

    # Write report into archive
    try:
        report_path = archive_root / "reset_report.json"
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report.to_dict(), f, indent=2, default=str)
        md = archive_root / "RESET_SUMMARY.md"
        md.write_text(format_reset_summary(report), encoding="utf-8")
    except OSError as e:
        report.warnings.append(f"report write failed: {e}")

    report.ok = True
    return report


def format_reset_summary(report: ResetReport) -> str:
    lines = [
        "# Development Reset Summary",
        "",
        f"- **OK:** {report.ok}",
        f"- **Aborted:** {report.aborted}",
        f"- **Reason:** {report.abort_reason or 'n/a'}",
        f"- **Archive:** `{report.archive_path}`",
        f"- **Compressed:** `{report.compress_path or 'n/a'}`",
        f"- **Files archived:** {len(report.archived_files)}",
        f"- **Files re-seeded:** {len(report.reset_files)}",
        f"- **Dataset epoch:** {report.dataset_epoch}",
        "",
        "## Preserved",
        "",
    ]
    for p in report.preserved:
        lines.append(f"- `{p}`")
    if report.warnings:
        lines.extend(["", "## Warnings", ""])
        for w in report.warnings:
            lines.append(f"- {w}")
    return "\n".join(lines)
