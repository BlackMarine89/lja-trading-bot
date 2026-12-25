#!/usr/bin/env python3
"""
Audit live trades: clean history vs system_failure archive vs excluded.

Run: python scripts/audit_live_trading_history.py
"""

from __future__ import annotations

import json
import os
import sys

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from core.execution.exit_failure_classifier import classify_trade_outcome  # noqa: E402
from core.persistence.trade_history_json import (  # noqa: E402
    compute_realized_stats,
    filter_trades_for_trading_history,
    load_system_failure_trade_history,
    load_trade_history_json,
    trade_counts_toward_live_realized_stats,
    trade_counts_toward_trading_history,
)

_TRADES = os.path.join(_REPO, "data", "trades.jsonl")


def _load_jsonl() -> list[dict]:
    rows: list[dict] = []
    with open(_TRADES, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def main() -> int:
    all_rows = _load_jsonl()
    history = load_trade_history_json(clean_only=True)
    raw_history = load_trade_history_json(raw=True)
    archive = load_system_failure_trade_history()

    print("=" * 64)
    print("LIVE TRADING HISTORY AUDIT (clean book only)")
    print("=" * 64)

    live_wallet: list[dict] = []
    clean: list[dict] = []
    system_fail: list[dict] = []
    excluded: list[dict] = []

    for r in all_rows:
        row = {**r, "source": "LIVE", "live_or_shadow": "live"}
        if not trade_counts_toward_live_realized_stats(row):
            if str(r.get("strategy", "")) != "EXCHANGE_RECOVERY" and not str(
                r.get("trade_id", "")
            ).startswith("recv_"):
                pass
            else:
                excluded.append(r)
            continue
        live_wallet.append(r)
        oc = classify_trade_outcome(r)
        if oc["trade_outcome_class"] == "system_failure":
            system_fail.append({**r, **oc})
        elif oc["trade_outcome_class"] == "excluded":
            excluded.append(r)
        else:
            clean.append(r)

    print(f"\n## trades.jsonl — Bybit USDT live wallet scope: {len(live_wallet)}")
    print(f"   clean (trading history):     {len(clean)}")
    print(f"   system_failure (archived):   {len(system_fail)}")
    print(f"   excluded (recovery/other):   {len(excluded)}")

    print("\n## System failures (NOT in trading history)")
    for r in system_fail:
        print(
            f"   • {r.get('trade_id')} {r.get('pair')} {r.get('pnl_pct')}% "
            f"| {r.get('system_failure_reason')} | {r.get('exit_reason')}"
        )

    print(f"\n## trade_history.json")
    print(f"   raw rows on disk:      {len(raw_history)}")
    print(f"   clean history rows:    {len(history)}")
    print(f"   system_failure archive:{len(archive)}")

    bad = [t for t in raw_history if not trade_counts_toward_trading_history(t)]
    if bad:
        print(f"   ⚠ non-clean still in history file: {len(bad)} (run ensure_trading_history_clean)")
    else:
        print("   ✓ history file is clean-only")

    hist_rows = [{**t, "source": "LIVE", "live_or_shadow": "live"} for t in history]
    stats = compute_realized_stats(hist_rows, net_invested_capital=100.0)
    print(f"\n## Realized stats (clean history only)")
    print(f"   trades={stats['total_trades']} win_rate={stats['win_rate']}% "
          f"pnl={stats['total_realized_pnl_quote']:+.4f}")
    print(f"   system_failure_excluded={stats.get('system_failure_excluded', 0)}")

    print("\n## Clean live USDT history")
    for r in clean:
        print(
            f"   ✓ {r.get('trade_id')} {r.get('pair')} {r.get('pnl_pct'):+.4f}% "
            f"| {r.get('exit_reason')}"
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
