#!/usr/bin/env python3
"""
Phase 8 — MFE/MAE, runner capture & exit efficiency audit.

Reconstructs each live trade path from 1m candles (Bybit → Binance fallback),
computes MFE/MAE, capture ratio, runner loss, exit efficiency, and replays
profit-watch configs A–D on real paths.

Read-only. Writes:
  data/exit_analytics.json       — dashboard payload
  data/exit_analytics_report.json — full per-trade detail
  data/_exit_path_cache.json     — candle cache (reused on re-run)

Usage:
  python scripts/mfe_mae_audit.py
  python scripts/mfe_mae_audit.py --include-archive
  python scripts/mfe_mae_audit.py --no-fetch   # cache only
"""
from __future__ import annotations

import argparse
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from core.analytics.exit_efficiency import (  # noqa: E402
    CONFIGS,
    run_full_audit,
    save_report,
)


def _print_section(title: str) -> None:
    print(f"\n{'=' * 64}\n{title}\n{'=' * 64}")


def _print_report(report: dict) -> None:
    s = report.get("summary") or {}
    _print_section("PHASE 8 — EXIT EFFICIENCY AUDIT SUMMARY")
    print(f"Trades: {s.get('trade_count', 0)}  paths OK: {s.get('paths_ok', 0)}  failed: {s.get('paths_failed', 0)}")
    print(f"Avg MFE: {s.get('avg_mfe_pct')}%   Avg MAE: {s.get('avg_mae_pct')}%")
    print(f"Avg capture ratio: {s.get('avg_capture_ratio')}   median: {s.get('median_capture_ratio')}")
    print(
        f"Capture p25/p50/p75/p90: {s.get('capture_p25')} / {s.get('capture_p50')} / "
        f"{s.get('capture_p75')} / {s.get('capture_p90')}"
    )
    print(f"Avg exit efficiency: {s.get('avg_exit_efficiency')}   profit leakage: {s.get('profit_leakage_pct')}%")
    print(
        f"Runner loss rate: >2%={s.get('runner_loss_rate_2pct')}%  "
        f">5%={s.get('runner_loss_rate_5pct')}%"
    )

    _print_section("MFE DISTRIBUTION")
    for k, v in (report.get("mfe_distribution") or {}).items():
        print(f"  {k}: {v}")

    _print_section("MAE DISTRIBUTION")
    for k, v in (report.get("mae_distribution") or {}).items():
        print(f"  {k}: {v}")

    _print_section("CAPTURE RATIO DISTRIBUTION")
    for k, v in (report.get("capture_ratio_distribution") or {}).items():
        print(f"  {k}: {v}")

    _print_section("EXIT REASON RANKING (by profit leakage)")
    for row in report.get("exit_reason_ranking") or []:
        print(
            f"  {row.get('exit_reason'):20s} n={row.get('n'):3d}  "
            f"WR={row.get('win_rate')}%  avg_pnl={row.get('avg_pnl_pct')}%  "
            f"MFE={row.get('avg_mfe_pct')}%  capture={row.get('avg_capture_ratio')}  "
            f"leakage={row.get('profit_leakage_pct')}%  runner>2%={row.get('runner_loss_rate_2pct')}%"
        )

    _print_section("PROFIT WATCH AUDIT")
    pw = report.get("profit_watch_audit") or {}
    for k, v in pw.items():
        print(f"  {k}: {v}")

    _print_section("PROFIT WATCH SHIFT SIMULATION (path replay)")
    for k, v in (report.get("profit_watch_shift_simulation") or {}).items():
        print(f"  {k}: net={v.get('net_pnl_pct')}%  delta_vs_current={v.get('delta_vs_current_pct')}%")

    _print_section("CONFIG RECOMMENDATION (A–D path replay)")
    rec = report.get("config_recommendation") or {}
    for name, m in (rec.get("configs") or {}).items():
        cfg = CONFIGS.get(name, {})
        print(
            f"  {name}: trigger={cfg.get('trigger', 0)*100:.1f}% retrace={cfg.get('retrace', 0)*100:.1f}%  "
            f"n={m.get('n')} WR={m.get('win_rate')}% PF={m.get('profit_factor')}  "
            f"exp={m.get('expectancy_pct')}% net={m.get('net_pnl_pct')}%  "
            f"capture={m.get('avg_capture_ratio')}  maxDD={m.get('max_drawdown_pct')}%"
        )
    print(f"\n  → RECOMMENDED: {rec.get('recommended')} — {rec.get('recommended_metrics')}")


def main() -> None:
    ap = argparse.ArgumentParser(description="MFE/MAE exit efficiency audit")
    ap.add_argument("--include-archive", action="store_true", help="Include pre-reset archive trades")
    ap.add_argument("--no-fetch", action="store_true", help="Use cached paths only")
    ap.add_argument("--post-exit-hours", type=float, default=24.0, help="Hours after exit for runner check")
    args = ap.parse_args()

    print("Starting exit efficiency audit (Phase 8)…")
    report = run_full_audit(
        include_archive=args.include_archive,
        fetch_paths=not args.no_fetch,
        post_exit_hours=args.post_exit_hours,
    )
    out, detail = save_report(report)
    _print_report(report)
    print(f"\nSaved dashboard payload → {out}")
    print(f"Saved full report       → {detail}")


if __name__ == "__main__":
    main()
