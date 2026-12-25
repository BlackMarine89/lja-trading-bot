#!/usr/bin/env python3
"""
Phase 2.5 — Sector coverage audit.

Usage:
  python ops/audit_sector_coverage.py
  python ops/audit_sector_coverage.py --json
  python ops/audit_sector_coverage.py --pairs BTC/USDT,ETH/USDT
"""

from __future__ import annotations

import argparse
import json
import os
import sys

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)


def _fetch_volumes(pairs: list[str]) -> dict[str, float]:
    vol: dict[str, float] = {}
    try:
        from core.data import market_data

        bulk = market_data.fetch_all_tickers_quote(priority=1)
        for pair in pairs:
            t = bulk.get(pair) if isinstance(bulk, dict) else None
            if isinstance(t, dict):
                vol[pair] = float(t.get("quoteVolume") or t.get("quote_volume") or 0)
    except Exception:
        pass
    return vol


def run_audit(pairs: list[str] | None = None) -> dict:
    from core.dynamic_sector_classifier import (
        classify_pair,
        classify_pair_legacy_manual_only,
        load_audit_universe,
    )
    from core.sector_map import base_symbol

    universe = pairs or load_audit_universe()
    volumes = _fetch_volumes(universe)

    rows: list[dict] = []
    for pair in universe:
        base = base_symbol(pair)
        after = classify_pair(pair)
        before = classify_pair_legacy_manual_only(pair)
        rows.append(
            {
                "symbol": base,
                "pair": pair,
                "sector": after.sector,
                "sector_before": before.sector,
                "sector_confidence": after.confidence,
                "24h_volume": round(float(volumes.get(pair, 0) or 0), 2),
                "market_cap": None,
                "source": after.source,
            }
        )

    before_stats = _distribution(rows, key="sector_before")
    after_stats = _distribution(rows, key="sector")
    other_before_pct = before_stats["other_pct"]
    other_after_pct = after_stats["other_pct"]

    report = {
        "universe_size": len(universe),
        "coverage_before_pct": before_stats["coverage_pct"],
        "coverage_after_pct": after_stats["coverage_pct"],
        "other_before_pct": other_before_pct,
        "other_after_pct": other_after_pct,
        "target_coverage_pct": 95.0,
        "target_other_pct": 5.0,
        "meets_target": other_after_pct < 5.0 and after_stats["coverage_pct"] > 95.0,
        "sector_distribution_before": before_stats["sector_distribution"],
        "sector_distribution": after_stats["sector_distribution"],
        "sector_coverage_warning": other_after_pct > 10.0,
        "rows": rows,
    }
    if other_after_pct > 10.0:
        report["alert"] = "SECTOR_COVERAGE_WARNING"
    return report


def _distribution(rows: list[dict], *, key: str) -> dict:
    dist: dict[str, int] = {}
    other_n = 0
    for r in rows:
        sec = str(r.get(key) or "OTHER")
        dist[sec] = dist.get(sec, 0) + 1
        if sec == "OTHER":
            other_n += 1
    total = max(len(rows), 1)
    other_pct = round(100.0 * other_n / total, 2)
    return {
        "other_pct": other_pct,
        "coverage_pct": round(100.0 - other_pct, 2),
        "sector_distribution": {
            sec: round(100.0 * n / total, 1) for sec, n in sorted(dist.items(), key=lambda x: -x[1])
        },
    }


def _print_report(report: dict) -> None:
    print("=== Sector Coverage Audit (Phase 2.5) ===")
    print(f"Universe: {report['universe_size']} pairs")
    print(
        f"Coverage: {report['coverage_before_pct']}% → {report['coverage_after_pct']}% "
        f"(target > {report['target_coverage_pct']}%)"
    )
    print(
        f"OTHER:    {report['other_before_pct']}% → {report['other_after_pct']}% "
        f"(target < {report['target_other_pct']}%)"
    )
    if report.get("alert"):
        print(f"\n⚠️  {report['alert']} — OTHER > 10%")
    if report.get("meets_target"):
        print("\n✅ Meets Phase 2.5 target (OTHER < 5%, Coverage > 95%)")
    else:
        print("\n❌ Target not yet met — expand manual map / review discovery report")
    print("\n--- sector_distribution (after) ---")
    for sec, pct in (report.get("sector_distribution") or {}).items():
        print(f"  {sec:<22} {pct:>5.1f}%")
    print("\n--- sample (first 20) ---")
    print(f"{'SYMBOL':<10} {'SECTOR':<20} {'CONF':>6} {'VOL_24H':>12} {'SRC':<10}")
    for r in (report.get("rows") or [])[:20]:
        print(
            f"{r['symbol']:<10} {r['sector']:<20} {r['sector_confidence']:>6.2f} "
            f"{r['24h_volume']:>12.2f} {r['source']:<10}"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Sector coverage audit")
    parser.add_argument("--json", action="store_true", help="JSON output")
    parser.add_argument("--pairs", type=str, default="", help="Comma-separated pairs override")
    parser.add_argument(
        "--out",
        type=str,
        default="",
        help="Write JSON report path (default data/ops/sector_coverage_audit.json)",
    )
    args = parser.parse_args()
    pairs = [p.strip() for p in args.pairs.split(",") if p.strip()] if args.pairs else None
    report = run_audit(pairs)

    out_path = args.out or os.path.join(_REPO, "data", "ops", "sector_coverage_audit.json")
    try:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2, default=str)
    except OSError:
        pass

    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        _print_report(report)
        print(f"\nReport saved: {out_path}")
    return 0 if report.get("meets_target") else 1


if __name__ == "__main__":
    raise SystemExit(main())
