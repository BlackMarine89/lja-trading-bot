#!/usr/bin/env python3
"""
Overnight guardian — monitor live trade quality while operator is away.

Default policy: observe + log + auto-tune backtest only. Never block live entries
unless GUARDIAN_AUTO_SAFE_MODE=1 (off by default — bot keeps trading 24/7).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

WIB = timezone(timedelta(hours=7))
OUT = os.path.join(ROOT, "data", "ops", "overnight_guardian.jsonl")
STATE = os.path.join(ROOT, "data", "ops", "overnight_guardian_state.json")
PID_FILE = os.path.join(ROOT, "data", "ops", "overnight_guardian.pid")
AUTOTUNE_PID = os.path.join(ROOT, "data", "auto_tune", "autotune.pid")
SAFE_FLAG = os.path.join(ROOT, "health", "manual_safe_mode.flag")

# Quality thresholds (session since boot)
MIN_CLOSES_FOR_WR = int(os.getenv("GUARDIAN_MIN_CLOSES", "5") or 5)
WR_FLOOR = float(os.getenv("GUARDIAN_WR_FLOOR", "0.45") or 0.45)
LOSS_STREAK_ALERT = int(os.getenv("GUARDIAN_LOSS_STREAK", "3") or 3)
SESSION_PNL_FLOOR = float(os.getenv("GUARDIAN_SESSION_PNL_FLOOR", "-5.0") or -5.0)
GIVEBACK_RATE_FLOOR = float(os.getenv("GUARDIAN_GIVEBACK_RATE", "0.40") or 0.40)
BAD_STREAK_FOR_SAFE = int(os.getenv("GUARDIAN_BAD_CHECKS_FOR_SAFE", "2") or 2)
GUARDIAN_AUTO_SAFE_MODE = os.getenv("GUARDIAN_AUTO_SAFE_MODE", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)


def _load_state() -> dict[str, Any]:
    if not os.path.isfile(STATE):
        return {}
    try:
        with open(STATE, encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _save_state(st: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(STATE) or ".", exist_ok=True)
    st["updated_at"] = time.time()
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=2)


def _append_log(row: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(OUT) or ".", exist_ok=True)
    with open(OUT, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _bot_running() -> bool:
    try:
        r = subprocess.run(
            ["pgrep", "-f", f"{ROOT}/main.py"],
            capture_output=True,
            text=True,
            check=False,
        )
        return bool(r.stdout.strip())
    except OSError:
        return False


def _autotune_running() -> bool:
    if not os.path.isfile(AUTOTUNE_PID):
        return False
    try:
        pid = int(open(AUTOTUNE_PID, encoding="utf-8").read().strip() or "0")
    except (ValueError, OSError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _start_autotune_burst(hours: float = 2.0) -> bool:
    if _autotune_running():
        return False
    env = os.environ.copy()
    env["AUTO_TUNE_HOURS"] = str(hours)
    env["PATH"] = f"{ROOT}/.venv/bin:{env.get('PATH', '')}"
    try:
        subprocess.Popen(
            ["/bin/bash", os.path.join(ROOT, "scripts", "run_auto_tune_8h.sh")],
            cwd=ROOT,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except OSError:
        return False


def _safe_mode_on() -> bool:
    script = os.path.join(ROOT, "scripts", "safe_mode_on.sh")
    if not os.path.isfile(script):
        return False
    try:
        subprocess.run(["/bin/bash", script], cwd=ROOT, check=False)
        return os.path.isfile(SAFE_FLAG)
    except OSError:
        return False


def assess_quality(snap: dict[str, Any]) -> tuple[str, list[str]]:
    """Return severity: ok | warn | critical and human reasons."""
    reasons: list[str] = []
    closes = int(snap.get("session_closes") or 0)
    wr = snap.get("win_rate")
    streak = int(snap.get("consecutive_losses") or 0)
    pnl = float(snap.get("pnl_sum_usdt") or 0)
    gb_rate = float(snap.get("giveback_rate") or 0)
    losses = int(snap.get("losses") or 0)

    if streak >= LOSS_STREAK_ALERT:
        reasons.append(f"loss_streak={streak}")
    if closes >= MIN_CLOSES_FOR_WR and wr is not None and float(wr) < WR_FLOOR:
        reasons.append(f"win_rate={float(wr):.1%}<{WR_FLOOR:.0%}")
    if closes >= 3 and pnl <= SESSION_PNL_FLOOR:
        reasons.append(f"session_pnl={pnl:.2f}<={SESSION_PNL_FLOOR}")
    if losses >= 3 and gb_rate >= GIVEBACK_RATE_FLOOR:
        reasons.append(f"giveback_rate={gb_rate:.1%}")

    if not reasons:
        return "ok", []
    if streak >= LOSS_STREAK_ALERT + 1 or (
        closes >= MIN_CLOSES_FOR_WR and wr is not None and float(wr) < WR_FLOOR - 0.10
    ):
        return "critical", reasons
    return "warn", reasons


def tick() -> dict[str, Any]:
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    from overnight_quality_monitor import snapshot  # noqa: PLC0415

    snap = snapshot()
    severity, reasons = assess_quality(snap)
    st = _load_state()
    bad_streak = int(st.get("bad_streak") or 0)
    if severity != "ok":
        bad_streak += 1
    else:
        bad_streak = 0

    actions: list[str] = []
    if severity in ("warn", "critical") and not st.get("autotune_triggered_at"):
        if _start_autotune_burst(hours=2.0):
            actions.append("autotune_burst_2h")
            st["autotune_triggered_at"] = time.time()

    closes = int(snap.get("session_closes") or 0)
    if GUARDIAN_AUTO_SAFE_MODE:
        if (
            bad_streak >= BAD_STREAK_FOR_SAFE
            and severity == "critical"
            and closes >= MIN_CLOSES_FOR_WR
            and not os.path.isfile(SAFE_FLAG)
        ):
            if _safe_mode_on():
                actions.append("safe_mode_on")
                st["safe_mode_at"] = time.time()
        if severity == "ok" and os.path.isfile(SAFE_FLAG) and st.get("safe_mode_at"):
            ok_release = int(st.get("ok_streak") or 0) + 1
            st["ok_streak"] = ok_release
            if ok_release >= 2:
                off = os.path.join(ROOT, "scripts", "safe_mode_off.sh")
                if os.path.isfile(off):
                    subprocess.run(["/bin/bash", off], cwd=ROOT, check=False)
                    actions.append("safe_mode_off")
                st.pop("safe_mode_at", None)
                st["ok_streak"] = 0
        else:
            st["ok_streak"] = 0
    elif os.path.isfile(SAFE_FLAG):
        # Operator wants bot trading — guardian must not leave safe mode on.
        off = os.path.join(ROOT, "scripts", "safe_mode_off.sh")
        if os.path.isfile(off):
            subprocess.run(["/bin/bash", off], cwd=ROOT, check=False)
            actions.append("safe_mode_cleared_guardian_policy")
        st.pop("safe_mode_at", None)

    st["bad_streak"] = bad_streak
    st["last_severity"] = severity
    st["last_reasons"] = reasons
    _save_state(st)

    row = {
        "ts": time.time(),
        "ts_wib": datetime.now(tz=WIB).strftime("%Y-%m-%d %H:%M:%S"),
        "severity": severity,
        "reasons": reasons,
        "actions": actions,
        "bot_running": _bot_running(),
        "autotune_running": _autotune_running(),
        "safe_mode": os.path.isfile(SAFE_FLAG),
        "bad_streak": bad_streak,
        "snapshot": {
            "closes": snap.get("session_closes"),
            "wr": snap.get("win_rate"),
            "pnl": snap.get("pnl_sum_usdt"),
            "streak": snap.get("consecutive_losses"),
            "open": snap.get("open_positions"),
            "equity": snap.get("equity"),
        },
    }
    _append_log(row)
    return row


def main() -> None:
    row = tick()
    print(json.dumps(row, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
