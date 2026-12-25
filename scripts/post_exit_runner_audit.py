#!/usr/bin/env python3
"""Summarize POST_EXIT_RUNNER live audit — runner after exit."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from core.analytics.post_exit_runner import build_audit_summary  # noqa: E402
from core.ops.exit_tuning_experiment import dashboard_snapshot  # noqa: E402


def main() -> int:
    summary = build_audit_summary()
    tuning = dashboard_snapshot()
    print(json.dumps({"post_exit_runner": summary, "exit_tuning": tuning}, indent=2, default=str))
    if summary.get("ready"):
        print(
            f"\nRunner ≥2% after exit: {summary.get('runner_2pct_rate_pct')}% "
            f"| Winner left on table: {summary.get('winner_left_on_table')} "
            f"({summary.get('winner_left_on_table_pct')}%)"
        )
    else:
        print(f"\n{summary.get('message', 'pending')}")
    print(
        f"\nExit tuning: trailing_disabled={tuning.get('trailing_disabled_now')} "
        f"closes={tuning.get('closes')}/{tuning.get('target')}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
