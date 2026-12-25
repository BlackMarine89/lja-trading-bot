#!/usr/bin/env python3
"""
MODE A — Full development environment reset.

Usage:
  python scripts/full_dev_reset.py --dry-run
  python scripts/full_dev_reset.py --reason "cycle_2_clean_slate"
  python scripts/full_dev_reset.py --force   # bypass position safety (dangerous)

STOP THE BOT before running. Live positions cause ABORT unless --force.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))


def main() -> int:
    parser = argparse.ArgumentParser(description="Full dev reset (archive + clean state)")
    parser.add_argument("--dry-run", action="store_true", help="List actions only")
    parser.add_argument("--force", action="store_true", help="Ignore active position safety")
    parser.add_argument("--no-compress", action="store_true", help="Skip tar.gz archive")
    parser.add_argument("--check-exchange", action="store_true", help="Verify exchange balances")
    parser.add_argument("--reason", default="development_cycle", help="Reset reason for metadata")
    args = parser.parse_args()

    engine = None
    if args.check_exchange:
        try:
            from execution import ExecutionEngine

            engine = ExecutionEngine()
        except Exception as e:
            print(f"WARN: could not init engine for exchange check: {e}")

    from core.ops.dev_reset import format_reset_summary, run_full_dev_reset

    report = run_full_dev_reset(
        reason=args.reason,
        dry_run=args.dry_run,
        force=args.force,
        compress=not args.no_compress,
        check_exchange=args.check_exchange,
        engine=engine,
    )

    print(format_reset_summary(report))
    print()
    if report.aborted:
        print("RESET ABORTED — resolve positions or use --force")
        return 2
    if report.ok:
        print(f"Reset OK — archive: {report.archive_path}")
        if report.compress_path:
            print(f"Compressed: {report.compress_path}")
        print(f"Dataset epoch: {report.dataset_epoch}")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
