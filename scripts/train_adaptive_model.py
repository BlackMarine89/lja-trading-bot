#!/usr/bin/env python3
"""Train Jarvis FreqAI v1 adaptive win-probability model (LightGBM)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))


def main() -> int:
    parser = argparse.ArgumentParser(description="Train adaptive ML model (FreqAI v1)")
    parser.add_argument(
        "--max-shadow-rows",
        type=int,
        default=None,
        help="Cap shadow training rows (default from config)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output joblib bundle path",
    )
    parser.add_argument(
        "--incremental",
        action="store_true",
        help="Called from auto-retrain hook (same as full train)",
    )
    args = parser.parse_args()

    try:
        from core.ml.adaptive_model import mark_retrain_complete, train_and_save

        meta = train_and_save(
            output=args.output,
            max_shadow_rows=args.max_shadow_rows,
        )
        mark_retrain_complete(meta)
        print(json.dumps(meta, indent=2))
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        try:
            from core.ml.adaptive_model import mark_retrain_complete

            mark_retrain_complete({"error": str(exc)})
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
