# Project layout — Javris swing bot (Bybit USDT)

## Entry points

| Path | Role |
|------|------|
| `main.py` | Trading loop (scan → decide → execute → persist) |
| `dashboard/server.py` | HTML dashboard (port 8600, zero-API) |
| `ui/dashboard.py` | Terminal dashboard (Rich) — optional |
| `scripts/start_trading_bot.sh` | Start bot via LaunchAgent |
| `scripts/start_html_dashboard.sh` | Start HTML dashboard |

## Code flow (one cycle)

```
main.py
  ├─ data.py              OHLCV, balances, tickers (Bybit REST/WS)
  ├─ core/analysis/       market_scanner, pair_validation, orderbook
  ├─ strategy.py          signal scoring + regime
  ├─ core/intelligence/    decision_pipeline, consensus, ranking
  ├─ execution.py         paper + live engines, position lifecycle
  ├─ bybit_executor.py    live orders (buy/sell/cancel)
  ├─ core/ml/shadow_*     shadow lab (research, no live orders)
  └─ core/ops/            runtime_state, health, reconciliation
```

## Directory map

```
config.py, data.py, execution.py, main.py   # root orchestration
bybit_executor.py, capital_tracker.py       # exchange + treasury
strategy.py, signal_engine.py, grid_strategy.py
core/                                       # production modules
  analysis/     intelligence/   execution/   ml/   ops/   persistence/
  exchange/     risk/           recovery/    portfolio/
data/                                       # runtime state (gitignored live files)
  live/         runtime_state.json, closed_positions.json, …
  shadow/       shadow research snapshots
  ml/           learning JSON, shadow portfolios
  trades.jsonl, trade_history.json, capital_accounting.json
runtime/                                    # ephemeral caches (cooldown, metadata, …)
logs/                                       # bot logs
health/                                     # safe_mode, integrity snapshots
scripts/                                    # ops, audits, backfill, start/stop
tests/                                      # pytest suite
ui/streamlit/                               # dashboard panels + loaders
deploy/                                     # macOS LaunchAgent plists
shared_learning/                            # optional swing export bridge
```

## Top-level zones (placeholders)

`live/`, `shadow/`, `backtest/`, `training/` at repo root are structural placeholders (`.gitkeep`). Active data lives under `data/live/`, `data/shadow/`, etc.

## State files (canonical)

| Purpose | Path |
|---------|------|
| Live dashboard feed | `data/live/runtime_state.json` |
| Open live positions | `data/live_positions.json` |
| Trade log | `data/trades.jsonl` |
| Capital baseline | `capital.json` (repo root) |
| Risk state | `data/risk_state.json` |
| Engine version | `runtime/metadata/engine_metadata.json` |

Legacy root copies (`positions.json`, `trades.jsonl`, `risk_state.json`) are not used — remove if present.

## Money field naming

- **Code & new JSON writes:** use `*_quote` (e.g. `pnl_quote`, `spent_quote`, `current_price_quote`).
- **Legacy reads:** `core/persistence/money_fields.py` still accepts old `*_idr` keys in stored JSON/CSV.
- **`.env`:** prefer `*_QUOTE` vars; old `*_IDR` env names still work via `_env()` fallback in `config.py`.
