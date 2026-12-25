#!/usr/bin/env python3
"""Generate SECTOR_PERFORMANCE_FORENSIC_AUDIT.md from trade history."""

from __future__ import annotations

import json
import os
import sys

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from core.analytics.trade_audit_epoch import load_epoch_state, slice_epoch_trades  # noqa: E402
from core.persistence.trade_history_json import load_trade_history_json  # noqa: E402
from core.portfolio.sector_rotation_forensic import (  # noqa: E402
    render_sector_forensic_markdown,
    run_sector_performance_audit,
)


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Sector performance forensic audit")
    ap.add_argument(
        "--out",
        default=os.path.join(_REPO, "laporan/02_forensik_komponen/SECTOR_PERFORMANCE_FORENSIC_AUDIT.md"),
        help="Markdown output path",
    )
    ap.add_argument("--json", default="", help="Optional JSON dump path")
    ap.add_argument("--all-trades", action="store_true", help="Ignore epoch filter")
    args = ap.parse_args()

    trades = load_trade_history_json()
    if not args.all_trades:
        epoch = load_epoch_state()
        trades = slice_epoch_trades(trades, epoch)

    report = run_sector_performance_audit(trades)
    md = render_sector_forensic_markdown(report)
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(md)
    print(f"Wrote {args.out}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2, default=str)
        print(f"Wrote {args.json}")
    print(f"Proof ready: {report.get('proof_ready')} ({report.get('trade_count')} trades)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
