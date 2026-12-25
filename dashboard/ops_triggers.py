"""
Dashboard-triggered background jobs (walk-forward re-opt, forensic audit, epoch archive).

Jobs run in daemon threads — safe for the zero-API HTML dashboard server.
Optional auth: set DASHBOARD_OPS_TOKEN and send header X-Dashboard-Token.
Without token, POST is allowed only from 127.0.0.1 / ::1.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable

_REPO = Path(__file__).resolve().parents[1]
_OPS_DIR = _REPO / "data" / "dashboard_ops"
_STATE_PATH = _OPS_DIR / "trigger_state.json"

log = logging.getLogger(__name__)

_lock = threading.Lock()
_running: set[str] = set()


def _ensure_dir() -> None:
    _OPS_DIR.mkdir(parents=True, exist_ok=True)


def _load_state() -> dict[str, Any]:
    _ensure_dir()
    if not _STATE_PATH.is_file():
        return {"jobs": {}, "updated_at": 0.0}
    try:
        raw = json.loads(_STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            raw.setdefault("jobs", {})
            return raw
    except (OSError, json.JSONDecodeError):
        pass
    return {"jobs": {}, "updated_at": 0.0}


def _save_state(state: dict[str, Any]) -> None:
    _ensure_dir()
    state["updated_at"] = time.time()
    tmp = _STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, default=str), encoding="utf-8")
    tmp.replace(_STATE_PATH)


def _set_job(job_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    with _lock:
        state = _load_state()
        jobs = state.setdefault("jobs", {})
        prev = jobs.get(job_id) if isinstance(jobs.get(job_id), dict) else {}
        merged = {**prev, **patch, "job_id": job_id, "updated_at": time.time()}
        jobs[job_id] = merged
        _save_state(state)
        return merged


def is_job_running(job_id: str) -> bool:
    with _lock:
        return job_id in _running


def build_ops_status() -> dict[str, Any]:
    state = _load_state()
    jobs = state.get("jobs") if isinstance(state.get("jobs"), dict) else {}

    wf: dict[str, Any] = {}
    try:
        from core.ops.walk_forward_scheduler import load_state as wf_load

        wf = wf_load()
    except Exception:
        pass

    auto_tune: dict[str, Any] = {}
    for name in ("status.json", "walk_forward_result.json", "leaderboard.json"):
        p = _REPO / "data" / "auto_tune" / name
        if p.is_file():
            try:
                auto_tune[name.replace(".json", "")] = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass

    forensic: dict[str, Any] = {}
    fp = _REPO / "data" / "ops" / "forensic_audit_latest.json"
    if fp.is_file():
        try:
            forensic = json.loads(fp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            forensic = {"error": "unreadable forensic_audit_latest.json"}

    with _lock:
        running = sorted(_running)

    return {
        "ts": time.time(),
        "running": running,
        "jobs": jobs,
        "audit_commands": list_forensic_audit_commands(),
        "walk_forward": wf,
        "auto_tune": auto_tune,
        "forensic_summary": {
            "generated_at": forensic.get("generated_at") or forensic.get("ts"),
            "estimates": forensic.get("estimates"),
            "operational": (
                {k: forensic["operational"].get(k) for k in ("restarts", "system_failure_archived")}
                if isinstance(forensic.get("operational"), dict)
                else None
            ),
        }
        if forensic
        else {},
    }


def authorize_client(client_host: str | None, token_header: str | None) -> bool:
    expected = str(os.getenv("DASHBOARD_OPS_TOKEN", "") or "").strip()
    if expected:
        return str(token_header or "").strip() == expected
    host = str(client_host or "").strip()
    return host in ("127.0.0.1", "::1", "localhost")


def _run_wrapped(job_id: str, label: str, fn: Callable[[], dict[str, Any]]) -> None:
    with _lock:
        if job_id in _running:
            return
        _running.add(job_id)

    started = time.time()
    _set_job(
        job_id,
        {
            "label": label,
            "phase": "running",
            "started_at": started,
            "error": None,
            "result": None,
        },
    )
    try:
        result = fn()
        _set_job(
            job_id,
            {
                "phase": "complete",
                "completed_at": time.time(),
                "duration_s": round(time.time() - started, 2),
                "error": None,
                "result": result,
            },
        )
        log.info("[DASH_OPS] %s complete in %.1fs", job_id, time.time() - started)
    except Exception as exc:
        _set_job(
            job_id,
            {
                "phase": "error",
                "completed_at": time.time(),
                "duration_s": round(time.time() - started, 2),
                "error": str(exc)[:500],
                "traceback": traceback.format_exc()[-1200:],
            },
        )
        log.error("[DASH_OPS] %s failed: %s", job_id, exc, exc_info=True)
    finally:
        with _lock:
            _running.discard(job_id)


def trigger_walk_forward(*, force: bool = True) -> dict[str, Any]:
    job_id = "walk_forward_reopt"
    if is_job_running(job_id):
        return {"ok": False, "error": "already_running", "job_id": job_id}

    def _job() -> dict[str, Any]:
        if str(_REPO) not in sys.path:
            sys.path.insert(0, str(_REPO))
        import config
        from core.ops.strategy_auto_tuner import run_walk_forward_reoptimization

        best = run_walk_forward_reoptimization(
            trials=int(getattr(config, "WALK_FORWARD_REOPT_TRIALS", 40) or 40),
            seed=int(getattr(config, "WALK_FORWARD_REOPT_SEED", 42) or 42),
            train_pct=float(getattr(config, "WALK_FORWARD_REOPT_TRAIN_PCT", 0.70) or 0.70),
            min_oos_trades=int(getattr(config, "WALK_FORWARD_REOPT_MIN_OOS_TRADES", 5) or 5),
            auto_apply=bool(getattr(config, "WALK_FORWARD_AUTO_APPLY", False)),
        )
        from dataclasses import asdict

        return {
            "best": asdict(best) if best else None,
            "recommended_env": str(_REPO / "data" / "auto_tune" / "recommended.env"),
        }

    threading.Thread(
        target=_run_wrapped,
        args=(job_id, "Walk-forward re-optimization", _job),
        name="dash-wf-reopt",
        daemon=True,
    ).start()
    return {"ok": True, "job_id": job_id, "phase": "started"}


def _trigger_python_script(
    *,
    job_id: str,
    label: str,
    script: Path,
    args: list[str] | None = None,
    timeout_s: int = 600,
    result_path: Path | None = None,
) -> dict[str, Any]:
    if is_job_running(job_id):
        return {"ok": False, "error": "already_running", "job_id": job_id}

    def _job() -> dict[str, Any]:
        cmd = [sys.executable, str(script), *(args or [])]
        proc = subprocess.run(
            cmd,
            cwd=str(_REPO),
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        summary: dict[str, Any] = {
            "exit_code": proc.returncode,
            "script": str(script),
            "stdout_tail": (proc.stdout or "")[-500:],
        }
        if result_path and result_path.is_file():
            summary["output_path"] = str(result_path)
            if result_path.suffix == ".json":
                try:
                    summary["report"] = json.loads(result_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    summary["report"] = None
            elif result_path.suffix in (".md", ".txt"):
                summary["report_lines"] = len(result_path.read_text(encoding="utf-8").splitlines())
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "")[-800:]
            raise RuntimeError(f"{script.name} exited {proc.returncode}: {tail}")
        return summary

    threading.Thread(
        target=_run_wrapped,
        args=(job_id, label, _job),
        name=f"dash-{job_id}",
        daemon=True,
    ).start()
    return {"ok": True, "job_id": job_id, "phase": "started"}


def trigger_forensic_audit() -> dict[str, Any]:
    return _trigger_python_script(
        job_id="forensic_audit",
        label="Forensic trading audit (epoch compare)",
        script=_REPO / "scripts" / "forensic_trading_audit.py",
        timeout_s=600,
        result_path=_REPO / "data" / "ops" / "forensic_audit_latest.json",
    )


def trigger_sector_rotation_audit() -> dict[str, Any]:
    return _trigger_python_script(
        job_id="sector_rotation_audit",
        label="Sector performance forensic",
        script=_REPO / "scripts" / "sector_rotation_forensic_audit.py",
        timeout_s=120,
        result_path=_REPO / "laporan/02_forensik_komponen/SECTOR_PERFORMANCE_FORENSIC_AUDIT.md",
    )


def trigger_entry_exit_audit() -> dict[str, Any]:
    return _trigger_python_script(
        job_id="entry_exit_audit",
        label="Entry & Exit forensic audit",
        script=_REPO / "scripts" / "entry_exit_forensic_audit.py",
        timeout_s=300,
        result_path=_REPO / "laporan/01_entry_exit/ENTRY_EXIT_FORENSIC_AUDIT.md",
    )


def trigger_portfolio_intel_audit() -> dict[str, Any]:
    return _trigger_python_script(
        job_id="portfolio_intel_audit",
        label="Portfolio Intelligence forensic",
        script=_REPO / "scripts" / "pil_forensic_audit.py",
        timeout_s=300,
        result_path=_REPO / "laporan/05_ml_shadow_portfolio/PORTFOLIO_INTELLIGENCE_FORENSIC_AUDIT.md",
    )


def trigger_exit_mfe_audit() -> dict[str, Any]:
    return _trigger_python_script(
        job_id="exit_mfe_audit",
        label="Exit MFE/MAE analytics",
        script=_REPO / "scripts" / "mfe_mae_audit.py",
        args=["--no-fetch"],
        timeout_s=600,
        result_path=_REPO / "data" / "exit_analytics.json",
    )


def trigger_post_exit_runner_audit() -> dict[str, Any]:
    return _trigger_python_script(
        job_id="post_exit_runner_audit",
        label="POST_EXIT runner summary",
        script=_REPO / "scripts" / "post_exit_runner_audit.py",
        timeout_s=120,
    )


def trigger_entry_feature_edge() -> dict[str, Any]:
    return _trigger_python_script(
        job_id="entry_feature_edge",
        label="Entry feature edge study",
        script=_REPO / "scripts" / "entry_feature_edge.py",
        timeout_s=120,
        result_path=_REPO / "data" / "analytics" / "entry_feature_edge.json",
    )


def list_forensic_audit_commands() -> list[dict[str, Any]]:
    """Dashboard Audit tab — command catalog linked to Laporan PDF ids."""
    return [
        {
            "action": "entry_exit_audit",
            "label": "Entry & Exit Forensic",
            "category": "trade",
            "report_id": "entry_exit",
            "output": "laporan/01_entry_exit/ENTRY_EXIT_FORENSIC_AUDIT.md",
        },
        {
            "action": "sector_rotation_audit",
            "label": "Sector Performance",
            "category": "strategic",
            "report_id": "combined",
            "output": "laporan/02_forensik_komponen/SECTOR_PERFORMANCE_FORENSIC_AUDIT.md",
        },
        {
            "action": "portfolio_intel_audit",
            "label": "Portfolio Intelligence",
            "category": "strategic",
            "report_id": "portfolio_intelligence",
            "output": "laporan/05_ml_shadow_portfolio/PORTFOLIO_INTELLIGENCE_FORENSIC_AUDIT.md",
        },
        {
            "action": "exit_mfe_audit",
            "label": "Exit MFE/MAE (leakage)",
            "category": "trade",
            "report_id": "entry_exit",
            "output": "data/exit_analytics.json",
        },
        {
            "action": "post_exit_runner_audit",
            "label": "POST_EXIT Runner",
            "category": "experiment",
            "report_id": "exit_experiment",
            "output": "data/ops/post_exit_runner.jsonl",
        },
        {
            "action": "entry_feature_edge",
            "label": "Entry feature edge",
            "category": "trade",
            "report_id": "entry_exit",
            "output": "data/analytics/entry_feature_edge.json",
        },
        {
            "action": "forensic_audit",
            "label": "Trading forensic (epoch)",
            "category": "system",
            "report_id": "combined",
            "output": "data/ops/forensic_audit_latest.json",
        },
        {
            "action": "live_history_audit",
            "label": "Live history audit",
            "category": "system",
            "report_id": "combined",
            "output": "data/dashboard_ops/live_history_audit_latest.txt",
        },
    ]


def trigger_live_history_audit() -> dict[str, Any]:
    job_id = "live_history_audit"
    if is_job_running(job_id):
        return {"ok": False, "error": "already_running", "job_id": job_id}

    def _job() -> dict[str, Any]:
        script = _REPO / "scripts" / "audit_live_trading_history.py"
        proc = subprocess.run(
            [sys.executable, str(script)],
            cwd=str(_REPO),
            capture_output=True,
            text=True,
            timeout=120,
        )
        combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        if proc.returncode != 0:
            raise RuntimeError(f"audit_live_trading_history exited {proc.returncode}")
        report_path = _OPS_DIR / "live_history_audit_latest.txt"
        report_path.write_text(combined, encoding="utf-8")
        return {"exit_code": 0, "report_path": str(report_path), "lines": len(combined.splitlines())}

    threading.Thread(
        target=_run_wrapped,
        args=(job_id, "Live history audit", _job),
        name="dash-live-audit",
        daemon=True,
    ).start()
    return {"ok": True, "job_id": job_id, "phase": "started"}


def trigger_epoch_complete(*, note: str = "") -> dict[str, Any]:
    job_id = "epoch_audit_complete"
    if is_job_running(job_id):
        return {"ok": False, "error": "already_running", "job_id": job_id}

    def _job() -> dict[str, Any]:
        if str(_REPO) not in sys.path:
            sys.path.insert(0, str(_REPO))
        from core.analytics.edge_longevity_monitor import load_trades, trade_metrics
        from core.analytics.trade_audit_epoch import (
            complete_audit_cycle,
            load_epoch_state,
            slice_epoch_trades,
        )

        all_trades = load_trades(scope="full_trade", learning_only=True)
        epoch = load_epoch_state()
        trades = slice_epoch_trades(all_trades, epoch)
        metrics = trade_metrics(trades)
        new_state = complete_audit_cycle(
            total_trades_loaded=len(all_trades),
            epoch_metrics=metrics,
            note=note or "dashboard trigger",
        )
        return {
            "epoch": new_state.get("epoch"),
            "archived_trades": metrics.get("n"),
            "trade_skip_count": new_state.get("trade_skip_count"),
        }

    threading.Thread(
        target=_run_wrapped,
        args=(job_id, "Complete audit epoch", _job),
        name="dash-epoch-complete",
        daemon=True,
    ).start()
    return {"ok": True, "job_id": job_id, "phase": "started"}


def trigger_sector_rotation_proof_reset(*, note: str = "") -> dict[str, Any]:
    job_id = "sector_rotation_proof_reset"
    if is_job_running(job_id):
        return {"ok": False, "error": "already_running", "job_id": job_id}

    def _job() -> dict[str, Any]:
        if str(_REPO) not in sys.path:
            sys.path.insert(0, str(_REPO))
        from core.sector_rotation_proof import reset_sector_rotation_proof, sector_proof_progress

        reset_sector_rotation_proof(note=note or "dashboard reset — Phase 2.5 proof window")
        prog = sector_proof_progress()
        # Refresh persisted snapshot so dashboard updates immediately
        try:
            snap_path = _REPO / "data" / "ops" / "sector_rotation.json"
            if snap_path.is_file():
                snap = json.loads(snap_path.read_text(encoding="utf-8"))
                if isinstance(snap, dict):
                    snap.update(
                        {
                            "trade_count_epoch": prog.get("trade_count_epoch"),
                            "proof_epoch": prog.get("epoch"),
                            "proof_ready": prog.get("proof_ready"),
                            "proof_reset_note": prog.get("reset_note"),
                        }
                    )
                    tmp = snap_path.with_suffix(".tmp")
                    tmp.write_text(json.dumps(snap, indent=2), encoding="utf-8")
                    os.replace(tmp, snap_path)
        except Exception:
            pass
        return prog

    threading.Thread(
        target=_run_wrapped,
        args=(job_id, "Reset sector rotation proof window", _job),
        name="dash-sector-proof-reset",
        daemon=True,
    ).start()
    return {"ok": True, "job_id": job_id, "phase": "started"}


def dispatch_trigger(action: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    body = payload if isinstance(payload, dict) else {}
    action = str(action or "").strip().lower()
    if action in ("walk_forward", "walk_forward_reopt", "reopt"):
        return trigger_walk_forward(force=bool(body.get("force", True)))
    if action in ("forensic_audit", "forensic"):
        return trigger_forensic_audit()
    if action in ("entry_exit_audit", "entry_exit"):
        return trigger_entry_exit_audit()
    if action in ("sector_rotation_audit", "sector_audit", "sector_performance"):
        return trigger_sector_rotation_audit()
    if action in ("portfolio_intel_audit", "portfolio_intelligence", "pil_audit"):
        return trigger_portfolio_intel_audit()
    if action in ("exit_mfe_audit", "mfe_mae_audit", "mfe_mae"):
        return trigger_exit_mfe_audit()
    if action in ("post_exit_runner_audit", "post_exit_runner"):
        return trigger_post_exit_runner_audit()
    if action in ("entry_feature_edge", "feature_edge"):
        return trigger_entry_feature_edge()
    if action in ("live_history_audit", "live_audit", "history_audit"):
        return trigger_live_history_audit()
    if action in ("epoch_complete", "epoch_audit", "complete_epoch"):
        return trigger_epoch_complete(note=str(body.get("note") or ""))
    if action in ("sector_rotation_proof_reset", "sector_proof_reset", "reset_sector_proof"):
        return trigger_sector_rotation_proof_reset(note=str(body.get("note") or ""))
    return {"ok": False, "error": f"unknown action: {action}"}
