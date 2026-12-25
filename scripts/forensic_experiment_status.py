#!/usr/bin/env python3
"""Print forensic experiment progress."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from core.ops.forensic_experiment import load_state, summary


def main() -> int:
    st = load_state()
    s = summary(st)
    print(json.dumps(s, indent=2))
    print()
    print(
        f"Progress: {s['total_closes']}/{s['trade_target']} | "
        f"arm={s['current_arm']} | active={s['active']} completed={s['completed']}"
    )
    print(
        f"trend_only:        n={s['trend_only']['n']} WR={s['trend_only']['wr']}% "
        f"PnL={s['trend_only']['pnl_quote']:+.4f}"
    )
    print(
        f"trend+consensus:   n={s['trend_plus_consensus']['n']} WR={s['trend_plus_consensus']['wr']}% "
        f"PnL={s['trend_plus_consensus']['pnl_quote']:+.4f}"
    )
    print(
        f"blocks: cc+volatile={s['blocks'].get('consensus_volatile', 0)} "
        f"trend_only={s['blocks'].get('consensus_trend_only_arm', 0)} | "
        f"mfe_lock_exits={s['mfe_aggressive_exits']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
