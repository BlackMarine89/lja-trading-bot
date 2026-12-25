#!/usr/bin/env python3
"""Arm exchange-native TP/SL on Bybit (supervisor / manual CLI)."""
from __future__ import annotations

import argparse
import os
import sys

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

import config  # noqa: E402
from core.exchange.bybit_exchange_sltp import arm_exchange_sltp, exchange_sltp_status  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Arm Bybit exchange TP/SL for open positions")
    parser.add_argument("--force", action="store_true", help="Re-arm even if already armed")
    parser.add_argument("--dry-run", action="store_true", help="Validate only, no orders")
    parser.add_argument("--source", default="cli", help="Audit tag (supervisor, shutdown, cli)")
    args = parser.parse_args()

    if not getattr(config, "EXCHANGE_SLTP_ENABLED", True):
        print("EXCHANGE_SLTP_ENABLED=0 — skipped")
        return 0

    if str(getattr(config, "EXCHANGE_SLTP_ARM_ON_SUPERVISOR", True)).lower() in ("0", "false", "no"):
        if args.source == "supervisor":
            print("EXCHANGE_SLTP_ARM_ON_SUPERVISOR=0 — skipped")
            return 0

    st = exchange_sltp_status()
    if st.get("armed") and not args.force:
        print(f"already armed ({st.get('pair_count', 0)} pairs)")
        return 0

    result = arm_exchange_sltp(source=args.source, dry_run=args.dry_run, force=args.force)
    print(result)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
