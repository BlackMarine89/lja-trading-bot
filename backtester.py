"""
backtester.py — Simple OHLCV backtesting framework.

Usage:
    from backtester import Backtester
    bt = Backtester(initial_capital=10_000_000)
    results = bt.run(pairs=["BTC/IDR", "ETH/IDR"], start="2024-01-01", end="2024-12-31")
    bt.print_report(results)

The backtester replays historical OHLCV data and fires the same
signal_engine logic, simulating entries and exits with configurable
fee and slippage assumptions.

Limitations (by design — keep it simple):
  • One position per pair at a time
  • Limit orders filled at next-candle open (conservative)
  • No partial fills
  • No order book depth simulation
"""

from dataclasses import dataclass, field
from typing import Optional
import pandas as pd
import numpy as np

import config
from core.logging.logger import get_logger
import core.analysis.market_scanner as scanner
from signal_engine import _prepare, _check_breakout, _check_pullback
from signal_engine import has_volume_spike

log = get_logger("backtester")


# ══════════════════════════════════════════════
# BACKTEST TRADE RECORD
# ══════════════════════════════════════════════
@dataclass
class BTTrade:
    pair:         str
    signal_type:  str
    entry_time:   pd.Timestamp
    entry_price:  float
    qty:          float
    stop_loss:    float
    take_profit:  float
    exit_time:    Optional[pd.Timestamp] = None
    exit_price:   float = 0.0
    exit_reason:  str   = ""
    pnl_quote:      float = 0.0
    pnl_pct:      float = 0.0


@dataclass
class BTResults:
    initial_capital: float
    final_capital:   float
    trades:          list = field(default_factory=list)

    @property
    def total_pnl(self) -> float:
        return sum(t.pnl_quote for t in self.trades)

    @property
    def win_rate(self) -> float:
        wins = sum(1 for t in self.trades if t.pnl_quote > 0)
        return wins / len(self.trades) if self.trades else 0.0

    @property
    def profit_factor(self) -> float:
        gross_win  = sum(t.pnl_quote for t in self.trades if t.pnl_quote > 0)
        gross_loss = abs(sum(t.pnl_quote for t in self.trades if t.pnl_quote < 0))
        return gross_win / gross_loss if gross_loss > 0 else float("inf")

    @property
    def max_drawdown(self) -> float:
        if not self.trades:
            return 0.0
        equity = self.initial_capital
        peak   = equity
        max_dd = 0.0
        for t in self.trades:
            equity += t.pnl_quote
            peak    = max(peak, equity)
            dd      = (peak - equity) / peak
            max_dd  = max(max_dd, dd)
        return max_dd


# ══════════════════════════════════════════════
# BACKTESTER
# ══════════════════════════════════════════════
class Backtester:

    def __init__(self, initial_capital: float = config.BACKTEST_INITIAL_CAPITAL) -> None:
        self.initial_capital = initial_capital
        self.fee_pct         = config.BACKTEST_FEE_PCT
        self.slippage_pct    = config.BACKTEST_SLIPPAGE_PCT

    def _fetch_historical(
        self, pair: str, timeframe: str, limit: int = 500
    ) -> pd.DataFrame:
        """Fetch historical OHLCV via Binance proxy."""
        return scanner.fetch_ohlcv(pair, timeframe=timeframe, limit=limit)

    def run(
        self,
        pairs:     list[str],
        timeframe: str = config.SCAN_TIMEFRAME,
        limit:     int = 500,
    ) -> BTResults:
        """
        Run a backtest on the given pairs.

        For each pair:
          1. Fetch OHLCV history
          2. Walk forward candle by candle
          3. At each step, check for a signal (as if running live)
          4. Simulate entry at next-candle open + slippage
          5. Walk forward until SL or TP is hit
          6. Record the trade
        """
        all_trades: list[BTTrade] = []
        capital = self.initial_capital

        for pair in pairs:
            log.info(f"[BACKTEST] Running {pair}...")
            df = self._fetch_historical(pair, timeframe, limit)

            if df is None or len(df) < config.MIN_CANDLE_BARS + 5:
                log.warning(f"[BACKTEST] {pair}: insufficient data")
                continue

            df_prepared = _prepare(df)
            pair_trades = self._run_pair(pair, df_prepared, capital)
            all_trades.extend(pair_trades)

            # Update running capital
            for t in pair_trades:
                capital += t.pnl_quote

        results = BTResults(
            initial_capital = self.initial_capital,
            final_capital   = capital,
            trades          = sorted(all_trades, key=lambda t: t.entry_time),
        )
        return results

    def _run_pair(
        self, pair: str, df: pd.DataFrame, capital: float
    ) -> list[BTTrade]:
        trades     = []
        in_trade   = False
        current    = None   # BTTrade in progress

        min_bars = config.MIN_CANDLE_BARS

        for i in range(min_bars, len(df) - 1):
            window = df.iloc[:i + 1]
            last   = window.iloc[-1]

            if not in_trade:
                # ── Check for signal ──
                signal = self._evaluate_signal(pair, window)
                if signal is None:
                    continue

                # Entry at next candle open + slippage
                next_open   = df["open"].iloc[i + 1]
                entry_price = next_open * (1 + self.slippage_pct)
                entry_time  = df.index[i + 1]

                stop_loss   = entry_price * (1 - signal.stop_pct)
                take_profit = entry_price * (1 + signal.tp_pct)

                # Risk-based sizing (simple: 2% of capital)
                risk_idr  = capital * config.MAX_RISK_PER_TRADE_PCT
                stop_dist = entry_price * signal.stop_pct
                qty       = risk_idr / stop_dist if stop_dist > 0 else 0

                if qty * entry_price < config.MIN_ORDER_VALUE_QUOTE:
                    continue

                # Entry fee
                entry_cost = qty * entry_price
                fee_entry  = entry_cost * self.fee_pct

                current = BTTrade(
                    pair        = pair,
                    signal_type = signal.signal_type,
                    entry_time  = entry_time,
                    entry_price = entry_price,
                    qty         = qty,
                    stop_loss   = stop_loss,
                    take_profit = take_profit,
                )
                in_trade = True
                log.debug(
                    f"[BACKTEST] {pair} ENTRY | {entry_time} | "
                    f"price={entry_price:.4f} sl={stop_loss:.4f} tp={take_profit:.4f}"
                )

            else:
                # ── Check for exit ──
                candle_low  = last["low"]
                candle_high = last["high"]
                exit_time   = df.index[i]

                # SL hit
                if candle_low <= current.stop_loss:
                    exit_price  = current.stop_loss * (1 - self.slippage_pct)
                    exit_reason = "STOP LOSS"
                # TP hit
                elif candle_high >= current.take_profit:
                    exit_price  = current.take_profit * (1 - self.slippage_pct)
                    exit_reason = "TAKE PROFIT"
                else:
                    continue  # still in trade

                fee_exit = current.qty * exit_price * self.fee_pct
                gross    = (exit_price - current.entry_price) * current.qty
                net_pnl  = gross - fee_exit - (current.entry_price * current.qty * self.fee_pct)
                pnl_pct  = (exit_price - current.entry_price) / current.entry_price

                current.exit_time   = exit_time
                current.exit_price  = exit_price
                current.exit_reason = exit_reason
                current.pnl_quote     = net_pnl
                current.pnl_pct     = pnl_pct

                capital  += net_pnl
                trades.append(current)

                log.debug(
                    f"[BACKTEST] {pair} EXIT [{exit_reason}] | "
                    f"{exit_time} | price={exit_price:.4f} "
                    f"pnl={net_pnl:+.0f} IDR ({pnl_pct*100:+.2f}%)"
                )
                in_trade = False
                current  = None

        return trades

    def _evaluate_signal(self, pair: str, df: pd.DataFrame):
        """Check for signal on the given windowed DataFrame."""
        # Volume spike check (same as live)
        if not has_volume_spike(df):
            return None
        sig = _check_breakout(pair, df)
        if sig is None:
            sig = _check_pullback(pair, df)
        return sig

    def print_report(self, results: BTResults) -> None:
        """Print a formatted performance report."""
        r = results
        sep = "═" * 55

        print(f"\n{sep}")
        print("  BACKTEST REPORT")
        print(sep)
        print(f"  Initial capital : {r.initial_capital:>15,.0f} IDR")
        print(f"  Final capital   : {r.final_capital:>15,.0f} IDR")
        print(f"  Total PNL       : {r.total_pnl:>+15,.0f} IDR")
        print(f"  Return          : {(r.final_capital/r.initial_capital - 1)*100:>+14.2f}%")
        print(f"  Total trades    : {len(r.trades):>15}")
        print(f"  Win rate        : {r.win_rate*100:>14.1f}%")
        print(f"  Profit factor   : {r.profit_factor:>15.2f}")
        print(f"  Max drawdown    : {r.max_drawdown*100:>14.2f}%")
        print(sep)

        if not r.trades:
            print("  No trades executed.")
            return

        wins  = [t for t in r.trades if t.pnl_quote > 0]
        losss = [t for t in r.trades if t.pnl_quote <= 0]

        if wins:
            print(f"  Avg win         : {np.mean([t.pnl_pct for t in wins])*100:>+14.2f}%")
        if losss:
            print(f"  Avg loss        : {np.mean([t.pnl_pct for t in losss])*100:>+14.2f}%")

        by_type = {}
        for t in r.trades:
            by_type.setdefault(t.signal_type, []).append(t)
        for stype, tlist in by_type.items():
            wins_n = sum(1 for t in tlist if t.pnl_quote > 0)
            print(
                f"  {stype:15} | trades={len(tlist):3} "
                f"wins={wins_n:3} ({wins_n/len(tlist)*100:.0f}%)"
            )

        print(f"\n  Last 5 trades:")
        for t in r.trades[-5:]:
            print(
                f"    {t.pair:12} [{t.signal_type:9}] "
                f"{str(t.entry_time)[:16]} → {str(t.exit_time)[:16]} | "
                f"{t.exit_reason:15} | {t.pnl_pct*100:+.2f}%"
            )
        print(sep + "\n")
