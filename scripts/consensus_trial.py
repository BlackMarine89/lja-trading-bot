#!/usr/bin/env python3
"""
Dry-run trial for consensus ranking architecture.

Screens watchlist pairs like live bot (defer_commit=True) — NO orders placed.
Usage:
  python scripts/consensus_trial.py
  python scripts/consensus_trial.py --max-pairs 12 --watch 120
  python scripts/consensus_trial.py --json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

import config  # noqa: E402
from core.analysis.market_scanner import scan_market_for_watchlist  # noqa: E402
from core.intelligence.consensus_engine import consensus_min_score  # noqa: E402
from core.intelligence.live_ranking_selector import (  # noqa: E402
    entry_slots_for_cycle,
    rank_and_select,
    rank_entry_candidates,
)
from core.risk.exposure_governance import effective_exposure_count  # noqa: E402
from execution import ExecutionEngine  # noqa: E402
from core.risk.risk import RiskManager  # noqa: E402


def _run_trial(*, max_pairs: int, skip_warmup: bool) -> dict:
    import main as main_mod
    from strategy import get_btc_bias

    if skip_warmup:
        main_mod._BOT_START_TIME = time.time() - 99999

    engine = ExecutionEngine()
    engine._mce_by_pair = {}
    engine._decision_by_pair = {}
    engine._scanner_dashboard = {}
    # Trial runs outside main boot — enable trading gate explicitly.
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

    t0 = time.monotonic()
    scan = scan_market_for_watchlist(
        risk=risk,
        btc_bias=btc_bias,
        protected_pairs=protected,
        equity_quote=equity,
    )
    scan_ms = (time.monotonic() - t0) * 1000.0

    watchlist = [config.normalize_pair(p) for p in (scan.get("watchlist") or []) if p]
    pairs = watchlist[: max(1, int(max_pairs))]

    candidates: list[dict] = []
    soft_candidates: list[dict] = []
    reject_funnel: dict[str, int] = {}
    errors: list[str] = []

    for pair in pairs:
        try:
            cand = main_mod._evaluate_pair(
                pair, engine, risk, health, btc_bias, defer_commit=True
            )
            if isinstance(cand, dict) and cand.get("pair"):
                candidates.append(cand)
            else:
                dt = (getattr(engine, "_decision_by_pair", {}) or {}).get(pair) or {}
                reason = str(dt.get("reject_reason") or dt.get("reject_layer") or "")
                if dt.get("consensus_pass") and dt.get("proceed_to_signal"):
                    block = reason or "execution_gate"
                    ea = main_mod.get_last_entry_analysis() or {}
                    if not reason and not ea.get("final_score"):
                        block = str(ea.get("reason") or "generate_signal_none")
                    soft_candidates.append(
                        {
                            "pair": pair,
                            "consensus_score": float(dt.get("consensus_score") or 0),
                            "final_edge_score": float(dt.get("final_edge_score") or 0),
                            "final_live_score": float(dt.get("final_live_score") or 0),
                            "trade_grade": str(dt.get("trade_grade") or ""),
                            "decision_trace": dt,
                            "reject_reason": block,
                            "soft": True,
                        }
                    )
                    reason = block if block != reason else (reason or "consensus_ok_exec_blocked")
                elif not reason:
                    from core.ops.startup_lifecycle import trading_active

                    if not trading_active(engine):
                        reason = "trading_inactive"
                    else:
                        reason = "early_screen_fail"
                reject_funnel[reason] = reject_funnel.get(reason, 0) + 1
        except Exception as exc:
            errors.append(f"{pair}: {exc}")

    # Include soft candidates in ranking table for tuning visibility.
    all_for_rank = list(candidates)
    for sc in soft_candidates:
        if not any(c.get("pair") == sc.get("pair") for c in all_for_rank):
            all_for_rank.append(sc)

    ranked = rank_entry_candidates(all_for_rank)
    slots = entry_slots_for_cycle(risk, engine)
    selected = rank_and_select(candidates, max_n=slots)
    eff = effective_exposure_count(risk=risk, engine=engine)

    rows = []
    for i, c in enumerate(ranked, start=1):
        dt = c.get("decision_trace") or {}
        rows.append(
            {
                "rank": i,
                "pair": c.get("pair"),
                "consensus": round(float(c.get("consensus_score") or 0), 1),
                "edge": round(float(c.get("final_edge_score") or 0), 3),
                "live_score": round(float(c.get("final_live_score") or 0), 2),
                "grade": c.get("trade_grade"),
                "tier": dt.get("execution_tier"),
                "conf": round(float(c.get("execution_confidence") or 0), 3),
                "selected": c in selected and not c.get("soft"),
                "soft": bool(c.get("soft")),
                "block_reason": str(c.get("reject_reason") or ""),
                "specialists": (dt.get("specialists") or {}),
            }
        )

    scanner_top = []
    for r in (scan.get("ranked_candidates") or [])[:10]:
        if isinstance(r, dict):
            scanner_top.append(
                {
                    "pair": r.get("pair"),
                    "market_score": round(float(r.get("market_score") or 0), 3),
                }
            )

    return {
        "ts": time.time(),
        "btc_bias": btc_bias,
        "scan_ms": round(scan_ms, 0),
        "watchlist_n": len(watchlist),
        "screened_n": len(pairs),
        "qualified_n": len(candidates),
        "soft_consensus_n": len(soft_candidates),
        "slots_available": slots,
        "effective_open": eff,
        "consensus_min": consensus_min_score(),
        "top_n_config": int(getattr(config, "CONSENSUS_TOP_N_PER_CYCLE", 3) or 3),
        "selected_pairs": [c.get("pair") for c in selected],
        "ranking": rows,
        "scanner_top": scanner_top,
        "reject_funnel": reject_funnel,
        "errors": errors,
    }


def _print_report(report: dict) -> None:
    print("=" * 72)
    print("CONSENSUS TRIAL (dry-run — no orders)")
    print("=" * 72)
    print(
        f"btc_bias={report.get('btc_bias')} | "
        f"scan={report.get('scan_ms')}ms | "
        f"watchlist={report.get('watchlist_n')} | "
        f"screened={report.get('screened_n')} | "
        f"qualified={report.get('qualified_n')} | "
        f"soft={report.get('soft_consensus_n')} | "
        f"slots={report.get('slots_available')} | "
        f"open={report.get('effective_open')}"
    )
    print(f"consensus_min={report.get('consensus_min')} top_n={report.get('top_n_config')}")
    print()

    if report.get("scanner_top"):
        print("Scanner market_score top:")
        for s in report["scanner_top"]:
            print(f"  {s.get('pair','?'):14s}  market={s.get('market_score')}")
        print()

    ranking = report.get("ranking") or []
    if not ranking:
        print("No qualified candidates this cycle.")
    else:
        print(f"{'#':>3} {'pair':14s} {'cons':>5} {'edge':>5} {'live':>5} {'grade':8s} soft block")
        print("-" * 72)
        for r in ranking:
            mark = "→" if r.get("selected") else ("~" if r.get("soft") else " ")
            block = str(r.get("block_reason") or "")[:18]
            print(
                f"{r.get('rank'):3d} {str(r.get('pair','')):14s} "
                f"{r.get('consensus'):5.1f} {r.get('edge'):5.3f} "
                f"{r.get('live_score'):5.2f} {str(r.get('grade','')):8s} "
                f"{'Y' if r.get('soft') else 'N':4s} {mark} {block}"
            )

    sel = report.get("selected_pairs") or []
    if sel:
        print()
        print(f"WOULD OPEN (Top-N): {', '.join(sel)}")
    elif report.get("qualified_n", 0) > 0:
        print()
        print("Qualified candidates exist but none selected (slots=0 or below consensus_min).")

    funnel = report.get("reject_funnel") or {}
    if funnel:
        print()
        print("Reject funnel (screened but not qualified):")
        for k, v in sorted(funnel.items(), key=lambda x: -x[1]):
            print(f"  {v:3d}  {k}")

    errs = report.get("errors") or []
    if errs:
        print()
        print("Errors:")
        for e in errs[:8]:
            print(f"  {e}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Consensus ranking dry-run trial")
    parser.add_argument("--max-pairs", type=int, default=10, help="Pairs to screen from watchlist")
    parser.add_argument("--watch", type=int, default=0, help="Repeat every N seconds (0=once)")
    parser.add_argument("--json", action="store_true", help="JSON output only")
    parser.add_argument("--no-skip-warmup", action="store_true", help="Respect warmup gate")
    args = parser.parse_args()

    def _once() -> dict:
        return _run_trial(max_pairs=args.max_pairs, skip_warmup=not args.no_skip_warmup)

    if args.watch > 0:
        print(f"Watching every {args.watch}s — Ctrl+C to stop")
        while True:
            try:
                rep = _once()
                if args.json:
                    print(json.dumps(rep, default=str))
                else:
                    _print_report(rep)
                time.sleep(max(30, int(args.watch)))
            except KeyboardInterrupt:
                print("\nStopped.")
                return 0
    else:
        rep = _once()
        if args.json:
            print(json.dumps(rep, indent=2, default=str))
        else:
            _print_report(rep)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
