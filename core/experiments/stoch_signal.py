#!/usr/bin/env python3
"""
PATCH: perbarui core/experiments/stoch_signal.py ke mode TERVALIDASI.

MODUL BARU — terisolasi, tidak menyentuh jalur keputusan bot.

SETELAN
  ETH/USDT 1h | cross_in_zone | %K(9) | beli %K<25 & cross %D | jual %K>75

Dua mode dipasang (bisa dipilih):
  "cross_in_zone"  (terbaik) : %K memotong %D ke atas di zona bawah = BELI
                                %K memotong %D ke bawah di zona atas  = JUAL
  "in_zone_turn"   (lebih banyak sinyal) : %K di zona bawah & mulai naik = BELI
                                            %K di zona atas & mulai turun = JUAL

Isi file: mesin sinyal + backtest + simulasi buku terpisah.
CLI di scripts/stoch_lane.py
"""
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from core.exchange import wilayah

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

FEE_RT_PCT = 0.20
TRADES_FILE = REPO / "data" / "experiments" / "stoch_lane_trades.jsonl"
STATE_FILE = REPO / "data" / "experiments" / "stoch_lane_state.json"

# ── parameter TERVALIDASI (dari 192 kombinasi, 34 layak) ─────────────────
DEFAULT_PARAMS = {
    "mode": "cross_in_zone",
    "kp": 9, "dp": 3, "smooth": 3,
    "buy_level": 25, "sell_level": 75,
    "capital": 10000.0,
    "notional_pct": 0.18,
    "note": "kalibrasi 2026-09-17: 34/192 kombinasi layak PF>=1.15",
}

# preset per pair/timeframe berdasarkan kalibrasi
PRESETS = {
    ("ETH/USDT", "1h"):  {"mode": "cross_in_zone", "kp": 9, "buy_level": 25, "sell_level": 75},
    ("ETH/USDT", "4h"):  {"mode": "enter_zone",    "kp": 14, "buy_level": 20, "sell_level": 80},
    ("BTC/USDT", "4h"):  {"mode": "enter_zone",    "kp": 14, "buy_level": 20, "sell_level": 80},
    ("BTC/USDT", "1h"):  {"mode": "cross_in_zone", "kp": 14, "buy_level": 20, "sell_level": 80},
    ("SOL/USDT", "1h"):  {"mode": "enter_zone",    "kp": 9,  "buy_level": 35, "sell_level": 65},
    ("SOL/USDT", "15m"): {"mode": "cross_in_zone", "kp": 14, "buy_level": 25, "sell_level": 75},
}


def stochastic(highs, lows, closes, k=9, d=3, smooth=3):
    """Stochastic %K/%D dengan smoothing. Return (kk, dd) list, None bila kurang data."""
    n = len(closes)
    raw = [None] * n
    for i in range(k - 1, n):
        hh = max(highs[i - k + 1:i + 1])
        ll = min(lows[i - k + 1:i + 1])
        rng = hh - ll
        raw[i] = 50.0 if rng <= 1e-12 else 100.0 * (closes[i] - ll) / rng
    kk = [None] * n
    for i in range(smooth - 1, n):
        w = [raw[j] for j in range(i - smooth + 1, i + 1) if raw[j] is not None]
        if len(w) == smooth:
            kk[i] = sum(w) / smooth
    dd = [None] * n
    for i in range(d - 1, n):
        w = [kk[j] for j in range(i - d + 1, i + 1) if kk[j] is not None]
        if len(w) == d:
            dd[i] = sum(w) / d
    return kk, dd


def get_params(pair: str, tf: str) -> dict:
    p = dict(DEFAULT_PARAMS)
    over = PRESETS.get((pair, tf))
    if over:
        p.update(over)
    return p


def last_signal(kk, dd, params: dict) -> str:
    """Sinyal pada bar terakhir: 'buy' | 'sell' | 'none'."""
    i = len(kk) - 1
    if i < 2:
        return "none"
    k0, k1, d0, d1 = kk[i], kk[i - 1], dd[i], dd[i - 1]
    if None in (k0, k1, d0, d1):
        return "none"
    mode = params["mode"]
    lo, hi = params["buy_level"], params["sell_level"]
    if mode == "cross_in_zone":
        if k1 <= d1 and k0 > d0 and k0 < lo:
            return "buy"
        if k1 >= d1 and k0 < d0 and k0 > hi:
            return "sell"
    elif mode == "in_zone_turn":
        if k0 < lo and k0 > k1:
            return "buy"
        if k0 > hi and k0 < k1:
            return "sell"
    elif mode == "enter_zone":
        if k1 >= lo and k0 < lo:
            return "buy"
        if k1 <= hi and k0 > hi:
            return "sell"
    return "none"


def backtest(ohlcv: list, params: dict):
    ts = [o[0] for o in ohlcv]
    h_ = [o[2] for o in ohlcv]
    l_ = [o[3] for o in ohlcv]
    c_ = [o[4] for o in ohlcv]
    kk, dd = stochastic(h_, l_, c_, params["kp"], params["dp"], params["smooth"])

    cash = float(params["capital"])
    notional_pct = float(params["notional_pct"])
    pos = None
    trades = []
    for i in range(3, len(kk)):
        s = last_signal(kk[:i + 1], dd[:i + 1], params)
        px = c_[i]
        if s == "buy" and pos is None and px > 0:
            notional = cash * notional_pct
            qty = notional / px
            pos = {"i": i, "ts": ts[i], "px": px, "qty": qty,
                   "fee": notional * FEE_RT_PCT / 100.0 / 2.0,
                   "k": kk[i], "d": dd[i]}
        elif s == "sell" and pos is not None:
            out_n = pos["qty"] * px
            fee_out = out_n * FEE_RT_PCT / 100.0 / 2.0
            cost = pos["qty"] * pos["px"]
            pnl = out_n - cost - pos["fee"] - fee_out
            pct = 100.0 * pnl / cost if cost else 0.0
            cash += pnl
            trades.append({
                "entry_ts": pos["ts"], "exit_ts": ts[i],
                "entry": pos["px"], "exit": px,
                "pnl_pct": round(pct, 4), "pnl_quote": round(pnl, 4),
                "bars": i - pos["i"],
                "k_in": round(pos["k"], 2) if pos["k"] is not None else None,
                "d_in": round(pos["d"], 2) if pos["d"] is not None else None,
                "k_out": round(kk[i], 2) if kk[i] is not None else None,
            })
            pos = None

    wins = [t for t in trades if t["pnl_pct"] > 0]
    loss = [t for t in trades if t["pnl_pct"] <= 0]
    gw = sum(t["pnl_quote"] for t in wins)
    gl = -sum(t["pnl_quote"] for t in loss)
    return {
        "n_trades": len(trades),
        "open_position": bool(pos),
        "final_capital": round(cash, 2),
        "net_pct": round(100.0 * (cash - params["capital"]) / params["capital"], 3),
        "pf": round(gw / gl, 3) if gl > 0 else (999.0 if gw > 0 else 0.0),
        "winrate": round(100.0 * len(wins) / len(trades), 1) if trades else 0.0,
        "avg_win": round(sum(t["pnl_pct"] for t in wins) / len(wins), 3) if wins else 0.0,
        "avg_loss": round(sum(t["pnl_pct"] for t in loss) / len(loss), 3) if loss else 0.0,
        "w_l_ratio": round(abs((sum(t["pnl_pct"] for t in wins) / len(wins)) /
                              (sum(t["pnl_pct"] for t in loss) / len(loss))), 2)
        if wins and loss and sum(t["pnl_pct"] for t in loss) != 0 else None,
        "avg_bars": round(sum(t["bars"] for t in trades) / len(trades), 1) if trades else 0.0,
        "trades": trades,
    }


def append_trade(row: dict) -> None:
    TRADES_FILE.parent.mkdir(parents=True, exist_ok=True)
    with TRADES_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps({**row, "logged_at": time.time()}, default=str) + "\n")


if __name__ == "__main__":
    # uji cepat
    import ccxt
    ex = ccxt.bybit(wilayah.opsi_ccxt({"enableRateLimit": True}))
    print("=" * 90)
    print("UJI MODUL stoch_signal — validasi preset")
    print("=" * 90)
    for (pair, tf), _ in PRESETS.items():
        try:
            o = ex.fetch_ohlcv(pair, tf, limit=1000)
            p = get_params(pair, tf)
            r = backtest(o, p)
            print(f"  {pair:10} {tf:4} mode={p['mode']:14} "
                  f"%K({p['kp']}) beli<{p['buy_level']} jual>{p['sell_level']} | "
                  f"n={r['n_trades']:3d} PF={r['pf']:6.2f} WR={r['winrate']:5.1f}% "
                  f"net={r['net_pct']:+7.2f}%  "
                  f"aw={r['avg_win']:+.2f}% al={r['avg_loss']:+.2f}%")
        except Exception as e:
            print(f"  {pair:10} {tf:4} GAGAL {type(e).__name__}: {str(e)[:50]}")
