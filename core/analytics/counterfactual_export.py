"""
Counterfactual forensic export — closed trades + post-exit price checkpoints.

Levels:
  1) CSV trade history (symbol, times, prices, pnl, exit_reason)
  2) Post-exit price +24h / +48h and Type A/B/C classification
  3) Sector, regime, confidence enrichment
  4) Raw bundle manifest pointing at trade_history.json / trades.jsonl
"""

from __future__ import annotations

import csv
import json
import logging
import math
import os
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from core.exchange import wilayah

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_DEFAULT_OUT = _REPO / "data" / "exports"
_TRADE_HISTORY = _REPO / "data" / "trade_history.json"
_TRADES_JSONL = _REPO / "data" / "trades.jsonl"
_POST_EXIT_LOG = _REPO / "data" / "ops" / "post_exit_runner.jsonl"

# Loss rose meaningfully after exit (user's "timing wrong" signal)
_POST_RISE_THRESHOLD_PCT = 2.0
_POST_FALL_THRESHOLD_PCT = -1.0
_PROFIT_LEFT_THRESHOLD_PCT = 3.0


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return d
        return v
    except (TypeError, ValueError):
        return d


def parse_ts(val: Any) -> float:
    if val is None:
        return 0.0
    try:
        t = float(val)
        return t if t > 1e9 else 0.0
    except (TypeError, ValueError):
        pass
    s = str(val).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
    return 0.0


def _pair_symbol(pair: str) -> str:
    return str(pair or "").upper().replace("/", "").replace("_", "")


def load_jsonl_index(path: Path) -> dict[str, dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    if not path.is_file():
        return by_id
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        tid = str(row.get("trade_id") or "")
        if tid:
            by_id[tid] = row
    return by_id


def load_trades(*, limit: int = 200) -> list[dict[str, Any]]:
    if not _TRADE_HISTORY.is_file():
        return []
    raw = json.loads(_TRADE_HISTORY.read_text(encoding="utf-8"))
    rows = raw.get("trades") if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        return []
    rows = [r for r in rows if isinstance(r, dict)]
    rows.sort(key=lambda r: parse_ts(r.get("closed_at_str") or r.get("closed_at")))
    return rows[-max(1, int(limit)) :]


def enrich_trade(tr: dict[str, Any], jsonl: dict[str, dict[str, Any]]) -> dict[str, Any]:
    j = jsonl.get(str(tr.get("trade_id") or ""), {})
    out = {**tr, **{k: v for k, v in j.items() if k not in tr or tr.get(k) in (None, "", 0, 0.0)}}
    pair = str(out.get("pair") or "")
    try:
        from core.sector_map import resolve_sector

        out["sector"] = str(out.get("sector") or resolve_sector(pair) or "OTHER")
    except Exception:
        out["sector"] = str(out.get("sector") or "OTHER")
    out["confidence"] = round(
        _f(
            out.get("final_score")
            or out.get("ml_confidence")
            or out.get("signal_score")
            or out.get("calibrated_confidence")
        ),
        4,
    )
    out["entry_reason"] = str(
        out.get("strategy_name") or out.get("strategy") or out.get("entry_inference") or ""
    )
    out["market_regime"] = str(out.get("regime") or out.get("market_regime") or "")
    out["sector_score"] = _f(out.get("sector_strength") or out.get("sector_score"))
    out["entry_time"] = str(out.get("opened_at") or out.get("entry_time") or "")
    out["exit_time"] = str(out.get("closed_at_str") or out.get("closed_at") or "")
    out["entry_ts"] = parse_ts(out.get("opened_at") or out.get("entry_ts"))
    out["exit_ts"] = parse_ts(out.get("closed_at_str") or out.get("closed_at") or out.get("closed_at"))
    out["symbol"] = _pair_symbol(pair)
    out["pnl_pct"] = round(_f(out.get("realized_pnl_pct") or out.get("pnl_pct")), 4)
    out["direction"] = str(out.get("side") or out.get("direction") or "LONG").upper()
    return out


def fetch_klines_range(pair: str, start_ts: float, end_ts: float, *, interval: str = "60") -> list[dict[str, Any]]:
    """Bybit spot klines between start/end (unix seconds). Newest-first from API, returned oldest-first."""
    import requests

    symbol = _pair_symbol(pair)
    if not symbol or end_ts <= start_ts:
        return []
    url = wilayah.rest("/v5/market/kline")
    params = {
        "category": "spot",
        "symbol": symbol,
        "interval": interval,
        "start": int(start_ts * 1000),
        "end": int(end_ts * 1000),
        "limit": 200,
    }
    try:
        r = requests.get(url, params=params, timeout=12)
        data = r.json()
        if data.get("retCode") != 0:
            return []
        raw = list(reversed(data.get("result", {}).get("list") or []))
        out: list[dict[str, Any]] = []
        for row in raw:
            if not row or len(row) < 5:
                continue
            ts_ms = _f(row[0])
            out.append(
                {
                    "ts": ts_ms / 1000.0,
                    "open": _f(row[1]),
                    "high": _f(row[2]),
                    "low": _f(row[3]),
                    "close": _f(row[4]),
                }
            )
        return out
    except Exception:
        log.debug("[COUNTERFACTUAL] kline fetch failed pair=%s", pair, exc_info=True)
        return []


def price_at_offset(
    pair: str,
    exit_ts: float,
    exit_px: float,
    offset_hours: float,
    *,
    cache: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    if exit_ts <= 0 or exit_px <= 0:
        return {"price": None, "move_pct": None, "status": "missing_exit"}
    target_ts = exit_ts + offset_hours * 3600.0
    now = time.time()
    if target_ts > now - 300:
        return {"price": None, "move_pct": None, "status": "pending", "target_ts": target_ts}
    cache_key = f"{pair}|{int(exit_ts // 3600)}"
    if cache_key not in cache:
        cache[cache_key] = fetch_klines_range(pair, exit_ts - 3600, exit_ts + 50 * 3600)
        time.sleep(0.08)
    bars = cache.get(cache_key) or []
    if not bars:
        return {"price": None, "move_pct": None, "status": "no_klines"}
    best = min(bars, key=lambda b: abs(_f(b.get("ts")) - target_ts))
    px = _f(best.get("close"))
    if px <= 0:
        return {"price": None, "move_pct": None, "status": "no_price"}
    move = (px - exit_px) / exit_px * 100.0
    return {
        "price": round(px, 8),
        "move_pct": round(move, 4),
        "status": "ok",
        "bar_ts": best.get("ts"),
        "target_ts": target_ts,
    }


def classify_counterfactual(
    *,
    pnl_pct: float,
    post_24h_move: float | None,
    direction: str = "LONG",
) -> str:
    if post_24h_move is None:
        return "PENDING"
    d = direction.upper()
    move = post_24h_move
    if d == "SHORT":
        move = -move
    if pnl_pct < 0 and move <= _POST_FALL_THRESHOLD_PCT:
        return "TYPE_A_WRONG_DIRECTION"
    if pnl_pct < 0 and move >= _POST_RISE_THRESHOLD_PCT:
        return "TYPE_B_RIGHT_DIR_BAD_TIMING"
    if pnl_pct > 0 and move >= _PROFIT_LEFT_THRESHOLD_PCT:
        return "TYPE_C_EXIT_TOO_EARLY"
    if pnl_pct < 0:
        return "LOSS_NEUTRAL_POST"
    return "WIN_NEUTRAL_POST"


def attach_post_exit(
    rows: list[dict[str, Any]],
    *,
    fetch_prices: bool = True,
) -> list[dict[str, Any]]:
    cache: dict[str, list[dict[str, Any]]] = {}
    out: list[dict[str, Any]] = []
    for tr in rows:
        row = dict(tr)
        exit_px = _f(row.get("exit_price"))
        exit_ts = _f(row.get("exit_ts"))
        if fetch_prices:
            p24 = price_at_offset(row.get("pair", ""), exit_ts, exit_px, 24, cache=cache)
            p48 = price_at_offset(row.get("pair", ""), exit_ts, exit_px, 48, cache=cache)
        else:
            p24 = p48 = {"price": None, "move_pct": None, "status": "skipped"}
        row["price_24h_after_exit"] = p24.get("price")
        row["move_pct_24h_after_exit"] = p24.get("move_pct")
        row["price_24h_status"] = p24.get("status")
        row["price_48h_after_exit"] = p48.get("price")
        row["move_pct_48h_after_exit"] = p48.get("move_pct")
        row["price_48h_status"] = p48.get("status")
        row["counterfactual_type"] = classify_counterfactual(
            pnl_pct=_f(row.get("pnl_pct")),
            post_24h_move=p24.get("move_pct") if isinstance(p24.get("move_pct"), (int, float)) else None,
            direction=str(row.get("direction") or "LONG"),
        )
        out.append(row)
    return out


def compute_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    wins = [r for r in rows if _f(r.get("pnl_pct")) > 0]
    losses = [r for r in rows if _f(r.get("pnl_pct")) < 0]
    gross_win = sum(_f(r.get("pnl_quote") or r.get("realized_pnl_quote")) for r in wins)
    gross_loss = abs(sum(_f(r.get("pnl_quote") or r.get("realized_pnl_quote")) for r in losses))
    pf = round(gross_win / gross_loss, 3) if gross_loss > 0 else 99.0
    holds = [_f(r.get("duration_minutes") or r.get("hold_minutes")) for r in rows if _f(r.get("duration_minutes") or r.get("hold_minutes")) > 0]
    exit_reasons = Counter(str(r.get("exit_reason") or "?") for r in rows)
    pair_pnl: dict[str, float] = {}
    for r in rows:
        pair_pnl[str(r.get("pair") or "?")] = pair_pnl.get(str(r.get("pair") or "?"), 0.0) + _f(
            r.get("pnl_quote") or r.get("realized_pnl_quote")
        )
    worst_pairs = sorted(pair_pnl.items(), key=lambda x: x[1])[:10]

    losses_with_24h = [
        r
        for r in losses
        if r.get("move_pct_24h_after_exit") is not None and r.get("price_24h_status") == "ok"
    ]
    losses_rose_24h = [
        r for r in losses_with_24h if _f(r.get("move_pct_24h_after_exit")) >= _POST_RISE_THRESHOLD_PCT
    ]
    losses_fell_24h = [
        r for r in losses_with_24h if _f(r.get("move_pct_24h_after_exit")) <= _POST_FALL_THRESHOLD_PCT
    ]
    losses_with_48h = [
        r
        for r in losses
        if r.get("move_pct_48h_after_exit") is not None and r.get("price_48h_status") == "ok"
    ]
    losses_rose_48h = [
        r for r in losses_with_48h if _f(r.get("move_pct_48h_after_exit")) >= _POST_RISE_THRESHOLD_PCT
    ]

    type_counts = Counter(str(r.get("counterfactual_type") or "?") for r in rows)
    sector_loss: Counter[str] = Counter()
    for r in losses:
        sector_loss[str(r.get("sector") or "OTHER")] += 1

    return {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "trade_count": n,
        "win_rate_pct": round(100.0 * len(wins) / n, 2) if n else 0.0,
        "profit_factor": pf,
        "avg_hold_minutes": round(sum(holds) / len(holds), 1) if holds else 0.0,
        "exit_reason_distribution": dict(exit_reasons.most_common()),
        "worst_pairs_by_pnl_quote": [{"pair": p, "pnl_quote": round(v, 4)} for p, v in worst_pairs],
        "counterfactual_type_counts": dict(type_counts),
        "losses_total": len(losses),
        "losses_with_24h_data": len(losses_with_24h),
        "losses_rose_significantly_24h": len(losses_rose_24h),
        "pct_losses_rose_24h": round(100.0 * len(losses_rose_24h) / len(losses_with_24h), 1)
        if losses_with_24h
        else None,
        "losses_fell_24h": len(losses_fell_24h),
        "pct_losses_fell_24h": round(100.0 * len(losses_fell_24h) / len(losses_with_24h), 1)
        if losses_with_24h
        else None,
        "losses_with_48h_data": len(losses_with_48h),
        "losses_rose_significantly_48h": len(losses_rose_48h),
        "pct_losses_rose_48h": round(100.0 * len(losses_rose_48h) / len(losses_with_48h), 1)
        if losses_with_48h
        else None,
        "sector_loss_counts": dict(sector_loss.most_common()),
        "interpretation": {
            "key_metric": "pct_losses_rose_24h",
            "thresholds": {
                "post_rise_pct": _POST_RISE_THRESHOLD_PCT,
                "post_fall_pct": _POST_FALL_THRESHOLD_PCT,
                "profit_left_pct": _PROFIT_LEFT_THRESHOLD_PCT,
            },
            "type_a": "Loss then price fell further — wrong direction",
            "type_b": "Loss then price rose — direction OK, exit/timing issue",
            "type_c": "Win then price kept running — exit too early",
        },
    }


def write_level1_csv(rows: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "symbol",
        "pair",
        "entry_time",
        "entry_price",
        "exit_time",
        "exit_price",
        "pnl_pct",
        "pnl_quote",
        "exit_reason",
        "exit_reason_raw",
        "result",
        "duration_minutes",
        "strategy",
        "regime",
    ]
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k) for k in fields})


def write_level2_csv(rows: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "symbol",
        "pair",
        "exit_time",
        "exit_price",
        "pnl_pct",
        "exit_reason",
        "price_24h_after_exit",
        "move_pct_24h_after_exit",
        "price_48h_after_exit",
        "move_pct_48h_after_exit",
        "counterfactual_type",
        "price_24h_status",
        "price_48h_status",
    ]
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k) for k in fields})


def write_level3_json(rows: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    slim = []
    for r in rows:
        slim.append(
            {
                "trade_id": r.get("trade_id"),
                "symbol": r.get("symbol"),
                "pair": r.get("pair"),
                "entry_time": r.get("entry_time"),
                "exit_time": r.get("exit_time"),
                "pnl_pct": r.get("pnl_pct"),
                "sector": r.get("sector"),
                "sector_score": r.get("sector_score"),
                "market_regime": r.get("market_regime"),
                "confidence": r.get("confidence"),
                "entry_reason": r.get("entry_reason"),
                "exit_reason": r.get("exit_reason"),
                "exit_reason_raw": r.get("exit_reason_raw"),
                "btc_bias": r.get("btc_bias"),
                "mfe_pct": r.get("mfe_pct"),
                "mae_pct": r.get("mae_pct"),
                "counterfactual_type": r.get("counterfactual_type"),
                "move_pct_24h_after_exit": r.get("move_pct_24h_after_exit"),
                "move_pct_48h_after_exit": r.get("move_pct_48h_after_exit"),
            }
        )
    path.write_text(json.dumps(slim, indent=2, ensure_ascii=False), encoding="utf-8")


def write_full_json(rows: list[dict[str, Any]], summary: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"summary": summary, "trades": rows}
    path.write_text(json.dumps(payload, indent=2, default=str, ensure_ascii=False), encoding="utf-8")


def write_manifest(path: Path, *, out_dir: Path, summary: dict[str, Any]) -> None:
    manifest = {
        "generated_at": summary.get("generated_at"),
        "summary": summary,
        "raw_sources": {
            "trade_history_json": str(_TRADE_HISTORY.resolve()),
            "trades_jsonl": str(_TRADES_JSONL.resolve()),
            "post_exit_runner_jsonl": str(_POST_EXIT_LOG.resolve()) if _POST_EXIT_LOG.is_file() else None,
        },
        "exports": {
            "level1_csv": str((out_dir / "counterfactual_level1_trades.csv").resolve()),
            "level2_csv": str((out_dir / "counterfactual_level2_post_exit.csv").resolve()),
            "level3_json": str((out_dir / "counterfactual_level3_enriched.json").resolve()),
            "full_json": str((out_dir / "counterfactual_full_bundle.json").resolve()),
            "summary_json": str((out_dir / "counterfactual_summary.json").resolve()),
        },
        "notes": [
            "Level 2 uses Bybit spot 1h klines; trades closed <24h ago show price_24h_status=pending.",
            "Type B threshold: move_pct_24h >= +2% on LONG after a losing exit.",
            "Sector from sector_map at export time if not stored on trade row.",
        ],
    }
    path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")


def export_counterfactual_bundle(
    *,
    limit: int = 200,
    out_dir: Path | None = None,
    fetch_prices: bool = True,
) -> dict[str, Any]:
    out_dir = out_dir or _DEFAULT_OUT
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl = load_jsonl_index(_TRADES_JSONL)
    base = [enrich_trade(t, jsonl) for t in load_trades(limit=limit)]
    rows = attach_post_exit(base, fetch_prices=fetch_prices)
    summary = compute_summary(rows)

    write_level1_csv(rows, out_dir / "counterfactual_level1_trades.csv")
    write_level2_csv(rows, out_dir / "counterfactual_level2_post_exit.csv")
    write_level3_json(rows, out_dir / "counterfactual_level3_enriched.json")
    write_full_json(rows, summary, out_dir / "counterfactual_full_bundle.json")
    (out_dir / "counterfactual_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    write_manifest(out_dir / "counterfactual_manifest.json", out_dir=out_dir, summary=summary)

    # Convenience copy paths for GPT / external tools
    readme = out_dir / "README_COUNTERFACTUAL.txt"
    readme.write_text(
        "\n".join(
            [
                "Jarvis counterfactual forensic export",
                f"Generated: {summary.get('generated_at')}",
                f"Trades: {summary.get('trade_count')}",
                f"Key metric — % losses that rose >=2% within 24h after exit: {summary.get('pct_losses_rose_24h')}% "
                f"({summary.get('losses_rose_significantly_24h')}/{summary.get('losses_with_24h_data')} losses with data)",
                "",
                "Files:",
                "  counterfactual_level1_trades.csv      — trade history (Level 1)",
                "  counterfactual_level2_post_exit.csv   — +24h/+48h prices (Level 2)",
                "  counterfactual_level3_enriched.json   — sector/regime/confidence (Level 3)",
                "  counterfactual_full_bundle.json       — all fields + summary",
                "  counterfactual_summary.json           — aggregates + key metric",
                "  counterfactual_manifest.json          — raw file paths (Level 4)",
                "",
                f"Raw: {_TRADE_HISTORY}",
                f"Raw: {_TRADES_JSONL}",
            ]
        ),
        encoding="utf-8",
    )
    return {"out_dir": str(out_dir.resolve()), "summary": summary, "trade_count": len(rows)}
