#!/usr/bin/env python3
"""
CONSENSUS_REJECTION_FORENSIC_V1 — last-N candidate reject attribution.

Reads persisted rows from data/live/consensus_forensic.jsonl (live bot) or
replays screening across the watchlist (dry-run).

Usage:
  python scripts/consensus_rejection_forensic.py
  python scripts/consensus_rejection_forensic.py --last 100
  python scripts/consensus_rejection_forensic.py --replay --max-pairs 30
  python scripts/consensus_rejection_forensic.py --json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

_REPO = Path(__file__).resolve().parents[1]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

import config  # noqa: E402
from core.intelligence.consensus_rejection_forensic import (  # noqa: E402
    build_forensic_row,
    format_forensic_table,
    read_recent_forensic,
    reject_reason_summary,
)
from core.intelligence.execution_gate_forensic import format_blocked_by_lines  # noqa: E402


def _replay_screen(*, max_pairs: int, skip_warmup: bool) -> list[dict[str, Any]]:
    import main as main_mod
    from strategy import get_btc_bias, get_last_entry_analysis

    if skip_warmup:
        main_mod._BOT_START_TIME = time.time() - 99999

    from core.analysis.market_scanner import scan_market_for_watchlist
    from core.intelligence.consensus_signal_fallback import diagnose_consensus_fallback_sltp
    from core.risk.exposure_governance import effective_exposure_count
    from execution import ExecutionEngine
    from core.risk.risk import RiskManager

    engine = ExecutionEngine()
    engine._mce_by_pair = {}
    engine._decision_by_pair = {}
    engine._scanner_dashboard = {}
    engine._trading_enabled = True
    engine._warmup_until = 0.0
    risk = RiskManager()
    health = main_mod.ApiHealthMonitor()

    try:
        import data as d

        df_btc = d.fetch_ohlcv(config.BTC_PAIR, config.TIMEFRAME_TREND, limit=120)
        df_btc_1h = d.fetch_ohlcv(config.BTC_PAIR, config.TIMEFRAME_PRIMARY, limit=120)
        btc_bias = get_btc_bias(df_btc, df_btc_1h) if df_btc is not None else "neutral"
    except Exception:
        btc_bias = "neutral"

    equity = float(getattr(getattr(risk, "state", None), "current_capital", 0) or 0)
    protected = list(config.FALLBACK_PAIRS)
    protected.extend(
        config.normalize_pair(getattr(p, "pair", "") or "")
        for p in (getattr(engine, "open_positions", []) or [])
        if getattr(p, "pair", None)
    )

    scan = scan_market_for_watchlist(
        risk=risk,
        btc_bias=btc_bias,
        protected_pairs=protected,
        equity_quote=equity,
    )
    watchlist = [config.normalize_pair(p) for p in (scan.get("watchlist") or []) if p]
    pairs = watchlist[: max(1, int(max_pairs))]

    rows: list[dict[str, Any]] = []
    for pair in pairs:
        try:
            cand = main_mod._evaluate_pair(
                pair, engine, risk, health, btc_bias, defer_commit=True
            )
            dt = (getattr(engine, "_decision_by_pair", {}) or {}).get(pair) or {}
            ea = dict(get_last_entry_analysis() or {})
            if str(ea.get("pair") or "").upper() != str(pair).upper():
                ea = {}
            qualified = isinstance(cand, dict) and bool(cand.get("pair"))

            fb_diag: dict[str, Any] | None = None
            if (
                not qualified
                and dt.get("proceed_to_signal")
                and float(dt.get("consensus_score") or 0)
                >= float(getattr(config, "CONSENSUS_FALLBACK_MIN_SCORE", 58.0))
            ):
                try:
                    import data as d

                    df_p = d.fetch_ohlcv(pair, config.TIMEFRAME_PRIMARY, limit=120)
                    price = float(cand.get("current_price_quote") or 0) if cand else 0.0
                    if price <= 0 and df_p is not None and len(df_p):
                        price = float(df_p["close"].iloc[-1])
                    fb_diag = diagnose_consensus_fallback_sltp(
                        pair=pair,
                        df_primary=df_p,
                        current_price_quote=price,
                        decision_ctx=dt,
                        regime=str(dt.get("regime") or ""),
                        atr_pct=float((dt.get("components") or {}).get("atr_pct") or 0),
                    )
                except Exception as exc:
                    fb_diag = {"reject": str(exc)}

            row = build_forensic_row(
                pair=pair,
                trace=dt,
                btc_bias=btc_bias,
                entry_analysis=ea,
                qualified=qualified,
                fallback_diag=fb_diag,
                signal=cand.get("signal") if isinstance(cand, dict) else None,
                extra={"source": "replay", "effective_open": effective_exposure_count(risk=risk, engine=engine)},
            )
            rows.append(row)
        except Exception as exc:
            rows.append(
                build_forensic_row(
                    pair=pair,
                    trace={},
                    btc_bias=btc_bias,
                    qualified=False,
                    extra={"source": "replay", "reject_reason": "ERROR", "error": str(exc)},
                )
            )

    rows.sort(key=lambda r: (-float(r.get("consensus") or 0), str(r.get("pair") or "")))
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="CONSENSUS_REJECTION_FORENSIC_V1")
    parser.add_argument("--last", type=int, default=100, help="Rows to show (from disk or replay)")
    parser.add_argument("--replay", action="store_true", help="Dry-run screen instead of disk log")
    parser.add_argument("--max-pairs", type=int, default=25, help="Pairs to screen when --replay")
    parser.add_argument("--json", action="store_true", help="JSON output")
    parser.add_argument("--no-skip-warmup", action="store_true")
    args = parser.parse_args()

    if args.replay:
        rows = _replay_screen(max_pairs=args.max_pairs, skip_warmup=not args.no_skip_warmup)
        source = "replay"
    else:
        rows = read_recent_forensic(args.last)
        source = "disk"
        if not rows:
            print("No disk forensic rows — running one replay cycle...")
            rows = _replay_screen(max_pairs=args.max_pairs, skip_warmup=not args.no_skip_warmup)
            source = "replay_fallback"

    rows = rows[-args.last :]
    summary = reject_reason_summary(rows)

    payload = {
        "version": "CONSENSUS_REJECTION_FORENSIC_V1",
        "source": source,
        "n": len(rows),
        "reject_summary": summary,
        "rows": rows,
    }

    if args.json:
        print(json.dumps(payload, indent=2, default=str))
        return 0

    print("=" * 88)
    print("CONSENSUS_REJECTION_FORENSIC_V1")
    print("=" * 88)
    print(f"source={source} | rows={len(rows)} | btc from latest eval")
    print()
    print(format_forensic_table(rows))
    print()
    print("Reject summary:")
    for k, v in summary.items():
        print(f"  {v:4d}  {k}")

    exec_rows = [r for r in rows if r.get("reject_reason") == "EXECUTION_GATE"]
    if exec_rows:
        print()
        print("=" * 88)
        print("EXECUTION_GATE_FORENSIC_V1")
        print("=" * 88)
        print(format_blocked_by_lines(exec_rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
