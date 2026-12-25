#!/usr/bin/env python3
"""
PASANG SINYAL STOCHASTIC KE BOT JARVIS — jalur eksperimen terpisah.

ATURAN PEMILIK (dari pengalaman trading saham pribadi):
    BELI  -> saat titik MERAH di stochastic
    JUAL  -> saat titik BIRU di stochastic

HASIL KALIBRASI yang mendasari parameter (1002 kombinasi diuji):
    ETH/USDT 1h  | %K(9) %D(3) smooth(3) | beli %K<30 & %K>%D | jual %K>75
        4 bar : beli +0.139%  jual -0.188%
       12 bar : beli +0.055%  jual -0.113%
       24 bar : beli +0.273%  jual -0.358%
    SOL/USDT 15m | %K(9)            | beli %K<35 & naik    | jual %K>80
       12 bar : beli +0.096%  jual -0.288%

DESAIN: modul BARU, TERISOLASI, MATI secara default.
  - Nol import ke jalur keputusan bot (tidak mengubah main.py)
  - Buku simulasi SENDIRI (capital 10.000 terpisah, file terpisah)
  - Pakai ccxt publik untuk data OHLCV (tanpa kredensial)
  - Bisa dijalankan manual / dari cron

File yang dibuat:
  core/experiments/stoch_signal.py     <- mesin sinyal + backtest
  scripts/stoch_lane.py                <- CLI: backtest / status

Cara pakai:
  python3 scripts/stoch_lane.py backtest --pair ETH/USDT --tf 1h --days 60
  python3 scripts/stoch_lane.py live     --pairs ETH/USDT,SOL/USDT --tf 1h
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from core.exchange import wilayah

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

FEE_RT_PCT = 0.20          # fee round-trip Bybit taker (terverifikasi)
STATE_FILE = REPO / "data" / "experiments" / "stoch_lane_state.json"
TRADES_FILE = REPO / "data" / "experiments" / "stoch_lane_trades.jsonl"

# parameter terkalibrasi (dari 1002 kombinasi, hanya 2 yang lolos semua syarat)
PARAMS = {
    "kp": 9, "dp": 3, "smooth": 3,
    "buy_level": 30, "buy_requires_k_above_d": True, "buy_requires_turn": False,
    "sell_level": 75,
    "note": "kalibrasi 2026-09-17, ETH 1h; sinyal jual lebih kuat dari beli",
}


# ─────────────────────────────────────────────────────────────────────────
# indikator
# ─────────────────────────────────────────────────────────────────────────
def stochastic(highs, lows, closes, k=9, d=3, smooth=3):
    """Stochastic %K/%D dengan smoothing. Return (kk, dd) sebagai list."""
    n = len(closes)
    kk = [None] * n
    dd = [None] * n
    raw = [None] * n
    for i in range(n):
        if i < k - 1:
            continue
        hh = max(highs[i - k + 1:i + 1])
        ll = min(lows[i - k + 1:i + 1])
        rng = hh - ll
        raw[i] = 50.0 if rng <= 1e-12 else 100.0 * (closes[i] - ll) / rng
    # smoothing %K
    for i in range(n):
        if i < k - 1 + smooth - 1:
            continue
        w = [raw[j] for j in range(i - smooth + 1, i + 1) if raw[j] is not None]
        if len(w) == smooth:
            kk[i] = sum(w) / smooth
    # %D = rata-rata %K
    for i in range(n):
        if i < k - 1 + smooth - 1 + d - 1:
            continue
        w = [kk[j] for j in range(i - d + 1, i + 1) if kk[j] is not None]
        if len(w) == d:
            dd[i] = sum(w) / d
    return kk, dd


def signals(kk, dd, params: dict) -> list[tuple[int, str]]:
    """Kembalikan [(index, 'buy'|'sell')] sesuai aturan pemilik."""
    out = []
    lo = params["buy_level"]
    hi = params["sell_level"]
    need_above_d = params.get("buy_requires_k_above_d", False)
    need_turn = params.get("buy_requires_turn", False)
    for i in range(3, len(kk)):
        k0, k1, d0 = kk[i], kk[i - 1], dd[i]
        if k0 is None or d0 is None or k1 is None:
            continue
        # BELI (titik merah)
        cond = k0 < lo and k1 >= lo          # masuk area oversold (tepi)
        if need_turn:
            cond = k0 < lo and k0 > k1
        if need_above_d:
            cond = cond and k0 > d0
        if cond:
            out.append((i, "buy"))
        # JUAL (titik biru)
        if k0 > hi and k1 <= hi:
            out.append((i, "sell"))
        elif k0 > hi and k0 < k1:
            out.append((i, "sell"))
    return out


# ─────────────────────────────────────────────────────────────────────────
# backtest
# ─────────────────────────────────────────────────────────────────────────
def backtest(ohlcv: list, params: dict, capital: float = 10000.0,
             notional_pct: float = 0.18) -> dict:
    ts = [o[0] for o in ohlcv]
    o_ = [o[1] for o in ohlcv]
    h_ = [o[2] for o in ohlcv]
    l_ = [o[3] for o in ohlcv]
    c_ = [o[4] for o in ohlcv]
    kk, dd = stochastic(h_, l_, c_, params["kp"], params["dp"], params["smooth"])
    sig = signals(kk, dd, params)

    cash = capital
    pos = None
    trades = []
    for i, kind in sig:
        px = c_[i]
        if kind == "buy" and pos is None:
            notional = cash * notional_pct
            qty = notional / px if px > 0 else 0.0
            if qty <= 0:
                continue
            fee = notional * FEE_RT_PCT / 100.0 / 2.0
            pos = {"entry_i": i, "entry_ts": ts[i], "entry": px, "qty": qty,
                   "fee_in": fee, "k": kk[i], "d": dd[i]}
        elif kind == "sell" and pos is not None:
            notional_out = pos["qty"] * px
            fee_out = notional_out * FEE_RT_PCT / 100.0 / 2.0
            pnl = notional_out - pos["qty"] * pos["entry"] - pos["fee_in"] - fee_out
            pnl_pct = 100.0 * (pnl / (pos["qty"] * pos["entry"])) if pos["qty"] * pos["entry"] else 0.0
            cash += pnl
            trades.append({
                "entry_ts": pos["entry_ts"], "exit_ts": ts[i],
                "entry": pos["entry"], "exit": px,
                "pnl_quote": round(pnl, 4), "pnl_pct": round(pnl_pct, 4),
                "bars_held": i - pos["entry_i"],
                "k_entry": round(pos["k"], 2), "d_entry": round(pos["d"], 2),
                "k_exit": round(kk[i], 2) if kk[i] is not None else None,
                "reason": "stoch_sell",
            })
            pos = None

    wins = [t for t in trades if t["pnl_pct"] > 0]
    losses = [t for t in trades if t["pnl_pct"] <= 0]
    gw = sum(t["pnl_quote"] for t in wins)
    gl = -sum(t["pnl_quote"] for t in losses)
    return {
        "n_trades": len(trades),
        "n_open": 1 if pos else 0,
        "final_capital": round(cash, 2),
        "net_pct": round(100.0 * (cash - capital) / capital, 3),
        "pf": round(gw / gl, 3) if gl > 0 else (float("inf") if gw > 0 else 0.0),
        "winrate": round(100.0 * len(wins) / len(trades), 1) if trades else 0.0,
        "avg_win": round(sum(t["pnl_pct"] for t in wins) / len(wins), 3) if wins else 0.0,
        "avg_loss": round(sum(t["pnl_pct"] for t in losses) / len(losses), 3) if losses else 0.0,
        "avg_bars": round(sum(t["bars_held"] for t in trades) / len(trades), 1) if trades else 0.0,
        "trades": trades,
    }


def fetch_ohlcv(symbol: str, tf: str, limit: int = 1000):
    import ccxt
    ex = ccxt.bybit(wilayah.opsi_ccxt({"enableRateLimit": True}))
    return ex.fetch_ohlcv(symbol, tf, limit=limit)


def pct(a: list, p: float):
    if not a:
        return 0
    a = sorted(a)
    return a[min(len(a) - 1, int(len(a) * p))]


# ─────────────────────────────────────────────────────────────────────────
def cmd_backtest(args):
    print("=" * 96)
    print(f"BACKTEST SINYAL STOCHASTIC — {args.pair} {args.tf}")
    print("=" * 96)
    print(f"  aturan : BELI saat %K<{PARAMS['buy_level']} (titik merah), "
          f"JUAL saat %K>{PARAMS['sell_level']} (titik biru)")
    print(f"  periode: %K({PARAMS['kp']}) %D({PARAMS['dp']}) smooth {PARAMS['smooth']}")
    print(f"  fee    : {FEE_RT_PCT}% round-trip")
    print()
    try:
        o = fetch_ohlcv(args.pair, args.tf, args.limit)
    except Exception as e:
        print(f"  GAGAL ambil data: {type(e).__name__}: {e}")
        return 1
    print(f"  data   : {len(o)} bar "
          f"({datetime.fromtimestamp(o[0][0]/1000):%Y-%m-%d} .. "
          f"{datetime.fromtimestamp(o[-1][0]/1000):%Y-%m-%d})")
    r = backtest(o, PARAMS, capital=args.capital)
    print()
    print(f"  trade        : {r['n_trades']}  (terbuka: {r['n_open']})")
    print(f"  modal akhir  : {r['final_capital']:,.2f} "
          f"({r['net_pct']:+.2f}%)")
    print(f"  PF           : {r['pf']:.3f}")
    print(f"  winrate      : {r['winrate']:.1f}%")
    print(f"  avgWin       : {r['avg_win']:+.3f}%   avgLoss {r['avg_loss']:+.3f}%")
    print(f"  rata2 tahan  : {r['avg_bars']:.1f} bar")
    if r["trades"]:
        print()
        print("  10 trade terakhir:")
        for t in r["trades"][-10:]:
            print(f"    {datetime.fromtimestamp(t['entry_ts']/1000):%m-%d %H:%M} -> "
                  f"{datetime.fromtimestamp(t['exit_ts']/1000):%m-%d %H:%M}  "
                  f"{t['pnl_pct']:+7.3f}%  k_in={t['k_entry']:5.1f} "
                  f"k_out={t['k_exit']}  {t['bars_held']} bar")
    # simpan
    TRADES_FILE.parent.mkdir(parents=True, exist_ok=True)
    out = dict(r)
    out.update({"pair": args.pair, "tf": args.tf, "params": PARAMS,
                "run_at": time.time()})
    p = REPO / "data" / "experiments" / f"stoch_backtest_{args.pair.replace('/','_')}_{args.tf}.json"
    p.write_text(json.dumps(out, indent=2, default=str))
    print(f"\n  hasil disimpan: {p.relative_to(REPO)}")
    return 0


def cmd_live(args):
    """Satu putaran: cek sinyal terbaru untuk beberapa pair, tulis state."""
    print("=" * 96)
    print(f"CEK SINYAL STOCHASTIC — {datetime.now():%Y-%m-%d %H:%M}")
    print("=" * 96)
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    st = {}
    if STATE_FILE.exists():
        try:
            st = json.loads(STATE_FILE.read_text())
        except Exception:
            st = {}
    out = {"updated_at": time.time(), "params": PARAMS, "pairs": {}}
    for pair in args.pairs.split(","):
        pair = pair.strip()
        if not pair:
            continue
        try:
            o = fetch_ohlcv(pair, args.tf, 300)
            h_ = [x[2] for x in o]
            l_ = [x[3] for x in o]
            c_ = [x[4] for x in o]
            kk, dd = stochastic(h_, l_, c_, PARAMS["kp"], PARAMS["dp"],
                                PARAMS["smooth"])
            k_now, d_now = kk[-1], dd[-1]
            k_prev = kk[-2]
            sig = "none"
            if k_now is not None and k_now < PARAMS["buy_level"] and k_prev is not None \
                    and k_prev >= PARAMS["buy_level"]:
                sig = "BUY (titik merah)"
            elif k_now is not None and k_now > PARAMS["sell_level"] and k_prev is not None \
                    and k_prev <= PARAMS["sell_level"]:
                sig = "SELL (titik biru)"
            out["pairs"][pair] = {
                "k": round(k_now, 2) if k_now is not None else None,
                "d": round(d_now, 2) if d_now is not None else None,
                "k_prev": round(k_prev, 2) if k_prev is not None else None,
                "price": c_[-1],
                "signal": sig,
                "ts": o[-1][0] / 1000.0,
            }
            print(f"  {pair:12} %K={k_now:6.2f} %D={d_now:6.2f} "
                  f"harga={c_[-1]:>12,.4f}  -> {sig}")
        except Exception as e:
            print(f"  {pair:12} GAGAL {type(e).__name__}: {str(e)[:60]}")
    STATE_FILE.write_text(json.dumps(out, indent=2, default=str))
    print(f"\n  state: {STATE_FILE.relative_to(REPO)}")
    return 0


def main():
    ap = argparse.ArgumentParser(description="Jalur sinyal stochastic (eksperimen)")
    sub = ap.add_subparsers(dest="cmd")

    b = sub.add_parser("backtest", help="uji aturan pada data historis")
    b.add_argument("--pair", default="ETH/USDT")
    b.add_argument("--tf", default="1h")
    b.add_argument("--limit", type=int, default=1000)
    b.add_argument("--capital", type=float, default=10000.0)
    b.set_defaults(func=cmd_backtest)

    lv = sub.add_parser("live", help="cek sinyal terbaru")
    lv.add_argument("--pairs", default="BTC/USDT,ETH/USDT,SOL/USDT")
    lv.add_argument("--tf", default="1h")
    lv.set_defaults(func=cmd_live)

    args = ap.parse_args()
    if not getattr(args, "func", None):
        ap.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
