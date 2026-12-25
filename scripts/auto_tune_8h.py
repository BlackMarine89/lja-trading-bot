#!/usr/bin/env python3
"""8-hour strategy auto-tune — random search walk-forward."""

from __future__ import annotations

import argparse
import logging
import os
import sys

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

os.chdir(_REPO)


def main() -> int:
    parser = argparse.ArgumentParser(description="Jarvis 8h strategy auto-tune")
    parser.add_argument("--hours", type=float, default=8.0, help="Duration in hours")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--pairs",
        nargs="*",
        default=None,
        help="Pairs to evaluate (default: FALLBACK_PAIRS)",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(
                os.path.join(_REPO, "logs", "auto_tune_8h.log"),
                encoding="utf-8",
            ),
        ],
    )

    from core.ops.strategy_auto_tuner import run_search_loop

    duration_s = max(300.0, float(args.hours) * 3600.0)
    best = run_search_loop(
        duration_s=duration_s,
        seed=int(args.seed),
        pairs=args.pairs,
    )
    return 0 if best else 1


if __name__ == "__main__":
    raise SystemExit(main())
