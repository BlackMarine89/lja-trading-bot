#!/usr/bin/env python3
"""Generate PORTFOLIO_INTELLIGENCE_FORENSIC_AUDIT.md from trade history."""

from __future__ import annotations

import json
import os
import sys

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from core.portfolio.pil_forensic import render_forensic_markdown, run_full_forensic_audit  # noqa: E402


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="PIL forensic audit (Phases 3-6)")
    ap.add_argument("--trades", default="", help="Path to trades.jsonl")
    ap.add_argument(
        "--out",
        default=os.path.join(_REPO, os.path.join("laporan", "05_ml_shadow_portfolio", "PORTFOLIO_INTELLIGENCE_FORENSIC_AUDIT.md")),
        help="Markdown output path",
    )
    ap.add_argument("--json", default="", help="Optional JSON dump path")
    args = ap.parse_args()

    report = run_full_forensic_audit(trades_path=args.trades or None)
    md = render_forensic_markdown(report)
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(md)
    print(f"Wrote {args.out}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2, default=str)
        print(f"Wrote {args.json}")
    go = report.get("go_no_go") or {}
    print(f"Recommendation: {go.get('recommendation')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
