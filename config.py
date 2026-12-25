"""
config.py — Single source of truth for ALL parameters.

TRADING_MODE  in .env:
  "paper" → simulated, no real orders, no credentials required
  "live"  → real exchange account; API keys mandatory for active EXCHANGE

All variables used anywhere in the system are defined here.
Safe-access pattern (getattr) is used in main.py
as an extra guard, but every variable IS defined in this file.
"""

import os
from dotenv import load_dotenv

load_dotenv()


def _env(primary: str, legacy: str | None, default: str) -> str:
    """Read env var (legacy fallback name ignored — Indodax removed)."""
    return os.getenv(primary, default)


def _env_float(primary: str, legacy: str | None, default: str) -> float:
    return float(_env(primary, legacy, default) or default)


def _env_int(primary: str, legacy: str | None, default: str) -> int:
    return int(_env(primary, legacy, default) or default)

# ══════════════════════════════════════════════════════
# EXCHANGE SELECTION — defined early, used throughout
# ══════════════════════════════════════════════════════
EXCHANGE = os.getenv("EXCHANGE", "binance").strip().lower()
_EXCHANGE_MODE = EXCHANGE

# ══════════════════════════════════════════════════════
# CREDENTIALS  (from .env — never hardcode here)
# ══════════════════════════════════════════════════════
# Binance (primary for this clone)
BINANCE_API_KEY    = os.getenv("BINANCE_API_KEY",    "").strip()
BINANCE_SECRET_KEY = os.getenv("BINANCE_SECRET_KEY", "").strip()
# Simple Earn (LDUSDT, LDBTC, …) — not spot tickers like LDO (Lido)
BINANCE_IGNORE_WALLET_ASSETS = os.getenv("BINANCE_IGNORE_WALLET_ASSETS", "LDUSDT").strip()
BINANCE_EARN_TOKEN_PREFIX = os.getenv("BINANCE_EARN_TOKEN_PREFIX", "LD").strip().upper()
BINANCE_ENTRY_AS_SOURCE_OF_TRUTH = os.getenv("BINANCE_ENTRY_AS_SOURCE_OF_TRUTH", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
BINANCE_SPOT_COST_CACHE_TTL_S = float(os.getenv("BINANCE_SPOT_COST_CACHE_TTL_S", "300") or 300)

# Binance private user-data websocket (account / execution reports)
BINANCE_WS_ENABLED = os.getenv("BINANCE_WS_ENABLED", "1").strip().lower() in ("1", "true", "yes", "on")
BINANCE_WS_URL = os.getenv("BINANCE_WS_URL", "wss://stream.binance.com:9443/ws").strip()
BINANCE_WS_API_URL = os.getenv(
    "BINANCE_WS_API_URL", "wss://ws-api.binance.com:443/ws-api/v3"
).strip()
BINANCE_WS_PING_INTERVAL_S = float(os.getenv("BINANCE_WS_PING_INTERVAL_S", "20") or 20)
BINANCE_WS_MAX_BACKOFF_S = float(os.getenv("BINANCE_WS_MAX_BACKOFF_S", "60") or 60)
BINANCE_WS_MAIN_LOOP_STALE_S = float(os.getenv("BINANCE_WS_MAIN_LOOP_STALE_S", "300") or 300)
BINANCE_WS_MAIN_LOOP_ENSURE_EVERY_N_CYCLES = int(
    os.getenv("BINANCE_WS_MAIN_LOOP_ENSURE_EVERY_N_CYCLES", "30") or 30
)
BINANCE_WS_LISTENKEY_KEEPALIVE_S = float(os.getenv("BINANCE_WS_LISTENKEY_KEEPALIVE_S", "1800") or 1800)  # legacy; unused on WS API v3

# Binance public spot websocket (tickers)
BINANCE_PUBLIC_WS_ENABLED = os.getenv("BINANCE_PUBLIC_WS_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
BINANCE_PUBLIC_WS_URL = os.getenv(
    "BINANCE_PUBLIC_WS_URL", "wss://stream.binance.com:9443/ws"
).strip()
BINANCE_PUBLIC_WS_PING_INTERVAL_S = float(os.getenv("BINANCE_PUBLIC_WS_PING_INTERVAL_S", "20") or 20)
BINANCE_PUBLIC_WS_MAX_BACKOFF_S = float(os.getenv("BINANCE_PUBLIC_WS_MAX_BACKOFF_S", "60") or 60)
# Reconnect-storm guard: only reset the backoff after a connection survives this
# long; cool down hard when Binance rejects with "Too many requests".
BINANCE_PUBLIC_WS_STABLE_RESET_S = float(os.getenv("BINANCE_PUBLIC_WS_STABLE_RESET_S", "30") or 30)
BINANCE_PUBLIC_WS_RATELIMIT_COOLDOWN_S = float(
    os.getenv("BINANCE_PUBLIC_WS_RATELIMIT_COOLDOWN_S", "120") or 120
)
# Realtime exit bridge: let WS price ticks wake the main loop the instant a held
# position crosses its stop/target, instead of waiting out the inter-cycle sleep.
REALTIME_EXIT_SIGNAL_ENABLED = os.getenv("REALTIME_EXIT_SIGNAL_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
# Publish profit-watch floor to WS bridge so retraces wake the loop (not only hard SL/TP).
REALTIME_EXIT_PUBLISH_PROFIT_FLOOR = os.getenv(
    "REALTIME_EXIT_PUBLISH_PROFIT_FLOOR", "1"
).strip().lower() in ("1", "true", "yes", "on")
REALTIME_FLOOR_SYNC_STOP_ENABLED = os.getenv(
    "REALTIME_FLOOR_SYNC_STOP_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
REALTIME_EXIT_WAKE_MIN_INTERVAL_S = float(
    os.getenv("REALTIME_EXIT_WAKE_MIN_INTERVAL_S", "1.5") or 1.5
)
# Run check_positions during long parallel screening waits (main thread only).
POSITION_MONITOR_HEARTBEAT_SEC = float(
    os.getenv("POSITION_MONITOR_HEARTBEAT_SEC", "2") or 2
)
# Fast position plane: wallet truth + forced orphan adopt (independent of screening cycle).
POSITION_PLANE_ENABLED = os.getenv("POSITION_PLANE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
POSITION_PLANE_INTERVAL_S = float(os.getenv("POSITION_PLANE_INTERVAL_S", "45") or 45)
# Post-restart REST grace: defer heavy scan during warm-up; cap stage-2 depth early boot.
KUNCI_DARURAT_ENABLED = os.getenv("KUNCI_DARURAT_ENABLED", "0").strip().lower() in ("1", "true", "yes")
BOOT_API_GRACE_SEC = float(os.getenv("BOOT_API_GRACE_SEC", "120") or 120)
BOOT_SCAN_DEFER_DURING_WARMUP = os.getenv("BOOT_SCAN_DEFER_DURING_WARMUP", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
BOOT_SCAN_STAGE2_CAP = int(os.getenv("BOOT_SCAN_STAGE2_CAP", "6") or 6)
BOOT_SCAN_STAGE1_TOP_CAP = int(os.getenv("BOOT_SCAN_STAGE1_TOP_CAP", "40") or 40)
# Binance REST weight/min (6000 exchange limit — stay ~90% via internal budget).
_API_WEIGHT_DEFAULT = "5500" if _EXCHANGE_MODE == "binance" else "0"
API_BUDGET_WEIGHT_PER_MINUTE = int(
    os.getenv("API_BUDGET_WEIGHT_PER_MINUTE", _API_WEIGHT_DEFAULT) or _API_WEIGHT_DEFAULT
)
# CPU threads reserved for main loop + WS (screen pool = cores - reserve).
SCREEN_CPU_RESERVE_THREADS = int(os.getenv("SCREEN_CPU_RESERVE_THREADS", "2") or 2)
# OHLCV prewarm uses the aux global pool in bounded batches (not the screen pool).
SCREENING_PREWARM_MAX_INFLIGHT = int(os.getenv("SCREENING_PREWARM_MAX_INFLIGHT", "6") or 6)
# Skip shadow API feeds in cycles that just ran a heavy live screen (avoid overlap).
SHADOW_DEFER_WHEN_LIVE_SCREEN_ACTIVE = os.getenv(
    "SHADOW_DEFER_WHEN_LIVE_SCREEN_ACTIVE", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_DEFER_MIN_SCREENED_PAIRS = int(
    os.getenv("SHADOW_DEFER_MIN_SCREENED_PAIRS", "12") or 12
)
# Shadow lab market data — AscendEX lane (isolated budget; does not use Binance/Bybit pools).
SHADOW_MARKET_DATA_SOURCE = os.getenv("SHADOW_MARKET_DATA_SOURCE", "ascendex").strip().lower()
SHADOW_ASCENDEX_BYPASS_DEFER = os.getenv("SHADOW_ASCENDEX_BYPASS_DEFER", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_ASCENDEX_REQUIRE_BYBIT_LISTED = os.getenv(
    "SHADOW_ASCENDEX_REQUIRE_BYBIT_LISTED", "1"
).strip().lower() in ("1", "true", "yes", "on")
ASCENDEX_API_KEY = os.getenv("ASCENDEX_API_KEY", "").strip()
ASCENDEX_SECRET_KEY = os.getenv("ASCENDEX_SECRET_KEY", "").strip()
ASCENDEX_BUDGET_PER_MINUTE = int(os.getenv("ASCENDEX_BUDGET_PER_MINUTE", "120") or 120)
ASCENDEX_CACHE_TTL_S = float(os.getenv("ASCENDEX_CACHE_TTL_S", "45") or 45)
ASCENDEX_UNIVERSE_CACHE_TTL_S = float(
    os.getenv("ASCENDEX_UNIVERSE_CACHE_TTL_S", str(6 * 3600)) or 6 * 3600
)
# Live screening backup when Binance primary lane is unhealthy (secondary to OHLCV_SOURCE=binance).
SCREENING_BACKUP_ENABLED = os.getenv("SCREENING_BACKUP_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SCREENING_BACKUP_SOURCE = os.getenv("SCREENING_BACKUP_SOURCE", "ascendex").strip().lower()
SCREENING_BACKUP_ON_BINANCE_WS_DOWN = os.getenv(
    "SCREENING_BACKUP_ON_BINANCE_WS_DOWN", "1"
).strip().lower() in ("1", "true", "yes", "on")
SCREENING_BACKUP_ON_BINANCE_IP_BAN = os.getenv(
    "SCREENING_BACKUP_ON_BINANCE_IP_BAN", "1"
).strip().lower() in ("1", "true", "yes", "on")
SCREENING_BACKUP_ON_WEIGHT_PRESSURE = os.getenv(
    "SCREENING_BACKUP_ON_WEIGHT_PRESSURE", "1"
).strip().lower() in ("1", "true", "yes", "on")
SCREENING_BACKUP_ON_EMPTY_PRIMARY = os.getenv(
    "SCREENING_BACKUP_ON_EMPTY_PRIMARY", "1"
).strip().lower() in ("1", "true", "yes", "on")
SCREENING_BACKUP_REQUIRE_BYBIT = os.getenv("SCREENING_BACKUP_REQUIRE_BYBIT", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SCREENING_BACKUP_WEIGHT_PRESSURE_RATIO = float(
    os.getenv("SCREENING_BACKUP_WEIGHT_PRESSURE_RATIO", "0.85") or 0.85
)
BINANCE_PUBLIC_WS_MAX_CACHE_AGE_S = float(os.getenv("BINANCE_PUBLIC_WS_MAX_CACHE_AGE_S", "5") or 5)
BINANCE_PUBLIC_WS_REALTIME_MAX_AGE_S = float(os.getenv("BINANCE_PUBLIC_WS_REALTIME_MAX_AGE_S", "2") or 2)
BINANCE_PUBLIC_WS_MAX_SUBSCRIPTIONS = int(os.getenv("BINANCE_PUBLIC_WS_MAX_SUBSCRIPTIONS", "50") or 50)
BINANCE_PUBLIC_WS_SUB_BATCH = int(os.getenv("BINANCE_PUBLIC_WS_SUB_BATCH", "10") or 10)
BINANCE_PUBLIC_WS_SYNC_EVERY_N_CYCLES = int(
    os.getenv("BINANCE_PUBLIC_WS_SYNC_EVERY_N_CYCLES", "1") or 1
)
BINANCE_PUBLIC_WS_ENSURE_EVERY_N_CYCLES = int(
    os.getenv("BINANCE_PUBLIC_WS_ENSURE_EVERY_N_CYCLES", "60") or 60
)
BINANCE_PUBLIC_WS_MAIN_LOOP_STALE_S = float(
    os.getenv("BINANCE_PUBLIC_WS_MAIN_LOOP_STALE_S", "120") or 120
)
BINANCE_PUBLIC_WS_HEALTH_INTERVAL_S = float(
    os.getenv("BINANCE_PUBLIC_WS_HEALTH_INTERVAL_S", "30") or 30
)
BINANCE_PUBLIC_WS_TICKER_FIRST = os.getenv("BINANCE_PUBLIC_WS_TICKER_FIRST", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
# All-market ticker via ONE !ticker@arr stream (whole market, realtime) instead
# of per-pair @ticker subscriptions + REST fetch_tickers. Feeds screening bulk
# cache with zero REST. Set 0 to revert to per-pair tickers.
BINANCE_PUBLIC_WS_ALL_MARKET_TICKER = os.getenv(
    "BINANCE_PUBLIC_WS_ALL_MARKET_TICKER", "1"
).strip().lower() in ("1", "true", "yes", "on")

# Binance public kline websocket (OHLCV incremental) — disable if REST/WS rate limits
BINANCE_KLINE_WS_ENABLED = os.getenv("BINANCE_KLINE_WS_ENABLED", "0").strip().lower() in (
    "1", "true", "yes", "on",
) if _EXCHANGE_MODE == "binance" else os.getenv("BINANCE_KLINE_WS_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
BINANCE_KLINE_WS_MAX_AGE_S = float(os.getenv("BINANCE_KLINE_WS_MAX_AGE_S", "120") or 120)
BINANCE_KLINE_WS_MAX_SUBSCRIPTIONS = int(os.getenv("BINANCE_KLINE_WS_MAX_SUBSCRIPTIONS", "80") or 80)
BINANCE_KLINE_WS_MAX_PAIRS = int(
    os.getenv(
        "BINANCE_KLINE_WS_MAX_PAIRS",
        "72" if _EXCHANGE_MODE == "binance" else "40",
    )
    or ("72" if _EXCHANGE_MODE == "binance" else "40")
)
BINANCE_KLINE_TIMEFRAMES = os.getenv(
    "BINANCE_KLINE_TIMEFRAMES",
    "1h,4h,1d" if _EXCHANGE_MODE == "binance" else "1m,5m,15m,1h,4h,1d",
).strip()

# Global thread pool + predictive single-pass + smart orderbook cache
GLOBAL_EXECUTOR_MAX_WORKERS = int(os.getenv("GLOBAL_EXECUTOR_MAX_WORKERS", "8") or 8)
PREDICTIVE_SINGLE_PASS_ENABLED = os.getenv("PREDICTIVE_SINGLE_PASS_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
SMART_ORDERBOOK_CACHE_ENABLED = os.getenv("SMART_ORDERBOOK_CACHE_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
SMART_ORDERBOOK_TTL_HIGH_VOL = float(os.getenv("SMART_ORDERBOOK_TTL_HIGH_VOL", "10") or 10)
SMART_ORDERBOOK_TTL_MED_VOL = float(os.getenv("SMART_ORDERBOOK_TTL_MED_VOL", "20") or 20)
SMART_ORDERBOOK_TTL_LOW_VOL = float(os.getenv("SMART_ORDERBOOK_TTL_LOW_VOL", "45") or 45)
SMART_ORDERBOOK_HIGH_VOL_QUOTE = float(os.getenv("SMART_ORDERBOOK_HIGH_VOL_QUOTE", "50000000") or 50000000)
SMART_ORDERBOOK_MED_VOL_QUOTE = float(os.getenv("SMART_ORDERBOOK_MED_VOL_QUOTE", "5000000") or 5000000)
PERF_REPORT_EVERY_N_CYCLES = int(os.getenv("PERF_REPORT_EVERY_N_CYCLES", "10") or 10)
SCREENING_SHARD_ENABLED = os.getenv("SCREENING_SHARD_ENABLED", "0").strip().lower() in (
    "1", "true", "yes", "on",
)

# Bybit (legacy — unused when EXCHANGE=binance)
BYBIT_API_KEY    = os.getenv("BYBIT_API_KEY",    "").strip()
BYBIT_SECRET_KEY = os.getenv("BYBIT_SECRET_KEY", "").strip()
# 19 Okt 2026 (Pemilik): AKUN DEMO Bybit. BYBIT_DEMO=1 -> kunci demo dipakai (kunci akun sungguhan TIDAK dipakai) dan semua koneksi akun
# diarahkan ke server demo (api-demo.bybit.com / stream-demo.bybit.com) di data.py, bybit_executor.py, bybit_ws_manager.py.
BYBIT_DEMO = os.getenv("BYBIT_DEMO", "0").strip().lower() in ("1", "true", "on", "yes")
if BYBIT_DEMO:
    BYBIT_API_KEY = os.getenv("BYBIT_DEMO_API_KEY", "").strip()
    BYBIT_SECRET_KEY = os.getenv("BYBIT_DEMO_SECRET", "").strip()
# Wilayah akun (global / indonesia): alamat REST, websocket, dan data pasar. Nilai salah atau demo+indonesia menghentikan bot di sini.
from core.exchange import wilayah as _wilayah  # noqa: E402
BYBIT_WILAYAH = _wilayah.wilayah()
# Penjaga keras: mode live dengan uang ASLI hanya bila Pemilik menyalakan LIVE_UANG_ASLI=1 secara sadar.
LIVE_UANG_ASLI = os.getenv("LIVE_UANG_ASLI", "0").strip() == "1"

# Bybit V5 private websocket (order / execution / wallet) — infrastructure only
BYBIT_WS_ENABLED = os.getenv("BYBIT_WS_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
BYBIT_WS_URL = (os.getenv("BYBIT_WS_URL", "") or _wilayah.ws("/v5/private")).strip()
BYBIT_WS_PING_INTERVAL_S = float(os.getenv("BYBIT_WS_PING_INTERVAL_S", "20") or 20)
BYBIT_WS_MAX_CACHE_AGE_S = float(os.getenv("BYBIT_WS_MAX_CACHE_AGE_S", "120") or 120)
BYBIT_WS_HEALTH_INTERVAL_S = float(os.getenv("BYBIT_WS_HEALTH_INTERVAL_S", "30") or 30)
BYBIT_WS_MAX_BACKOFF_S = float(os.getenv("BYBIT_WS_MAX_BACKOFF_S", "60") or 60)
# Main-loop WS watchdog (complements internal health thread).
BYBIT_WS_MAIN_LOOP_ENSURE_EVERY_N_CYCLES = int(
    os.getenv("BYBIT_WS_MAIN_LOOP_ENSURE_EVERY_N_CYCLES", "30") or 30
)
# Stale threshold uses transport liveness (auth/pong), not idle private data events.
BYBIT_WS_MAIN_LOOP_STALE_S = float(os.getenv("BYBIT_WS_MAIN_LOOP_STALE_S", "300") or 300)
BYBIT_WS_STORM_RECONNECTS_PER_HOUR = int(
    os.getenv("BYBIT_WS_STORM_RECONNECTS_PER_HOUR", "20") or 20
)

# Bybit V5 public spot websocket (realtime tickers for held pairs + watchlist)
BYBIT_PUBLIC_WS_ENABLED = os.getenv("BYBIT_PUBLIC_WS_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
BYBIT_PUBLIC_WS_URL = (os.getenv("BYBIT_PUBLIC_WS_URL", "") or _wilayah.ws("/v5/public/spot")).strip()
BYBIT_PUBLIC_WS_PING_INTERVAL_S = float(
    os.getenv("BYBIT_PUBLIC_WS_PING_INTERVAL_S", "20") or 20
)
BYBIT_PUBLIC_WS_MAX_BACKOFF_S = float(
    os.getenv("BYBIT_PUBLIC_WS_MAX_BACKOFF_S", "60") or 60
)
BYBIT_PUBLIC_WS_MAX_CACHE_AGE_S = float(
    os.getenv("BYBIT_PUBLIC_WS_MAX_CACHE_AGE_S", "5") or 5
)
BYBIT_PUBLIC_WS_REALTIME_MAX_AGE_S = float(
    os.getenv("BYBIT_PUBLIC_WS_REALTIME_MAX_AGE_S", "2") or 2
)
BYBIT_PUBLIC_WS_MAX_SUBSCRIPTIONS = int(
    os.getenv("BYBIT_PUBLIC_WS_MAX_SUBSCRIPTIONS", "50") or 50
)
BYBIT_PUBLIC_WS_WATCHLIST_TOP_N = int(
    os.getenv("BYBIT_PUBLIC_WS_WATCHLIST_TOP_N", "30") or 30
)
BYBIT_PUBLIC_WS_SUB_BATCH = int(os.getenv("BYBIT_PUBLIC_WS_SUB_BATCH", "10") or 10)
BYBIT_PUBLIC_WS_TICKER_FIRST = os.getenv("BYBIT_PUBLIC_WS_TICKER_FIRST", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
BYBIT_PUBLIC_WS_SYNC_EVERY_N_CYCLES = int(
    os.getenv("BYBIT_PUBLIC_WS_SYNC_EVERY_N_CYCLES", "1") or 1
)
BYBIT_PUBLIC_WS_ENSURE_EVERY_N_CYCLES = int(
    os.getenv("BYBIT_PUBLIC_WS_ENSURE_EVERY_N_CYCLES", "60") or 60
)
BYBIT_PUBLIC_WS_HEALTH_INTERVAL_S = float(
    os.getenv("BYBIT_PUBLIC_WS_HEALTH_INTERVAL_S", "30") or 30
)
BYBIT_PUBLIC_WS_MAIN_LOOP_STALE_S = float(
    os.getenv("BYBIT_PUBLIC_WS_MAIN_LOOP_STALE_S", "120") or 120
)
# Public WS kline — patch forming candle without REST OHLCV refresh
BYBIT_PUBLIC_WS_KLINE_ENABLED = os.getenv("BYBIT_PUBLIC_WS_KLINE_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
BYBIT_PUBLIC_WS_KLINE_TOP_N = int(os.getenv("BYBIT_PUBLIC_WS_KLINE_TOP_N", "15") or 15)
BYBIT_PUBLIC_WS_KLINE_MAX_SPECS = int(
    os.getenv("BYBIT_PUBLIC_WS_KLINE_MAX_SPECS", "40") or 40
)
BYBIT_PUBLIC_WS_KLINE_MAX_AGE_S = float(
    os.getenv("BYBIT_PUBLIC_WS_KLINE_MAX_AGE_S", "8") or 8
)
BYBIT_PUBLIC_WS_MAX_TOTAL_SUBSCRIPTIONS = int(
    os.getenv("BYBIT_PUBLIC_WS_MAX_TOTAL_SUBSCRIPTIONS", "120") or 120
)
# Rate-limit guard untuk BYBIT PUBLIC WS (Cermin Binance, ditambahkan PATCH-11B).
# Alasan: sebelumnya Bybit TIDAK punya backoff sama sekali -- bila Bybit
# merate-limit, tidak ada mekanisme mengalah. Di LIVE itu berarti posisi
# berisiko tidak bisa ditutup. Nilai default lebih sabar dari Binance.
BYBIT_PUBLIC_WS_RATELIMIT_COOLDOWN_S = float(
    os.getenv("BYBIT_PUBLIC_WS_RATELIMIT_COOLDOWN_S", "300") or 300
)
BYBIT_PUBLIC_WS_STABLE_RESET_S = float(
    os.getenv("BYBIT_PUBLIC_WS_STABLE_RESET_S", "30") or 30
)

# Tier-3 REST fallback when public WS realtime is down (automatic handoff)
TIER3_FALLBACK_ENABLED = os.getenv("TIER3_FALLBACK_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
TIER3_FALLBACK_WS_GRACE_S = float(os.getenv("TIER3_FALLBACK_WS_GRACE_S", "5") or 5)
TIER3_FALLBACK_CACHE_TTL_TICKER_SEC = float(
    os.getenv("TIER3_FALLBACK_CACHE_TTL_TICKER_SEC", "1") or 1
)
TIER3_FALLBACK_CACHE_TTL_ORDERBOOK_SEC = float(
    os.getenv("TIER3_FALLBACK_CACHE_TTL_ORDERBOOK_SEC", "2") or 2
)
TIER3_FALLBACK_CACHE_TTL_OHLCV_SEC = float(
    os.getenv("TIER3_FALLBACK_CACHE_TTL_OHLCV_SEC", "20") or 20
)
TIER3_FALLBACK_MONITOR_SLEEP_SEC = float(
    os.getenv("TIER3_FALLBACK_MONITOR_SLEEP_SEC", "0.5") or 0.5
)
TIER3_FALLBACK_BULK_EVERY_N_CYCLES = int(
    os.getenv("TIER3_FALLBACK_BULK_EVERY_N_CYCLES", "1") or 1
)
# Align bot cash/equity with Bybit UI (usdValue + totalEquity, not raw walletBalance).
BYBIT_CASH_USE_USD_VALUE = os.getenv("BYBIT_CASH_USE_USD_VALUE", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
BYBIT_EQUITY_USE_REPORTED_TOTAL = os.getenv(
    "BYBIT_EQUITY_USE_REPORTED_TOTAL", "1"
).strip().lower() in ("1", "true", "yes", "on")

# ══════════════════════════════════════════════════════
# TRADING MODE
# ══════════════════════════════════════════════════════
TRADING_MODE               = os.getenv("TRADING_MODE", "paper").strip().lower()
# Deprecated — dashboard always shows actual TRADING_MODE (paper/live).
DASHBOARD_PRESENT_AS_LIVE = os.getenv("DASHBOARD_PRESENT_AS_LIVE", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Paper runs live strategy gates + risk limits; flip to live = TRADING_MODE=live only.
PAPER_SIMULATE_LIVE = os.getenv("PAPER_SIMULATE_LIVE", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Paper starting balance — exchange-aware (override via PAPER_STARTING_BALANCE_QUOTE).
_default_paper_balance = "20000" if PAPER_SIMULATE_LIVE else "300"
PAPER_STARTING_BALANCE_QUOTE = float(
    os.getenv("PAPER_STARTING_BALANCE_QUOTE", _default_paper_balance)
    or _default_paper_balance
)

# ── Paper execution realism (Bybit spot simulation) ─────────────────────────
PAPER_EXECUTION_COSTS_ENABLED = os.getenv("PAPER_EXECUTION_COSTS_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
PAPER_FEE_RATE_TAKER = float(os.getenv("PAPER_FEE_RATE_TAKER", "0.001") or 0.001)
PAPER_FEE_RATE_MAKER = float(os.getenv("PAPER_FEE_RATE_MAKER", "0.0008") or 0.0008)
PAPER_SLIPPAGE_PCT = float(os.getenv("PAPER_SLIPPAGE_PCT", "0.0005") or 0.0005)
PAPER_SLIPPAGE_PCT_ILLIQUID = float(os.getenv("PAPER_SLIPPAGE_PCT_ILLIQUID", "0.002") or 0.002)
# ── PATCH T-C (20 Sep 2026): SLIPPAGE BERBASIS ORDERBOOK ────────────────
# MASALAH: model berbasis volume 24 jam -> 9-10 dari 23 pair OPTIMIS
#   (ZRO tarif 0,05% vs nyata 0,176%); volume 24 jam tidak memprediksi
#   kedalaman orderbook (UNI volume 93 jt -> slippage 0,083%).
# RANCANGAN: slippage_efektif = MAX(model_lama, orderbook x faktor).
#   -> TIDAK PERNAH lebih optimis dari sebelumnya (aman).
#   -> orderbook gagal -> model lama (fail-safe).
PAPER_SLIPPAGE_ORDERBOOK_ENABLED = os.getenv(
    "PAPER_SLIPPAGE_ORDERBOOK_ENABLED", "1").strip().lower() in ("1", "true", "yes", "on")
PAPER_SLIPPAGE_ORDERBOOK_FACTOR = float(
    os.getenv("PAPER_SLIPPAGE_ORDERBOOK_FACTOR", "1.5") or 1.5)
PAPER_SLIPPAGE_OB_CACHE_TTL_S = float(
    os.getenv("PAPER_SLIPPAGE_OB_CACHE_TTL_S", "60") or 60)

PAPER_SPREAD_PCT = float(os.getenv("PAPER_SPREAD_PCT", "0.0002") or 0.0002)
PAPER_LIQ_VOLUME_24H_USDT = float(os.getenv("PAPER_LIQ_VOLUME_24H_USDT", "500000") or 500000)
PAPER_LARGE_ORDER_THRESHOLD_USDT = float(
    os.getenv("PAPER_LARGE_ORDER_THRESHOLD_USDT", "1000") or 1000
)
PAPER_PARTIAL_FILL_ENABLED = os.getenv("PAPER_PARTIAL_FILL_ENABLED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
PAPER_PARTIAL_FILL_MIN_RATIO = float(os.getenv("PAPER_PARTIAL_FILL_MIN_RATIO", "0.85") or 0.85)
PAPER_PARTIAL_FILL_MAX_RATIO = float(os.getenv("PAPER_PARTIAL_FILL_MAX_RATIO", "0.95") or 0.95)

# Bybit live / paper-as-live: prioritize live monitor/entries — lighter shadow budgets.
_LIVE_PRIORITY_SHADOW = TRADING_MODE == "live" or (
    TRADING_MODE == "paper" and PAPER_SIMULATE_LIVE
)

# Bumped when signal / persistence schema changes (written into position snapshots).
STRATEGY_VERSION = os.getenv("STRATEGY_VERSION", "swing-2026-1").strip()

# ── Fee Structure — exchange-aware ───────────────────────────────────────
# Bybit spot (Reguler): 0.1% per leg taker/maker. With MNT fee payment (−25%): 0.075%.
# Set BYBIT_FEE_MNT_DISCOUNT=1 or explicit FEE_*=0.00075 in .env when paying fees in MNT.
_BYBIT_FEE_MNT = os.getenv("BYBIT_FEE_MNT_DISCOUNT", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
_DEFAULT_SPOT_FEE = "0.00075" if _BYBIT_FEE_MNT else "0.001"
FEE_TAKER_BUY = float(os.getenv("FEE_TAKER_BUY", _DEFAULT_SPOT_FEE) or _DEFAULT_SPOT_FEE)
FEE_TAKER_SELL = float(os.getenv("FEE_TAKER_SELL", _DEFAULT_SPOT_FEE) or _DEFAULT_SPOT_FEE)
FEE_MAKER_BUY = float(os.getenv("FEE_MAKER_BUY", _DEFAULT_SPOT_FEE) or _DEFAULT_SPOT_FEE)
FEE_MAKER_SELL = float(os.getenv("FEE_MAKER_SELL", _DEFAULT_SPOT_FEE) or _DEFAULT_SPOT_FEE)
# Round trip (taker both sides — worst case for breakeven / trailing floor)
FEE_ROUND_TRIP_TAKER = FEE_TAKER_BUY + FEE_TAKER_SELL
FEE_BREAKEVEN_TAKER = FEE_ROUND_TRIP_TAKER
# Breakeven LOCK floor: where profit-watch / SL-raise parks the stop once a
# position is "safe". Locking at bare fee nets ~0 gross → a SMALL LOSS after
# slippage. Default = round-trip fee + 0.2%.
BREAKEVEN_MIN_LOCK_PCT = float(
    os.getenv("BREAKEVEN_MIN_LOCK_PCT", str(FEE_ROUND_TRIP_TAKER + 0.002))
    or (FEE_ROUND_TRIP_TAKER + 0.002)
)
# Net PnL below this (USDT) counts as breakeven, not win (only when net >= 0).
MIN_NET_WIN_QUOTE = float(os.getenv("MIN_NET_WIN_QUOTE", "0.03") or 0.03)

# H17 (22 Sep 2026): penjaga tesis untuk BE_STOP
# Kalau PQS >= threshold DAN hold >= minimum, jangan exit di BE — biarkan jalan.
H17_BE_PQS_MIN = float(os.getenv("H17_BE_PQS_MIN", "0.45") or 0.45)
H17_BE_MIN_HOLD_MINUTES = float(os.getenv("H17_BE_MIN_HOLD_MINUTES", "5.0") or 5.0)
# Strategy effectiveness dashboard — audit every N closed live trades.
TRADE_AUDIT_CYCLE_SIZE = int(os.getenv("TRADE_AUDIT_CYCLE_SIZE", "200") or 200)

# Trailing activation buffers above taker breakeven (fraction of entry, not % points)
# 2026-06-18: Lowered TRENDING buffer so trail arms ~1.0% (before profit-watch at 1.0%).
TRAIL_ACTIVATION_BUFFER_SIDEWAYS = float(
    os.getenv("TRAIL_ACTIVATION_BUFFER_SIDEWAYS", "0.008") or 0.008
)
TRAIL_ACTIVATION_BUFFER_TRENDING = float(
    os.getenv("TRAIL_ACTIVATION_BUFFER_TRENDING", "0.002") or 0.002
)
TRAIL_ACTIVATION_BUFFER_TRENDING_VOLATILE = float(
    os.getenv("TRAIL_ACTIVATION_BUFFER_TRENDING_VOLATILE", "0.003") or 0.003
)
TRAIL_ACTIVATION_BUFFER_DEFAULT = float(
    os.getenv("TRAIL_ACTIVATION_BUFFER_DEFAULT", "0.003") or 0.003
)

# ══════════════════════════════════════════════════════
# PAIRS  (CCXT unified format: "BASE/QUOTE")
# ══════════════════════════════════════════════════════
TRADE_PAIRS = ["BTC/USDT", "ETH/USDT", "SOL/USDT"]
BTC_PAIR    = "BTC/USDT"
QUOTE_ASSET = "USDT"
# ══════════════════════════════════════════════════════
# OHLCV SOURCE
# ══════════════════════════════════════════════════════
OHLCV_SOURCE = os.getenv("OHLCV_SOURCE", EXCHANGE).strip().lower()
# When OHLCV_SOURCE != EXCHANGE (e.g. screen Binance, execute Bybit), only trade intersection.
TRADABLE_UNIVERSE_INTERSECTION = os.getenv("TRADABLE_UNIVERSE_INTERSECTION", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
_HYBRID_OHLCV = str(OHLCV_SOURCE or EXCHANGE).strip().lower() != str(EXCHANGE or "").strip().lower()
# Hybrid: Binance screen + Bybit execute — split budgets & entry gates
HYBRID_SPLIT_API_BUDGET = os.getenv("HYBRID_SPLIT_API_BUDGET", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
HYBRID_ENTRY_GATE_ENABLED = os.getenv("HYBRID_ENTRY_GATE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
HYBRID_MAX_SIGNAL_VS_EXEC_PRICE_PCT = float(
    os.getenv("HYBRID_MAX_SIGNAL_VS_EXEC_PRICE_PCT", "0.40") or 0.40
)
HYBRID_MAX_EXEC_SPREAD_PCT = float(os.getenv("HYBRID_MAX_EXEC_SPREAD_PCT", "0.25") or 0.25)
_API_EXEC_DEFAULT = "800" if _EXCHANGE_MODE == "bybit" else "2200"
API_BUDGET_EXECUTION_PER_MINUTE = int(
    os.getenv("API_BUDGET_EXECUTION_PER_MINUTE", _API_EXEC_DEFAULT) or _API_EXEC_DEFAULT
)
OHLCV_FETCH_RETRIES = int(os.getenv("OHLCV_FETCH_RETRIES", "2") or 2)
SCANNER_PAIRS_COOLDOWN_SEC = int(os.getenv("SCANNER_PAIRS_COOLDOWN_SEC", "45") or 45)

# ── API Budget — exchange-aware ──────────────────────────────────────────
# Indodax: ~180 req/min (small exchange, strict limits)
# Bybit public REST: burst ~7,200/min; sustained ~3,000/min is typical on testnet/mainnet.
# Binance spot: 6000 *weight*/min — orderbook+ticker per pair is heavy; stay ~25% of ceiling.
# Default 3000 matches user-verified ceiling for Bybit; Binance uses a lower internal budget.
# Pause thresholds: 0 = auto-scale from ratio × limit (see core/data/api_budget.py).
API_BUDGET_LOW_PAUSE_RATIO = float(os.getenv("API_BUDGET_LOW_PAUSE_RATIO", "0.10") or 0.10)
API_BUDGET_MED_PAUSE_RATIO = float(os.getenv("API_BUDGET_MED_PAUSE_RATIO", "0.02") or 0.02)
API_BUDGET_DEGRADED_RATIO = float(os.getenv("API_BUDGET_DEGRADED_RATIO", "0.92") or 0.92)
_API_BUDGET_DEFAULT = "2200" if _EXCHANGE_MODE == "binance" else "3000"
API_BUDGET_PER_MINUTE = int(os.getenv("API_BUDGET_PER_MINUTE", _API_BUDGET_DEFAULT) or _API_BUDGET_DEFAULT)
API_BUDGET_LOW_PAUSE_REMAINING = int(os.getenv("API_BUDGET_LOW_PAUSE_REMAINING",   "0") or 0)
API_BUDGET_MED_PAUSE_REMAINING = int(os.getenv("API_BUDGET_MED_PAUSE_REMAINING",   "0") or 0)
# ── Market data TTL cache — exchange-aware ───────────────────────────────
# Bybit: data lebih cepat dan sering update → TTL lebih pendek
# Indodax: lebih lambat → TTL lebih panjang
CACHE_TTL_TICKER_SEC    = float(os.getenv("CACHE_TTL_TICKER_SEC",    "4") or 4)    # fresher (was 8)
CACHE_TTL_ORDERBOOK_SEC = float(
    os.getenv(
        "CACHE_TTL_ORDERBOOK_SEC",
        "30" if _EXCHANGE_MODE == "binance" else "6",
    )
    or ("30" if _EXCHANGE_MODE == "binance" else "6")
)    # Binance: 30s reduces REST churn; Bybit: 6s fresher
CACHE_TTL_OHLCV_SEC     = float(os.getenv("CACHE_TTL_OHLCV_SEC",    "30") or 30)   # WS kline patch (was 60)
# ── Rate-aware scanner — exchange-aware ──────────────────────────────────
# Bybit: lebih banyak pairs, lebih dalam analisis, refresh lebih cepat
SCANNER_BATCH_SIZE    = int(os.getenv("SCANNER_BATCH_SIZE",    "200") or 200)  # (was 150)
SCANNER_STAGE1_TOP_N  = int(os.getenv("SCANNER_STAGE1_TOP_N",  "80")  or 80)   # (was 60)
SCANNER_STAGE2_MAX_DEEP = int(
    os.getenv(
        "SCANNER_STAGE2_MAX_DEEP",
        "20" if _LIVE_PRIORITY_SHADOW else "30",
    ) or (20 if _LIVE_PRIORITY_SHADOW else 30)
)
MAX_SCAN_PAIRS        = int(os.getenv("MAX_SCAN_PAIRS",        "200") or 200)  # (was 150)
PAIR_STAGE_PROFILE_ENABLED = os.getenv("PAIR_STAGE_PROFILE_ENABLED", "0").strip().lower() in ("1","true","yes","on")
SCANNER_USE_BULK_TICKER = os.getenv("SCANNER_USE_BULK_TICKER", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
API_FETCH_MAX_RETRIES = int(os.getenv("API_FETCH_MAX_RETRIES", "3") or 3)
API_RATE_LIMIT_LOG_COOLDOWN_SEC = float(
    os.getenv("API_RATE_LIMIT_LOG_COOLDOWN_SEC", "60") or 60
)

# Scanner hard/soft liquidity thresholds
# Bybit: spread jauh lebih ketat karena market maker profesional (0.014% actual BNB)
# Indodax: spread lebih lebar karena likuiditas tipis
SCANNER_HARD_SPREAD_PCT = float(os.getenv("SCANNER_HARD_SPREAD_PCT", "0.005") or 0.005)  # 0.5%
SCANNER_SOFT_SPREAD_PCT = float(os.getenv("SCANNER_SOFT_SPREAD_PCT", "0.002") or 0.002)  # 0.2%
# Volume dalam USDT (bukan IDR) — 1 USDT ≈ 16.300 IDR
# Dead: < 3.000 USDT/hari = pair tidak liquid
# Soft: < 500.000 USDT/hari = kena soft penalty
# Hard filter: < 50.000 USDT/hari
SCANNER_DEAD_VOLUME_QUOTE = _env_float("SCANNER_DEAD_VOLUME_QUOTE", "SCANNER_DEAD_VOLUME_IDR", "3000")      # USDT
# SCANNER_SOFT_VOLUME_QUOTE — exchange-aware
# Bybit: 500k USDT/hari = soft penalty threshold
# Indodax: 1.2B IDR/hari
SCANNER_SOFT_VOLUME_QUOTE = _env_float("SCANNER_SOFT_VOLUME_QUOTE", "SCANNER_SOFT_VOLUME_IDR", "500000")   # USDT
def ohlcv_proxy(pair: str) -> str:
    """Deprecated alias — returns native Indodax pair symbol."""
    return normalize_pair(pair)

# ══════════════════════════════════════════════════════
# CANONICAL SYMBOL NORMALIZATION
# ══════════════════════════════════════════════════════
CANONICAL_ASSETS: dict[str, str] = {
    "MATIC": "POL",
    "POL":   "POL",
    "XBT":   "BTC",
    "BTC":   "BTC",
}


def canon_asset(asset: str) -> str:
    return CANONICAL_ASSETS.get(asset.upper(), asset.upper())


def canon_pair(pair: str) -> str:
    if "/" not in pair:
        return pair
    base, quote = pair.split("/", 1)
    return f"{canon_asset(base)}/{quote}"


def normalize_pair(raw: str) -> str:
    if not raw:
        return raw
    s = str(raw).strip().upper()
    if "/" in s:
        return canon_pair(s)
    for sep in ("_", "-", "."):
        s = s.replace(sep, "")
    for quote in ("IDR", "USDT", "BTC", "ETH"):
        if s.endswith(quote) and len(s) > len(quote):
            base = s[: -len(quote)]
            constructed = f"{base}/{quote}"
            return canon_pair(constructed)
    return s


# ══════════════════════════════════════════════════════
# LOG RATE LIMITER
# ══════════════════════════════════════════════════════
import time as _time

_warn_last_seen: dict[str, float] = {}
WARN_COOLDOWN_SECONDS = 900


def rate_limited_warning(logger, key: str, message: str,
                         cooldown: int = WARN_COOLDOWN_SECONDS) -> None:
    now  = _time.time()
    last = _warn_last_seen.get(key, 0.0)
    if now - last >= cooldown:
        _warn_last_seen[key] = now
        logger.warning(message)


# ══════════════════════════════════════════════════════
# CORRELATION GROUPS (quote-aware: */USDT or */IDR)
# ══════════════════════════════════════════════════════
def _corr_pair(base: str, quote: str) -> str:
    return f"{base}/{quote}".upper()


def build_correlation_groups(quote: str | None = None) -> tuple[set[str], set[str], set[str]]:
    q = (quote or QUOTE_ASSET or "USDT").strip().upper()
    high = {_corr_pair(b, q) for b in ("BTC", "ETH", "SOL", "BNB", "AVAX")}
    medium = {_corr_pair(b, q) for b in ("DOGE", "POL", "XRP", "ADA")}
    alt = {_corr_pair(b, q) for b in ("SUI", "TRX", "LINK", "DOT", "LTC")}
    return high, medium, alt


CORR_GROUP_HIGH, CORR_GROUP_MEDIUM, CORR_GROUP_ALT = build_correlation_groups(QUOTE_ASSET)
MAX_HIGH_CORR_POSITIONS   = 4
MAX_MEDIUM_CORR_POSITIONS = 3

# ── Audit fix #1: BTC-beta exposure cap ───────────────────────────────────
# The legacy HIGH/MED caps only cover ~9 hardcoded symbols; every other alt is
# counted as uncorrelated and stacked freely. In a BTC-driven market the whole
# alt book is ~0.8 correlated, so a single BTC dip stops the basket out together
# (losing stop-outs tend to come in correlated clusters).
# This treats every non-stable pair as one BTC-beta bucket and
# caps how many can be open at once.
# DEFAULT OFF — flip CORRELATION_BUCKET_CAP_ENABLED=1 in .env after validating.
CORRELATION_BUCKET_CAP_ENABLED = os.getenv(
    "CORRELATION_BUCKET_CAP_ENABLED", "0"
).strip().lower() in ("1", "true", "yes", "on")
MAX_CORRELATED_LONGS = int(os.getenv("MAX_CORRELATED_LONGS", "4") or 4)
# Bases excluded from the bucket (true diversifiers / stablecoin pairs).
CORRELATION_BUCKET_EXCLUDE = {
    b.strip().upper()
    for b in (os.getenv("CORRELATION_BUCKET_EXCLUDE", "USDC,FDUSD,TUSD,DAI,USDP,EURI") or "").split(",")
    if b.strip()
}

# ══════════════════════════════════════════════════════
# TIMEFRAMES
# ══════════════════════════════════════════════════════
TIMEFRAME_PRIMARY   = os.getenv("TIMEFRAME_PRIMARY", "1h").strip() or "1h"
TIMEFRAME_SECONDARY = os.getenv("TIMEFRAME_SECONDARY", "15m").strip() or "15m"
TIMEFRAME_TREND     = os.getenv("TIMEFRAME_TREND", "4h").strip() or "4h"
TIMEFRAME_DAILY     = os.getenv("TIMEFRAME_DAILY", "1d").strip() or "1d"
CANDLES_LIMIT       = 250
DAILY_CANDLES_LIMIT = int(os.getenv("DAILY_CANDLES_LIMIT", "250") or 250)

# Daily macro trend filter (close vs EMA200 on 1d — TrendRider-style)
DAILY_TREND_FILTER_ENABLED = os.getenv("DAILY_TREND_FILTER_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
DAILY_EMA_PERIOD = int(os.getenv("DAILY_EMA_PERIOD", "200") or 200)
# Default soft-only (score adj) — hard block opt-in so 1d filter does not choke pass rate.
DAILY_MACRO_HARD_BLOCK = os.getenv("DAILY_MACRO_HARD_BLOCK", "0").strip().lower() in (
    "1", "true", "yes", "on",
)
DAILY_MACRO_HARD_BLOCK_MIN_GAP_PCT = float(
    os.getenv("DAILY_MACRO_HARD_BLOCK_MIN_GAP_PCT", "-2.0") or -2.0
)
DAILY_MACRO_SCORE_PENALTY = float(os.getenv("DAILY_MACRO_SCORE_PENALTY", "-0.02") or -0.02)
DAILY_MACRO_SCORE_BONUS = float(os.getenv("DAILY_MACRO_SCORE_BONUS", "0.02") or 0.02)
DAILY_MIN_BARS = int(os.getenv("DAILY_MIN_BARS", "60") or 60)

# Walk-forward re-optimization (scheduled param refresh — shadow-safe by default)
WALK_FORWARD_REOPT_ENABLED = os.getenv("WALK_FORWARD_REOPT_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
WALK_FORWARD_REOPT_INTERVAL_DAYS = int(os.getenv("WALK_FORWARD_REOPT_INTERVAL_DAYS", "90") or 90)
WALK_FORWARD_REOPT_TRIALS = int(os.getenv("WALK_FORWARD_REOPT_TRIALS", "40") or 40)
WALK_FORWARD_REOPT_TRAIN_PCT = float(os.getenv("WALK_FORWARD_REOPT_TRAIN_PCT", "0.70") or 0.70)
WALK_FORWARD_REOPT_MIN_OOS_TRADES = int(os.getenv("WALK_FORWARD_REOPT_MIN_OOS_TRADES", "5") or 5)
WALK_FORWARD_REOPT_SEED = int(os.getenv("WALK_FORWARD_REOPT_SEED", "42") or 42)
WALK_FORWARD_AUTO_APPLY = os.getenv("WALK_FORWARD_AUTO_APPLY", "0").strip().lower() in (
    "1", "true", "yes", "on",
)

# ══════════════════════════════════════════════════════
# REGIME DETECTION
# ══════════════════════════════════════════════════════
REGIME_MIN_BARS       = 100
REGIME_BLOCK_SIDEWAYS = os.getenv(
    "REGIME_BLOCK_SIDEWAYS", "1").strip().lower() in ("1", "true", "yes", "on")

REGIME_ADX_TRENDING   = 18.0
REGIME_ATR_HIGH_PCT   = 0.025
REGIME_ATR_LOW_PCT    = 0.0018
REGIME_EMA_SEP_MIN    = 0.003
REGIME_ADX_LOW_PART   = 15.0
REGIME_VOL_LOW_PART   = 0.40

# ══════════════════════════════════════════════════════
# INDICATORS
# ══════════════════════════════════════════════════════
EMA_FAST   = 20
EMA_SLOW   = 50
EMA_MED    = 50    # indicators.py 3-tier stack (20/50/200)
EMA_LONG   = 200
ATR_PERIOD = 14
RSI_PERIOD = int(os.getenv("RSI_PERIOD", "14") or 14)

# ── Technical filters (core/analysis/technical_filters.py) ─────────────────
TECHNICAL_FILTERS_ENABLED = os.getenv("TECHNICAL_FILTERS_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
TECH_ATR_FILTER_ENABLED = os.getenv("TECH_ATR_FILTER_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
TECH_EMA_HIERARCHY_ENABLED = os.getenv("TECH_EMA_HIERARCHY_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
TECH_VOLUME_EXPANSION_ENABLED = os.getenv("TECH_VOLUME_EXPANSION_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
TECH_MACD_ENABLED = os.getenv("TECH_MACD_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
TECH_FIB_TP_ENABLED = os.getenv("TECH_FIB_TP_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
TECH_RSI_FILTER_ENABLED = os.getenv("TECH_RSI_FILTER_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
TECH_CHART_PATTERN_ENABLED = os.getenv("TECH_CHART_PATTERN_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
TECH_FILTER_HARD_GATE = os.getenv("TECH_FILTER_HARD_GATE", "0").strip().lower() in (
    "1", "true", "yes", "on",
)
TECH_FILTER_MIN_COMPOSITE = float(os.getenv("TECH_FILTER_MIN_COMPOSITE", "0.42") or 0.42)
TECH_FILTER_SCORE_MULT = float(os.getenv("TECH_FILTER_SCORE_MULT", "0.16") or 0.16)
TECH_EMA_MIN_SCORE = float(os.getenv("TECH_EMA_MIN_SCORE", "0.45") or 0.45)
TECH_PATTERN_MIN_SCORE = float(os.getenv("TECH_PATTERN_MIN_SCORE", "0.20") or 0.20)
TECH_FILTER_HARD_BLOCKS = tuple(
    x.strip()
    for x in os.getenv("TECH_FILTER_HARD_BLOCKS", "atr_volatility,rsi_out_of_zone").split(",")
    if x.strip()
)
RSI_LONG_MIN = float(os.getenv("RSI_LONG_MIN", "32") or 32)
RSI_LONG_MAX = float(os.getenv("RSI_LONG_MAX", "78") or 78)
MACD_FAST = int(os.getenv("MACD_FAST", "12") or 12)
MACD_SLOW = int(os.getenv("MACD_SLOW", "26") or 26)
MACD_SIGNAL = int(os.getenv("MACD_SIGNAL", "9") or 9)
VOLUME_EXPANSION_MULT = float(os.getenv("VOLUME_EXPANSION_MULT", "1.5") or 1.5)
FIB_LOOKBACK = int(os.getenv("FIB_LOOKBACK", "50") or 50)
FIB_MIN_SWING_PCT = float(os.getenv("FIB_MIN_SWING_PCT", "0.008") or 0.008)
FIB_TP_DEFAULT = float(os.getenv("FIB_TP_DEFAULT", "0.618") or 0.618)
FIB_TP_MAX_EXTENSION_MULT = float(os.getenv("FIB_TP_MAX_EXTENSION_MULT", "1.35") or 1.35)
_fib_levels = os.getenv("FIB_TP_LEVELS", "0.618,1.0,1.618").strip()
FIB_TP_LEVELS = tuple(float(x.strip()) for x in _fib_levels.split(",") if x.strip())
MIN_ATR_VS_COST_MULT = float(os.getenv("MIN_ATR_VS_COST_MULT", "1.1") or 1.1)
ROUND_TRIP_FEE_PCT = float(
    os.getenv("ROUND_TRIP_FEE_PCT", str(FEE_ROUND_TRIP_TAKER)) or FEE_ROUND_TRIP_TAKER
)

# ══════════════════════════════════════════════════════
# LIQUIDITY FILTERS — exchange-aware
# ══════════════════════════════════════════════════════
# Volume dalam USDT — Bybit jauh lebih liquid
# Min 50.000 USDT/hari = pair yang bisa ditrading dengan aman
MIN_VOLUME_QUOTE     = 2_000_000      # USDT (nama tetap IDR untuk backward compat)
MAX_SPREAD_PCT     = 0.003       # 0.3% — Bybit sangat ketat
DYNAMIC_MIN_VOLUME_QUOTE = 2_000_000  # USDT soft floor
DYNAMIC_MAX_SPREAD_PCT = 0.005
FALLBACK_PAIRS = [
    "BTC/USDT", "ETH/USDT", "SOL/USDT",
    "BNB/USDT", "XRP/USDT", "ADA/USDT",
    "DOGE/USDT",
    "SUI/USDT", "HBAR/USDT",
]
MIN_CANDLE_BARS = 60
# PAIR_REFRESH_CYCLES — exchange-aware
# Bybit: refresh lebih sering karena API lebih murah (30 cycle × 5s = 2.5 menit)
# Indodax: 60 cycle × 5s = 5 menit (hemat API)
PAIR_REFRESH_CYCLES = int(
    os.getenv("PAIR_REFRESH_CYCLES", "30" if _LIVE_PRIORITY_SHADOW else "25") or 30
)

# ══════════════════════════════════════════════════════
# MARKET SCANNER (dynamic watchlist)
# ══════════════════════════════════════════════════════
# Scanner is a deterministic rule-based stage that runs BEFORE execution.
# It produces:
#   - ranked candidates (with market_score components)
#   - rejected opportunities (reason codes)
#   - adaptive watchlist size under loss streak/drawdown compression
MAX_SCANNER_OHLCV_PAIRS      = int(os.getenv("MAX_SCANNER_OHLCV_PAIRS",      "80") or 80)   # (was 60)
MAX_SCANNER_PREDICTIVE_PAIRS = int(os.getenv("MAX_SCANNER_PREDICTIVE_PAIRS",  "35") or 35)   # (was 25)
SCANNER_WATCHLIST_MAX        = int(os.getenv("SCANNER_WATCHLIST_MAX",         "80") or 80)   # wide discovery
SCANNER_MAX_REJECTED_FOR_UI = int(
    os.getenv("SCANNER_MAX_REJECTED_FOR_UI", "40") or 40
)
SCANNER_TOP_GAINERS_N = int(os.getenv("SCANNER_TOP_GAINERS_N", "15") or 15)
# Bybit Opportunities-style top gainers (24h % from ticker API, not web scrape)
BYBIT_TOP_GAINERS_ATTENTION_ENABLED = os.getenv(
    "BYBIT_TOP_GAINERS_ATTENTION_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
SCANNER_TOP_GAINERS_MIN_PCT = float(
    os.getenv("SCANNER_TOP_GAINERS_MIN_PCT", "0.8") or 0.8
)
SCANNER_TOP_GAINERS_MIN_VOLUME_FRAC = float(
    os.getenv("SCANNER_TOP_GAINERS_MIN_VOLUME_FRAC", "0.015") or 0.015
)
SCANNER_TOP_GAINERS_DEEP_FORCE = int(
    os.getenv("SCANNER_TOP_GAINERS_DEEP_FORCE", "6") or 6
)
SCANNER_TOP_GAINERS_WATCHLIST_RESERVE = int(
    os.getenv("SCANNER_TOP_GAINERS_WATCHLIST_RESERVE", "5") or 5
)
SCANNER_TOP_GAINERS_SHADOW_FEED_N = int(
    os.getenv("SCANNER_TOP_GAINERS_SHADOW_FEED_N", "8") or 8
)
# Always-on Bybit-only winner screening (separate track from Binance bulk screener)
BYBIT_ONLY_WINNER_SCREEN_ENABLED = os.getenv(
    "BYBIT_ONLY_WINNER_SCREEN_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
BYBIT_ONLY_WINNER_PAIRS_RAW = os.getenv("BYBIT_ONLY_WINNER_PAIRS", "").strip()
BYBIT_ONLY_WINNER_PAIRS_JSON = os.getenv("BYBIT_ONLY_WINNER_PAIRS_JSON", "").strip()
# Always-on Bybit popular-coin radar — now sourced from curated Bybit-only winners
BYBIT_RADAR_ENABLED = os.getenv("BYBIT_RADAR_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
BYBIT_RADAR_PAIRS_RAW = os.getenv("BYBIT_RADAR_PAIRS", "").strip()
BYBIT_RADAR_LEGACY_LIST = os.getenv("BYBIT_RADAR_LEGACY_LIST", "0").strip().lower() in (
    "1", "true", "yes", "on",
)
# Lower required_edge for curated Bybit-only winners (MNT, HYPE, VVV, …).
BYBIT_WINNER_EDGE_RELAX = float(os.getenv("BYBIT_WINNER_EDGE_RELAX", "0.04") or 0.04)
TOP_GAINERS_LIVE_SCORE_BOOST = float(
    os.getenv("TOP_GAINERS_LIVE_SCORE_BOOST", "1.12") or 1.12
)
TOP_GAINERS_TRENDING_BASE_SCORE = float(
    os.getenv("TOP_GAINERS_TRENDING_BASE_SCORE", "0.78") or 0.78
)
# Momentum carveout: N slots in stage1 shortlist reserved for top % gainers
# regardless of volume — ensures high-momentum coins enter deep analysis
SCANNER_MOMENTUM_CARVEOUT_N = int(os.getenv("SCANNER_MOMENTUM_CARVEOUT_N", "15") or 15)
SCANNER_MIN_PREDICTIVE_CONF = float(
    os.getenv("SCANNER_MIN_PREDICTIVE_CONF", "0.38") or 0.38
)
SCANNER_MIN_VOLUME_SPIKE_RATIO = float(
    os.getenv("SCANNER_MIN_VOLUME_SPIKE_RATIO", "1.05") or 1.05
)
SCANNER_SOFT_MIN_VOLUME_SPIKE = float(
    os.getenv("SCANNER_SOFT_MIN_VOLUME_SPIKE", "0.95") or 0.95
)
# Volume spike detection for has_volume_spike()
VOLUME_SPIKE_MULTIPLIER = float(os.getenv("VOLUME_SPIKE_MULTIPLIER", "2.5") or 2.5)  # candle vol 2.5x avg = spike
VOLUME_LOOKBACK_BARS    = int(os.getenv("VOLUME_LOOKBACK_BARS", "20") or 20)          # 20 candles lookback window

# Early momentum signal (volume-first, before RSI/EMA confirmation)
EARLY_MOMENTUM_MIN_STRENGTH  = float(os.getenv("EARLY_MOMENTUM_MIN_STRENGTH", "0.55") or 0.55)
EARLY_MOMENTUM_VOL_MULT      = float(os.getenv("EARLY_MOMENTUM_VOL_MULT", "2.5") or 2.5)
EARLY_MOMENTUM_RSI_MAX       = float(os.getenv("EARLY_MOMENTUM_RSI_MAX", "83.0") or 83.0)
# SL/TP caps — TP must fit MIN_RISK_REWARD × max_sl within max_tp (see early_momentum_sltp.py).
EARLY_MOMENTUM_MAX_SL_PCT = float(os.getenv("EARLY_MOMENTUM_MAX_SL_PCT", "0.025") or 0.025)
EARLY_MOMENTUM_MAX_TP_PCT = float(os.getenv("EARLY_MOMENTUM_MAX_TP_PCT", "0.12") or 0.12)
# Forensic audit (Jun 2026): EARLY_MOMENTUM shadow-only for live by default.
EARLY_MOMENTUM_LIVE_ENABLED = os.getenv("EARLY_MOMENTUM_LIVE_ENABLED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
EARLY_MOMENTUM_LIVE_BLOCKED_REGIMES = os.getenv(
    "EARLY_MOMENTUM_LIVE_BLOCKED_REGIMES", "TRENDING"
).strip()
# MEAN_REV / BREAKOUT — paper-only by default; set =1 to allow live via affinity routing.
MEAN_REV_LIVE_ENABLED = os.getenv("MEAN_REV_LIVE_ENABLED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
BREAKOUT_LIVE_ENABLED = os.getenv("BREAKOUT_LIVE_ENABLED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
EDGE_REQUIRED_SPIKE_OVERRIDE = float(os.getenv("EDGE_REQUIRED_SPIKE_OVERRIDE", "0.28") or 0.28)
PQS_EXIT_THRESHOLD           = float(os.getenv("PQS_EXIT_THRESHOLD", "0.10") or 0.10)
# ── Thesis re-validation exit (config-gated) ──────────────────────────────
# Re-analyse a FLOATING-LOSS position with the same multi-factor quality engine
# used for entry (PQS: pnl, RS-vs-BTC, momentum, regime, volume, volatility, …).
# If quality has collapsed below CUT_PQS, the setup is "no hope" → cut early
# instead of waiting for the hard SL. If PQS is still healthy, HOLD for rebound.
# The legacy PQS_EXIT_THRESHOLD (0.10) stays as the deep backstop.
THESIS_REVAL_EXIT_ENABLED = os.getenv("THESIS_REVAL_EXIT_ENABLED", "0").strip().lower() in (
    "1", "true", "yes", "on",
)
# Only re-validate once the position is at least this far in floating loss.
THESIS_REVAL_MIN_LOSS_PCT = float(os.getenv("THESIS_REVAL_MIN_LOSS_PCT", "0.01") or 0.01)
# Cut when re-evaluated PQS <= this (0.20=LOW_QUALITY, 0.36=WEAKENING). 0.25 = "no hope".
THESIS_REVAL_CUT_PQS = float(os.getenv("THESIS_REVAL_CUT_PQS", "0.25") or 0.25)
# Dynamic trade quality floor adjustments
TRADE_QUALITY_FLOOR_TREND_DELTA = float(
    os.getenv("TRADE_QUALITY_FLOOR_TREND_DELTA", "-0.03") or -0.03
)
TRADE_QUALITY_FLOOR_VOLATILE_DELTA = float(
    os.getenv("TRADE_QUALITY_FLOOR_VOLATILE_DELTA", "0.04") or 0.04
)
TRADE_QUALITY_FLOOR_STREAK_DELTA = float(
    os.getenv("TRADE_QUALITY_FLOOR_STREAK_DELTA", "0.03") or 0.03
)
TRADE_QUALITY_FLOOR_BEARISH_DELTA = float(
    os.getenv("TRADE_QUALITY_FLOOR_BEARISH_DELTA", "0.05") or 0.05
)
TRADE_QUALITY_FLOOR_HIGH_CONF_DELTA = float(
    os.getenv("TRADE_QUALITY_FLOOR_HIGH_CONF_DELTA", "-0.04") or -0.04
)
TRADE_QUALITY_HIGH_CONF_THRESHOLD = float(
    os.getenv("TRADE_QUALITY_HIGH_CONF_THRESHOLD", "0.65") or 0.65
)
TRADE_QUALITY_FLOOR_MIN = float(os.getenv("TRADE_QUALITY_FLOOR_MIN", "0.68") or 0.68)
TRADE_QUALITY_FLOOR_MAX = float(os.getenv("TRADE_QUALITY_FLOOR_MAX", "0.88") or 0.88)
SCANNER_VWAP_EXTENDED_BLOCK_PCT = float(
    os.getenv("SCANNER_VWAP_EXTENDED_BLOCK_PCT", "2.0") or 2.0
)

# ══════════════════════════════════════════════════════
# RISK MANAGEMENT
# ══════════════════════════════════════════════════════
MAX_RISK_PER_TRADE     = 0.02
MAX_RISK_PER_TRADE_PCT = 0.015
MIN_RISK_REWARD        = 2.0
# Position-count ceiling. Set high so the 80% equity cap (MAX_PORTFOLIO_USAGE_PCT,
# enforced via sizing in risk.py) is the real limiter, not a fixed slot count.
# Now env-tunable (was hardcoded 12).
MAX_OPEN_POSITIONS     = int(os.getenv("MAX_OPEN_POSITIONS", "12") or 12)
# Adaptive exposure (replaces "MAX is the only ceiling" model). Legacy: TARGET defaults to MAX_OPEN_POSITIONS.
TARGET_OPEN_POSITIONS = int(os.getenv("TARGET_OPEN_POSITIONS", str(MAX_OPEN_POSITIONS)) or 12)
# Hybrid comfort book — Binance screen + Bybit execute (sizing divisor + monitoring target).
HYBRID_COMFORT_TARGET_SLOTS = int(os.getenv("HYBRID_COMFORT_TARGET_SLOTS", "12") or 12)
HYBRID_COMFORT_SOFT_SLOTS = int(os.getenv("HYBRID_COMFORT_SOFT_SLOTS", "15") or 15)
HYBRID_COMFORT_HARD_SLOTS = int(
    os.getenv("HYBRID_COMFORT_HARD_SLOTS", str(max(HYBRID_COMFORT_SOFT_SLOTS, MAX_OPEN_POSITIONS))) or 18
)
# Cap portfolio sizing denominator (never use scanner-unbounded slot counts).
PORTFOLIO_SIZING_MAX_SLOTS = int(
    os.getenv("PORTFOLIO_SIZING_MAX_SLOTS", str(HYBRID_COMFORT_HARD_SLOTS)) or HYBRID_COMFORT_HARD_SLOTS
)
PORTFOLIO_SIZING_MIN_SLOTS = int(os.getenv("PORTFOLIO_SIZING_MIN_SLOTS", str(HYBRID_COMFORT_TARGET_SLOTS)) or 0)
SOFT_LIMIT_OPEN_POSITIONS = int(
    os.getenv("SOFT_LIMIT_OPEN_POSITIONS", str(max(TARGET_OPEN_POSITIONS + 2, 10))) or 10
)
HARD_SAFETY_LIMIT_OPEN_POSITIONS = int(
    os.getenv(
        "HARD_SAFETY_LIMIT_OPEN_POSITIONS",
        str(max(SOFT_LIMIT_OPEN_POSITIONS + 4, 14)),
    )
    or 14
)
# Enforce ordering: target ≤ soft ≤ hard
if SOFT_LIMIT_OPEN_POSITIONS < TARGET_OPEN_POSITIONS:
    SOFT_LIMIT_OPEN_POSITIONS = TARGET_OPEN_POSITIONS
if HARD_SAFETY_LIMIT_OPEN_POSITIONS < SOFT_LIMIT_OPEN_POSITIONS:
    HARD_SAFETY_LIMIT_OPEN_POSITIONS = SOFT_LIMIT_OPEN_POSITIONS
# Standard-entry score floors when book is congested (not applied to wallet/orphan recovery).
EXPOSURE_TARGET_OVER_MIN_FINAL_SCORE = float(
    os.getenv("EXPOSURE_TARGET_OVER_MIN_FINAL_SCORE", "0.52") or 0.52
)
EXPOSURE_SOFT_ZONE_MIN_FINAL_SCORE = float(
    os.getenv("EXPOSURE_SOFT_ZONE_MIN_FINAL_SCORE", "0.62") or 0.62
)
EXPOSURE_SIZING_MULT_TARGET_TO_SOFT = float(
    os.getenv("EXPOSURE_SIZING_MULT_TARGET_TO_SOFT", "0.88") or 0.88
)
EXPOSURE_SIZING_MULT_SOFT_TO_HARD = float(
    os.getenv("EXPOSURE_SIZING_MULT_SOFT_TO_HARD", "0.72") or 0.72
)
EXPOSURE_SIZING_MULT_ABOVE_HARD = float(
    os.getenv("EXPOSURE_SIZING_MULT_ABOVE_HARD", "0.55") or 0.55
)
# Bullish-flip reserve slots — extra CONSENSUS entries when book is full but BTC turns bullish.
BULLISH_RESERVE_SLOTS_ENABLED = os.getenv("BULLISH_RESERVE_SLOTS_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
BULLISH_RESERVE_SLOTS = int(os.getenv("BULLISH_RESERVE_SLOTS", "4") or 4)
BULLISH_RESERVE_MIN_CONSENSUS_SCORE = float(
    os.getenv("BULLISH_RESERVE_MIN_CONSENSUS_SCORE", "58.0") or 58.0
)
BULLISH_RESERVE_SIZE_MULT = float(os.getenv("BULLISH_RESERVE_SIZE_MULT", "0.85") or 0.85)
BULLISH_RESERVE_ONLY_WHEN_FULL = os.getenv("BULLISH_RESERVE_ONLY_WHEN_FULL", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
MAX_DAILY_DRAWDOWN_PCT = float(os.getenv("MAX_DAILY_DRAWDOWN_PCT", "0.08") or 0.08)
# MTM daily drawdown (vs day-start equity); 0 = disabled
MAX_FLOATING_DAILY_DRAWDOWN_PCT = float(
    os.getenv("MAX_FLOATING_DAILY_DRAWDOWN_PCT", "0.10") or 0.10
)
# Peak-to-trough from high-water equity; 0 = disabled
MAX_PEAK_DRAWDOWN_PCT = float(os.getenv("MAX_PEAK_DRAWDOWN_PCT", "0") or 0)

# ── Black-swan guard: fast crash protection (config-gated) ────────────────
# Detects a sudden crash from BTC velocity (real-time WS ticks) and/or a
# breadth collapse. When active: HALTS all new entries and the breakeven-ratchet
# locks any green immediately. Never auto-sells (no force-flatten). Latches for
# COOLDOWN_S after the last trigger so it doesn't flap during a recovery.
BLACK_SWAN_GUARD_ENABLED = os.getenv("BLACK_SWAN_GUARD_ENABLED", "0").strip().lower() in (
    "1", "true", "yes", "on",
)
# Trip if BTC falls >= this fraction from its rolling-window peak.
BLACK_SWAN_BTC_DROP_PCT = float(os.getenv("BLACK_SWAN_BTC_DROP_PCT", "0.05") or 0.05)
# Rolling window (seconds) for the BTC drop measurement.
BLACK_SWAN_BTC_WINDOW_S = float(os.getenv("BLACK_SWAN_BTC_WINDOW_S", "300") or 300)
# Optional breadth-collapse trip (0 = off; crypto breadth is often low normally).
BLACK_SWAN_BREADTH_FLOOR = float(os.getenv("BLACK_SWAN_BREADTH_FLOOR", "0") or 0)
# Stay active this long after the last trigger (anti-flap).
BLACK_SWAN_COOLDOWN_S = float(os.getenv("BLACK_SWAN_COOLDOWN_S", "900") or 900)

# ── Breadth/regime entry gate (config-gated) ──────────────────────────────
# Halt new long entries when market breadth (fraction of pairs rising) is below
# the floor — a long-only trend bot bleeds in a dead/bearish tape (200-trade
# audit: losses accelerated as breadth collapsed). Existing positions unaffected.
BREADTH_ENTRY_GATE_ENABLED = os.getenv("BREADTH_ENTRY_GATE_ENABLED", "0").strip().lower() in (
    "1", "true", "yes", "on",
)
# Adaptive sizing by tape strength (not a hard binary cliff):
#   breadth < BREADTH_ENTRY_MIN          -> block (tape effectively dead)
#   BREADTH_ENTRY_MIN .. BREADTH_SIZE_FULL -> size scales BREADTH_SIZE_MIN_MULT..1.0
#   breadth >= BREADTH_SIZE_FULL          -> full size
BREADTH_ENTRY_MIN = float(os.getenv("BREADTH_ENTRY_MIN", "0.08") or 0.08)
BREADTH_SIZE_FULL = float(os.getenv("BREADTH_SIZE_FULL", "0.25") or 0.25)
BREADTH_SIZE_MIN_MULT = float(os.getenv("BREADTH_SIZE_MIN_MULT", "0.35") or 0.35)
MAX_POSITION_PCT       = float(os.getenv("MAX_POSITION_PCT", "0.02") or 0.02)
MAX_PORTFOLIO_USAGE_PCT = float(os.getenv("MAX_PORTFOLIO_USAGE_PCT", "0.80") or 0.80)
# portfolio_normalized = equity-based slots + per-position cap (recommended).
# legacy = free-balance sequential divisor (deprecated — first entry can dominate).
POSITION_SIZING_MODE = str(os.getenv("POSITION_SIZING_MODE", "portfolio_normalized") or "portfolio_normalized").strip().lower()
# Optional fixed slot override (0 = dynamic from scanner + target).
TARGET_POSITION_COUNT = int(os.getenv("TARGET_POSITION_COUNT", "0") or 0)
# When off, new entries are gated only by equity/cash caps (MAX_PORTFOLIO_USAGE_PCT, treasury).
POSITION_COUNT_LIMIT_ENABLED = os.getenv("POSITION_COUNT_LIMIT_ENABLED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Block new live entry when wallet already holds material untracked base balance (buy-storm guard).
WALLET_ENTRY_BLOCK_ENABLED = os.getenv("WALLET_ENTRY_BLOCK_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
WALLET_ENTRY_BLOCK_MIN_NOTIONAL_QUOTE = float(
    os.getenv(
        "WALLET_ENTRY_BLOCK_MIN_NOTIONAL_QUOTE",
        os.getenv("MIN_ORPHAN_NOTIONAL_QUOTE", "5"),
    )
    or 5
)
# Orphan prevention — bot must not open a second live book row or buy into wallet surplus.
WALLET_BLOCK_REENTRY_ON_OPEN_PAIR = os.getenv("WALLET_BLOCK_REENTRY_ON_OPEN_PAIR", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
WALLET_BLOCK_SURPLUS_ENABLED = os.getenv("WALLET_BLOCK_SURPLUS_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
WALLET_SURPLUS_BLOCK_MIN_NOTIONAL_QUOTE = float(
    os.getenv(
        "WALLET_SURPLUS_BLOCK_MIN_NOTIONAL_QUOTE",
        os.getenv("MIN_ORPHAN_NOTIONAL_QUOTE", "2"),
    )
    or 2
)
# Block ALL new entries while any material untracked wallet holding exists (zero-orphan policy).
WALLET_ZERO_ORPHAN_ENTRY_BLOCK = os.getenv("WALLET_ZERO_ORPHAN_ENTRY_BLOCK", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Per-pair cooldown after a live buy attempt (prevents poll-timeout retry storms).
LIVE_PAIR_ENTRY_INFLIGHT_TTL_S = float(os.getenv("LIVE_PAIR_ENTRY_INFLIGHT_TTL_S", "90") or 90)
# Unwind filled buys that fail post-fill validation (RR guard, save error, etc.).
LIVE_POST_FILL_ROLLBACK_ENABLED = os.getenv("LIVE_POST_FILL_ROLLBACK_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# On position exit, liquidate full wallet free balance when it exceeds tracked qty materially.
LIVE_EXIT_LIQUIDATE_WALLET_ON_CLOSE = os.getenv(
    "LIVE_EXIT_LIQUIDATE_WALLET_ON_CLOSE", "1"
).strip().lower() in ("1", "true", "yes", "on")
# Cancel exchange TP/SL locking ``used`` balance before aggressive bot exits (OPN/IO dust pattern).
LIVE_EXIT_UNLOCK_LOCKED_BALANCE = os.getenv("LIVE_EXIT_UNLOCK_LOCKED_BALANCE", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
LIVE_EXIT_UNLOCK_SETTLE_S = float(os.getenv("LIVE_EXIT_UNLOCK_SETTLE_S", "0.4") or 0.4)
LIVE_EXIT_WALLET_ORPHAN_REL_THRESHOLD = float(
    os.getenv("LIVE_EXIT_WALLET_ORPHAN_REL_THRESHOLD", "0.10") or 0.10
)

# ══════════════════════════════════════════════════════
# GRID TRADING
# ══════════════════════════════════════════════════════
GRID_ENABLED = os.getenv("GRID_ENABLED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
GRID_LEVELS             = 3
GRID_SPACING_ATR_MULT   = 0.6
GRID_TP_ATR_MULT        = 1.0
GRID_MAX_EXPOSURE_PCT   = 0.30
GRID_MIN_ATR_PCT        = 0.002


FIXED_SL_PCT = 0.015  # HANTU: nol rujukan di kode (periksa 19 Sep 2026)
FIXED_TP_PCT = 0.040  # HANTU: nol rujukan di kode (periksa 19 Sep 2026)
STOP_LOSS    = 0.015
TAKE_PROFIT  = 0.040

# Minimum TP must clear ~2× round-trip taker cost (meaningful net after fees)
MIN_TP_PCT = FEE_ROUND_TRIP_TAKER * 2.0
if FIXED_TP_PCT < MIN_TP_PCT:
    FIXED_TP_PCT = MIN_TP_PCT
if TAKE_PROFIT < MIN_TP_PCT:
    TAKE_PROFIT = MIN_TP_PCT

SL_HIGH_VOLATILITY = float(os.getenv("SL_HIGH_VOLATILITY", "0.028") or 0.028)

# PATCH 49B: baca ENV supaya .env bisa menaikkan batas hold.
# Pengukuran 23.200 titik: peluang +12% dalam 6 jam hanya 0,47%;
# dalam 72 jam 20,21%; dalam 168 jam 41,19%. Batas 6 jam membunuh TP 12%.
MAX_HOLD_MINUTES      = int(os.getenv("MAX_HOLD_MINUTES", "10080") or 10080)

# Loss-conditional max-hold: a position in FLOATING LOSS is force-exited after
# this many days (default 7). Winners are NOT time-cut — trailing / profit-watch
# manage them. Replaces the old blunt SWING_MAX_HOLD_HOURS fuse that cut winners
# too. Set 0 to disable the time-stop entirely.
LOSER_MAX_HOLD_DAYS = float(os.getenv("LOSER_MAX_HOLD_DAYS", "7") or 7)

# ── PATCH P1 (20 Sep 2026): TESIS SEBELUM HARGA ──────────────────────────
# Filosofi pemilik: "ketika harga turun tapi sentimen dan fundamental nya
# bagus saya masih tetap tahan. tapi misal tesisnya tiba tiba menjadi lemah,
# maka akan saya jual sebelum harga turun."
#
# Dasar: banyak posisi yang kena stop kembali ke harga masuk setelahnya.
#
# SEBELUM patch ini: THESIS_REVAL aktif tapi 0x menyala, karena HARD_STOP
# dicek lebih dulu dan menutup posisi sebelum tesis sempat dibaca.
P1_THESIS_BEFORE_PRICE_ENABLED = True

# PQS minimal supaya posisi boleh DITAHAN walau menyentuh hard stop.
# 0.53 = PQS_HEALTHY_LOW (batas bawah "HEALTHY_HOLD" di position_quality_score)
P1_THESIS_HOLD_PQS_MIN = 0.53

# Batas keras: rugi TIDAK BOLEH melewati sekian kali SL.
# Ini pengaman supaya "menahan" tidak berubah jadi "menahan kerugian tak terbatas".
P1_THESIS_HARD_FLOOR_SL_MULT = 2.0


MIN_HOLD_BEFORE_EXIT_S = float(os.getenv("MIN_HOLD_BEFORE_EXIT_S", "7200") or 7200)




MIN_NET_TP_PCT = max(MIN_TP_PCT, FEE_BREAKEVEN_TAKER)

# ══════════════════════════════════════════════════════
# COOLDOWN
# ══════════════════════════════════════════════════════
MAX_CONSECUTIVE_LOSSES = int(os.getenv("MAX_CONSECUTIVE_LOSSES", "4") or 4)
# Hard stop new entries after loss streak (in addition to score-gate regulator).
# LIVE_STREAK_HARD_STOP_AFTER=0 → MAX_CONSECUTIVE_LOSSES × 3 (default 12 when max_cl=4).
LIVE_STREAK_HARD_STOP_ENABLED = os.getenv("LIVE_STREAK_HARD_STOP_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
LIVE_STREAK_HARD_STOP_AFTER = int(os.getenv("LIVE_STREAK_HARD_STOP_AFTER", "0") or 0)
COOLDOWN_MINUTES       = 15
COOLDOWN_DURATION      = 15
PAIR_COOLDOWN_MINUTES = int(os.getenv("PAIR_COOLDOWN_MINUTES", "30") or 30)
PAIR_SESSION_LOCK_HOURS = float(os.getenv("PAIR_SESSION_LOCK_HOURS", "0") or 0)
# Hard-stop repeat offender gate (forensic audit Jun 2026).
HARD_STOP_PAIR_COOLDOWN_ENABLED = os.getenv("HARD_STOP_PAIR_COOLDOWN_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
HARD_STOP_PAIR_COOLDOWN_COUNT = int(os.getenv("HARD_STOP_PAIR_COOLDOWN_COUNT", "1") or 1)
HARD_STOP_PAIR_COOLDOWN_HOURS = float(os.getenv("HARD_STOP_PAIR_COOLDOWN_HOURS", "24") or 24)

GLOBAL_COOLDOWN_STREAK3_MIN = int(os.getenv("GLOBAL_COOLDOWN_STREAK3_MIN", "0") or 0)
GLOBAL_COOLDOWN_STREAK4_MIN = int(os.getenv("GLOBAL_COOLDOWN_STREAK4_MIN", "0") or 0)
GLOBAL_COOLDOWN_STREAK5_MIN = int(os.getenv("GLOBAL_COOLDOWN_STREAK5_MIN", "0") or 0)

# ── Entry volatility gate ──────────────────────────────────────────────
ENTRY_MIN_ATR_PCT = 0.0018         # 0.18% — lowered for swing mode
ENTRY_MAX_ATR_PCT = 0.060          # 6.0% — wider tolerance

# ── Disabled pairs ─────────────────────────────────────────────────────
# IDR stable legs + auto-generated */USDT|USDC stablecoin twins (see below).
_DISABLED_PAIRS_EXPLICIT: set[str] = {"CHZ/USDT"}

# ── Asset class routing (strategy / risk / TP caps) ────────────────────
_sc_stable = os.getenv(
    "STABLECOIN_FX_BASES",
    "USDT,USDC,USDE,USDR,FDUSD,DAI,BUSD,TUSD,USDP,USD1,RLUSD,PYUSD,USDD,FRAX,EURC",
).strip()
STABLECOIN_FX_BASES = tuple(x.strip().upper() for x in _sc_stable.split(",") if x.strip())
# Quote legs that make a stable base a non-tradable twin (e.g. USDE/USDT).
_sc_twin_quotes = os.getenv("STABLECOIN_TWIN_QUOTES", "USDT,USDC").strip()
STABLECOIN_TWIN_QUOTES = tuple(x.strip().upper() for x in _sc_twin_quotes.split(",") if x.strip())
BLOCK_STABLECOIN_TWIN_PAIRS = os.getenv("BLOCK_STABLECOIN_TWIN_PAIRS", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)


def _stablecoin_twin_disabled_pairs() -> set[str]:
    """USDE/USDT, USDC/USDT, etc. — pegged twins, no edge."""
    out: set[str] = set()
    for base in STABLECOIN_FX_BASES:
        for quote in STABLECOIN_TWIN_QUOTES:
            if base != quote:
                out.add(f"{base}/{quote}")
    return out


DISABLED_PAIRS: set[str] = _DISABLED_PAIRS_EXPLICIT | _stablecoin_twin_disabled_pairs()
_eq_bases = os.getenv(
    "TOKENIZED_EQUITY_BASES",
    # Binance bStock spot (suffix B) + legacy X-ticker names from other venues.
    "SPCXB,TSLAB,NVDAB,CRCLB,SNDKB,"
    "AAPL,AAPLX,TSLA,TSLAX,GOOGL,GOOGLX,META,METAX,AMZN,AMZNX,NVDA,NVDAX,MSFT,NFLX,AMD",
).strip()
TOKENIZED_EQUITY_BASES = tuple(x.strip().upper() for x in _eq_bases.split(",") if x.strip())
# Live spot entries on tokenized US equities (bStock). Shadow/paper unaffected.
TOKENIZED_EQUITY_LIVE_ENABLED = os.getenv(
    "TOKENIZED_EQUITY_LIVE_ENABLED", "0"
).strip().lower() in ("1", "true", "yes", "on")
TOKENIZED_EQUITY_MAX_OPEN = int(os.getenv("TOKENIZED_EQUITY_MAX_OPEN", "1") or 1)
TOKENIZED_EQUITY_MIN_VOLUME_QUOTE = float(
    os.getenv("TOKENIZED_EQUITY_MIN_VOLUME_QUOTE", "500000") or 500000
)
# US regular hours gate for live bStock entries (NYSE/Nasdaq ~09:30–16:00 ET).
TOKENIZED_EQUITY_US_HOURS_ENABLED = os.getenv(
    "TOKENIZED_EQUITY_US_HOURS_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
TOKENIZED_EQUITY_US_HOURS_SHADOW = os.getenv(
    "TOKENIZED_EQUITY_US_HOURS_SHADOW", "0"
).strip().lower() in ("1", "true", "yes", "on")
TOKENIZED_EQUITY_US_TIMEZONE = os.getenv(
    "TOKENIZED_EQUITY_US_TIMEZONE", "America/New_York"
).strip()
TOKENIZED_EQUITY_US_RTH_START = os.getenv("TOKENIZED_EQUITY_US_RTH_START", "09:30").strip()
TOKENIZED_EQUITY_US_RTH_END = os.getenv("TOKENIZED_EQUITY_US_RTH_END", "16:00").strip()
TOKENIZED_EQUITY_MAX_SPREAD_FRAC = float(
    os.getenv("TOKENIZED_EQUITY_MAX_SPREAD_FRAC", "0.0035") or 0.0035
)
_major_bases = os.getenv(
    "MAJOR_CRYPTO_BASES",
    "BTC,ETH,SOL,BNB,XRP,ADA,AVAX,LINK,DOT,LTC,TRX,ATOM,NEAR",
).strip()
MAJOR_CRYPTO_BASES = tuple(x.strip().upper() for x in _major_bases.split(",") if x.strip())

# ── Entry guards (2026-07-15, lihat core/execution/entry_guards.py) ──────────
# Slot yang direservasi utk majors: alt diblokir saat posisi non-major sudah
# mengisi MAX_OPEN_POSITIONS - N. 0 = off.
MAJORS_RESERVED_SLOTS = int(os.getenv("MAJORS_RESERVED_SLOTS", "0") or 0)
# Tolak entry bila candle primary terakhir yang close berwarna merah. 0 = off.
ENTRY_CANDLE_CONFIRMATION_ENABLED = os.getenv(
    "ENTRY_CANDLE_CONFIRMATION_ENABLED", "0"
).strip().lower() in ("1", "true", "yes", "on")
# Interval sampling jalur harga posisi terbuka (detik); 0 = off.
PX_PATH_SAMPLE_INTERVAL_S = float(os.getenv("PX_PATH_SAMPLE_INTERVAL_S", "300") or 300)
# ── SHORT LANE (2026-08-18): uji coba short, buku modal terpisah ────────────
# Simulasi murni: tanpa order, tanpa leverage, tanpa funding rate.
SHORT_LANE_ENABLED = os.getenv("SHORT_LANE_ENABLED", "0").strip().lower() in (
    "1", "true", "yes", "on",
)
SHORT_LANE_CAPITAL = float(os.getenv("SHORT_LANE_CAPITAL", "10000") or 10000)
SHORT_LANE_POSITION_PCT = float(os.getenv("SHORT_LANE_POSITION_PCT", "0.10") or 0.10)
SHORT_LANE_MAX_POSITIONS = int(os.getenv("SHORT_LANE_MAX_POSITIONS", "6") or 6)
# Bracket terbaik dari uji train/test 18 Ags (stop 3% / target 4%).
SHORT_LANE_STOP_PCT = float(os.getenv("SHORT_LANE_STOP_PCT", "0.03") or 0.03)
SHORT_LANE_TARGET_PCT = float(os.getenv("SHORT_LANE_TARGET_PCT", "0.04") or 0.04)
SHORT_LANE_TRAIL_ARM_PCT = float(os.getenv("SHORT_LANE_TRAIL_ARM_PCT", "0.025") or 0.025)
SHORT_LANE_TRAIL_PCT = float(os.getenv("SHORT_LANE_TRAIL_PCT", "0.015") or 0.015)
SHORT_LANE_MAX_HOLD_S = float(os.getenv("SHORT_LANE_MAX_HOLD_S", "64800") or 64800)
SHORT_LANE_FEE_ROUND_TRIP = float(os.getenv("SHORT_LANE_FEE_ROUND_TRIP", "0.002") or 0.002)

# Lantai pengali ukuran dari market conviction (2026-08-31). Policy NEUTRAL
# memakai 0,75 (hardcoded di _STATE_POLICY) dan ikut menekan utilisasi modal.
# 0 = perilaku lama (tanpa lantai).
CONVICTION_SIZE_MULT_FLOOR = float(os.getenv("CONVICTION_SIZE_MULT_FLOOR", "0") or 0)

# Throttle pencatatan konteks entry per pair (detik); 0 = off (2026-08-01).
ENTRY_CTX_LOG_INTERVAL_S = float(os.getenv("ENTRY_CTX_LOG_INTERVAL_S", "900") or 900)
# Scanner selalu deep-scan pair MAJOR_CRYPTO_BASES tiap cycle (2026-07-19).
SCANNER_INCLUDE_MAJORS = os.getenv("SCANNER_INCLUDE_MAJORS", "0").strip().lower() in (
    "1", "true", "yes", "on",
)

_meme_bases = os.getenv(
    "MEME_COIN_BASES",
    "DOGE,PEPE,WIF,SHIB,FLOKI,BONK,MEME,PIPPIN,FARTCOIN,TROLLSOL,TROLL,ZEREBRO",
).strip()
MEME_COIN_BASES = tuple(x.strip().upper() for x in _meme_bases.split(",") if x.strip())
STABLECOIN_MAX_TP_PCT = float(os.getenv("STABLECOIN_MAX_TP_PCT", "0.010") or 0.010)
STABLECOIN_MAX_SL_PCT = float(os.getenv("STABLECOIN_MAX_SL_PCT", "0.006") or 0.006)
STABLECOIN_TARGET_TP_PCT = float(os.getenv("STABLECOIN_TARGET_TP_PCT", "0.006") or 0.006)
STABLECOIN_SIZE_MULT = float(os.getenv("STABLECOIN_SIZE_MULT", "0.55") or 0.55)
EQUITY_MAX_TP_PCT = float(os.getenv("EQUITY_MAX_TP_PCT", "0.08") or 0.08)
EQUITY_MAX_SL_PCT = float(os.getenv("EQUITY_MAX_SL_PCT", "0.015") or 0.015)
EQUITY_SIZE_MULT = float(os.getenv("EQUITY_SIZE_MULT", "0.65") or 0.65)
# Major-crypto stop cap (was the 0.03 dataclass default in asset_classifier).
MAJOR_MAX_SL_PCT = float(os.getenv("MAJOR_MAX_SL_PCT", "0.20") or 0.20)   # PERBAIKAN-U2: 0,05 memotong SL adaptif (>5%)
MEME_MAX_TP_PCT = float(os.getenv("MEME_MAX_TP_PCT", "0.16") or 0.16)
MEME_MAX_SL_PCT = float(os.getenv("MEME_MAX_SL_PCT", "0.02") or 0.02)
MEME_SIZE_MULT = float(os.getenv("MEME_SIZE_MULT", "0.70") or 0.70)
ILLIQUID_MAX_VOLUME_QUOTE = _env_float("ILLIQUID_MAX_VOLUME_QUOTE", "ILLIQUID_MAX_VOLUME_IDR", "800000000")

# ══════════════════════════════════════════════════════
# EXECUTION
# ══════════════════════════════════════════════════════
ORDER_RETRY_ATTEMPTS   = 3
ORDER_RETRY_DELAY_SEC  = 3
ORDER_STALE_MINUTES    = 10
# Minimum IDR per live order. Raised from 10k to 50k to prevent dust/debris
# positions that appear/disappear on the exchange UI (e.g. 16k IDR DOGE/IDR).
# Indodax technical minimum is 10k but practical minimum for meaningful trading
# is 50k — below this, positions are indistinguishable from fee residuals.
# Min order value — exchange-aware
# Bybit: min order ~1 USDT, pakai 2 USDT untuk safety margin
# Indodax: min 50.000 IDR
# PERBAIKAN-O1 (19 Sep 2026): sebelumnya nilai KERAS = 5 sehingga .env
# DIABAIKAN (padahal .env menulis 10). Order kecil terkena biaya yang secara persentase lebih mahal.
MIN_ORDER_VALUE_QUOTE = float(os.getenv("MIN_ORDER_VALUE_QUOTE", "25"))
MIN_FREE_QUOTE_FOR_NEW_ENTRY = float(os.getenv("MIN_FREE_QUOTE_FOR_NEW_ENTRY", "5"))    # USDT
MIN_CASH_RESERVE_QUOTE       = float(_env("MIN_CASH_RESERVE_QUOTE", "MIN_CASH_RESERVE_IDR", "5"))    # USDT

LIVE_AUTO_UPSIZE_TO_MIN = os.getenv("LIVE_AUTO_UPSIZE_TO_MIN", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
LIVE_MIN_NOTIONAL_COOLDOWN_S = float(os.getenv("LIVE_MIN_NOTIONAL_COOLDOWN_S", "900") or 900)
LIVE_MIN_NOTIONAL_UPSIZE_MAX_MULT = float(
    os.getenv("LIVE_MIN_NOTIONAL_UPSIZE_MAX_MULT", "1.50") or 1.50
)
# Balanced: allow upsize to exchange min when within this fraction of deployable pool
LIVE_UPSIZE_MAX_POOL_PCT = float(os.getenv("LIVE_UPSIZE_MAX_POOL_PCT", "0.15") or 0.15)
LIVE_PAIR_REENTRY_COOLDOWN_S = float(os.getenv("LIVE_PAIR_REENTRY_COOLDOWN_S", "3600") or 3600)
LIVE_PAIR_REENTRY_COOLDOWN_AFTER_SL_S = float(
    os.getenv("LIVE_PAIR_REENTRY_COOLDOWN_AFTER_SL_S", "7200") or 7200
)
# Longer cooldown after profit-lock / peak-giveback exits (Jun 2026 churn lesson).
LIVE_PAIR_REENTRY_COOLDOWN_AFTER_PEAK_GIVEBACK_S = float(
    os.getenv("LIVE_PAIR_REENTRY_COOLDOWN_AFTER_PEAK_GIVEBACK_S", "5400") or 5400
)
LIVE_PAIR_ORPHAN_ADOPTION_COOLDOWN_S = float(
    os.getenv("LIVE_PAIR_ORPHAN_ADOPTION_COOLDOWN_S", "14400") or 14400
)
LIVE_PAIR_ORPHAN_BAN_COUNT = int(os.getenv("LIVE_PAIR_ORPHAN_BAN_COUNT", "2") or 2)
LIVE_PAIR_ORPHAN_BAN_WINDOW_S = float(
    os.getenv("LIVE_PAIR_ORPHAN_BAN_WINDOW_S", "86400") or 86400
)
LIVE_PAIR_ORPHAN_BAN_DURATION_S = float(
    os.getenv("LIVE_PAIR_ORPHAN_BAN_DURATION_S", "86400") or 86400
)
LIVE_ROLLBACK_MAX_RETRIES = int(os.getenv("LIVE_ROLLBACK_MAX_RETRIES", "3") or 3)
LIVE_ROLLBACK_RETRY_DELAY_S = float(os.getenv("LIVE_ROLLBACK_RETRY_DELAY_S", "2.0") or 2.0)
# Block re-entry after N realized losses on same pair within window.
LIVE_PAIR_LOSS_STREAK_MAX = int(os.getenv("LIVE_PAIR_LOSS_STREAK_MAX", "2") or 2)
LIVE_PAIR_LOSS_STREAK_WINDOW_S = float(
    os.getenv("LIVE_PAIR_LOSS_STREAK_WINDOW_S", "86400") or 86400
)
# Cap live opens per calendar day. 0 = unlimited (default for all exchanges).
_LIVE_MAX_ENTRIES_DEFAULT = "0"
LIVE_MAX_ENTRIES_PER_DAY = int(
    os.getenv("LIVE_MAX_ENTRIES_PER_DAY", _LIVE_MAX_ENTRIES_DEFAULT) or _LIVE_MAX_ENTRIES_DEFAULT
)
# MAX_CAPITAL_DEPLOYMENT_RATIO: max fraction of free IDR considered for new buys (0–1).
MAX_CAPITAL_DEPLOYMENT_RATIO = float(os.getenv("MAX_CAPITAL_DEPLOYMENT_RATIO", "0.80"))

# ── Portfolio / recovery / stabilization (.env) ─────────────────────────
# Minimum notional to treat a spot holding as a position (below = dust).
# Exchange-aware: Bybit=USDT, Indodax=IDR
MIN_POSITION_VALUE_QUOTE = float(_env("MIN_POSITION_VALUE_QUOTE", "MIN_POSITION_VALUE_IDR", "2"))     # 2 USDT dust floor
# Rebuild Position rows from exchange balances when JSON registry is empty or incomplete.
WALLET_RECOVERY_ENABLED = os.getenv("WALLET_RECOVERY_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
# Live-only: auto-adopt untracked wallet holdings as EXCHANGE_RECOVERY (bypasses entry gates).
# P0 audit: default OFF — set EXCHANGE_RECOVERY_LIVE_ENABLED=1 to re-enable orphan adoption.
EXCHANGE_RECOVERY_LIVE_ENABLED = os.getenv("EXCHANGE_RECOVERY_LIVE_ENABLED", "0").strip().lower() in (
    "1", "true", "yes", "on",
)
# If unset: ON in live (catch orphan spot like SUI/IDR), OFF in paper. Set ADOPT_MANUAL_WALLET_HOLDINGS=false to force off.
_ADOPT_RAW = os.getenv("ADOPT_MANUAL_WALLET_HOLDINGS", "").strip().lower()
if _ADOPT_RAW in ("0", "false", "no", "off"):
    ADOPT_MANUAL_WALLET_HOLDINGS = False
elif _ADOPT_RAW in ("1", "true", "yes", "on"):
    ADOPT_MANUAL_WALLET_HOLDINGS = True
else:
    ADOPT_MANUAL_WALLET_HOLDINGS = TRADING_MODE == "live"
# Minimum IDR notional to report/recover wallet orphans (defaults to position dust floor).
MIN_ORPHAN_NOTIONAL_QUOTE = float(os.getenv("MIN_ORPHAN_NOTIONAL_QUOTE", str(MIN_POSITION_VALUE_QUOTE)) or 0)
# Comma-separated base assets excluded from orphan audit (quote IDR implied).
ORPHAN_EXCLUDE_ASSETS = os.getenv("ORPHAN_EXCLUDE_ASSETS", "USDT").strip()
# Periodic ghost flush + reconciliation log (0 = disabled).
RECONCILE_LIVE_EVERY_N_CYCLES = int(os.getenv("RECONCILE_LIVE_EVERY_N_CYCLES", "15"))
# Fast wallet vs open-position check (manual external sell). 1 = every cycle.
LIGHT_RECONCILE_EVERY_N_CYCLES = int(os.getenv("LIGHT_RECONCILE_EVERY_N_CYCLES", "5"))
# Adopt untracked wallet assets during fast reconcile (exchange = source of truth).
_LIGHT_WALLET_ADOPT_RAW = os.getenv("LIGHT_RECONCILE_WALLET_ADOPT", "").strip().lower()
if _LIGHT_WALLET_ADOPT_RAW in ("0", "false", "no", "off"):
    LIGHT_RECONCILE_WALLET_ADOPT = False
elif _LIGHT_WALLET_ADOPT_RAW in ("1", "true", "yes", "on"):
    LIGHT_RECONCILE_WALLET_ADOPT = True
else:
    LIGHT_RECONCILE_WALLET_ADOPT = TRADING_MODE == "live"
LIGHT_RECONCILE_MAX_NEW_POSITIONS_PER_CYCLE = int(
    os.getenv("LIGHT_RECONCILE_MAX_NEW_POSITIONS_PER_CYCLE", "8") or 8
)
# Bybit spot entry = execution-history cost basis (matches UI Spot Cost); bot must not diverge.
BYBIT_ENTRY_AS_SOURCE_OF_TRUTH = os.getenv("BYBIT_ENTRY_AS_SOURCE_OF_TRUTH", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
BYBIT_SPOT_COST_CACHE_TTL_S = int(os.getenv("BYBIT_SPOT_COST_CACHE_TTL_S", "300") or 300)
# Fee ledger + daily budget gates (Bybit transaction log / fill fees).
BYBIT_FEE_MANAGEMENT_ENABLED = os.getenv("BYBIT_FEE_MANAGEMENT_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
BYBIT_FEE_GATE_BEFORE_ENTRY = os.getenv("BYBIT_FEE_GATE_BEFORE_ENTRY", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
BYBIT_MAX_DAILY_FEE_USDT = float(os.getenv("BYBIT_MAX_DAILY_FEE_USDT", "15") or 15)
BYBIT_FEE_BUDGET_PCT_EQUITY = float(os.getenv("BYBIT_FEE_BUDGET_PCT_EQUITY", "0.015") or 0.015)
# Wallet price map: one bulk ticker fetch (Bybit REST / cache) instead of per-asset boot storm.
WALLET_PRICE_BULK_FIRST_ENABLED = os.getenv("WALLET_PRICE_BULK_FIRST_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Cap individual ticker fallbacks when bulk cache misses (prevents 88-asset boot hang).
WALLET_PRICE_MAX_INDIVIDUAL_FETCH = int(os.getenv("WALLET_PRICE_MAX_INDIVIDUAL_FETCH", "16") or 16)
# Minimum USDT notional to keep a wallet line after Bybit/Binance balance fetch.
LIVE_WALLET_MATERIAL_MIN_USDT = float(os.getenv("LIVE_WALLET_MATERIAL_MIN_USDT", "1.0") or 1.0)
# Active wallet monitoring while position is open — full screening each cycle when >= this USDT.
WALLET_ACTIVE_MONITOR_MIN_USDT = float(os.getenv("WALLET_ACTIVE_MONITOR_MIN_USDT", "5.0") or 5.0)
# Post-close debris tier — slow balance check only (no full screening / WS / orphan adopt).
WALLET_DEBRIS_MONITOR_ENABLED = os.getenv("WALLET_DEBRIS_MONITOR_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
WALLET_DEBRIS_CHECK_EVERY_N_CYCLES = int(os.getenv("WALLET_DEBRIS_CHECK_EVERY_N_CYCLES", "12") or 12)
WALLET_DEBRIS_DUST_MIN_USDT = float(
    os.getenv("WALLET_DEBRIS_DUST_MIN_USDT", os.getenv("LIVE_WALLET_MATERIAL_MIN_USDT", "1.0")) or 1.0
)
WALLET_BALANCE_DUST_FILTER_ENABLED = os.getenv("WALLET_BALANCE_DUST_FILTER_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Periodic wallet ↔ open-position sync (adopt orphans + qty pull-up + SL/TP refresh).
WALLET_PERIODIC_SYNC_ENABLED = os.getenv("WALLET_PERIODIC_SYNC_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
WALLET_RECOVERY_SL_PCT = float(os.getenv("WALLET_RECOVERY_SL_PCT", "0.015") or 0.015)
WALLET_RECOVERY_TP_PCT = float(os.getenv("WALLET_RECOVERY_TP_PCT", "0.025") or 0.025)
WALLET_RECOVERY_FAR_FROM_ENTRY_PCT = float(
    os.getenv("WALLET_RECOVERY_FAR_FROM_ENTRY_PCT", "0.05") or 0.05
)
WALLET_RECOVERY_UNDERWATER_SL_FROM_MARK = os.getenv(
    "WALLET_RECOVERY_UNDERWATER_SL_FROM_MARK", "1"
).strip().lower() in ("1", "true", "yes", "on")
WALLET_QTY_PULLUP_FOR_RECOVERED = os.getenv("WALLET_QTY_PULLUP_FOR_RECOVERED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
WALLET_RECOVERY_SLTP_REFRESH_EVERY_N_CYCLES = int(
    os.getenv("WALLET_RECOVERY_SLTP_REFRESH_EVERY_N_CYCLES", "1") or 1
)
# Wallet adoption guards (audit P1 — prevent mass phantom adoption).
WALLET_ADOPT_MAX_NOTIONAL_PCT = float(os.getenv("WALLET_ADOPT_MAX_NOTIONAL_PCT", "0.15") or 0.15)
WALLET_ADOPT_REQUIRE_PRIOR_TRACK = os.getenv("WALLET_ADOPT_REQUIRE_PRIOR_TRACK", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Pair-level trade history counts as prior track (qty mismatch allowed for orphan recovery).
WALLET_ADOPT_PAIR_HISTORY_RELAXED = os.getenv("WALLET_ADOPT_PAIR_HISTORY_RELAXED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Higher adoption cap for material orphans with bot trade history (recovery only).
WALLET_ADOPT_RECOVERY_MAX_NOTIONAL_PCT = float(
    os.getenv("WALLET_ADOPT_RECOVERY_MAX_NOTIONAL_PCT", "0.35") or 0.35
)
# Block new live entries when total untracked wallet exposure exceeds this fraction of equity.
UNTRACKED_EXPOSURE_ENTRY_BLOCK_PCT = float(
    os.getenv("UNTRACKED_EXPOSURE_ENTRY_BLOCK_PCT", "0.30") or 0.30
)
# Adopt material exchange orphans without jsonl history (LA-style), capped by recovery notional %.
WALLET_ADOPT_MATERIAL_WITHOUT_HISTORY = os.getenv(
    "WALLET_ADOPT_MATERIAL_WITHOUT_HISTORY", "1"
).strip().lower() in ("1", "true", "yes", "on")
# Startup: adopt ALL material untracked wallet positions (not limited per cycle).
WALLET_STARTUP_ADOPT_ALL_ORPHANS = os.getenv("WALLET_STARTUP_ADOPT_ALL_ORPHANS", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Recovered wallet positions get full exit management (trailing / profit lock), not safe_mode-only.
WALLET_RECOVERY_MANAGED_EXIT = os.getenv("WALLET_RECOVERY_MANAGED_EXIT", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
WALLET_ORPHAN_LEARNING_ENABLED = os.getenv("WALLET_ORPHAN_LEARNING_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
WALLET_RECON_OWNERSHIP_FLIP_DEBOUNCE_S = float(
    os.getenv("WALLET_RECON_OWNERSHIP_FLIP_DEBOUNCE_S", "60") or 60
)
# P0: force-adopt untracked wallet holdings before zero_orphan blocks new entries.
WALLET_FORCE_ADOPT_UNTRACKED_ENABLED = os.getenv(
    "WALLET_FORCE_ADOPT_UNTRACKED_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
WALLET_ZERO_ORPHAN_MAX_ADOPT_ATTEMPTS = int(
    os.getenv("WALLET_ZERO_ORPHAN_MAX_ADOPT_ATTEMPTS", "3") or 3
)
# Reuse wallet_inventory_audit cache in entry guard (seconds).
WALLET_INVENTORY_CACHE_MAX_AGE_S = float(
    os.getenv("WALLET_INVENTORY_CACHE_MAX_AGE_S", "90") or 90
)
# P2: require N consecutive zero-balance reads before ghost purge removes engine row.
WALLET_GHOST_PURGE_ZERO_CONFIRM_READS = int(
    os.getenv("WALLET_GHOST_PURGE_ZERO_CONFIRM_READS", "2") or 2
)
# P1: include material untracked wallet pairs in public WS subscription set.
WS_SUBSCRIBE_MATERIAL_WALLET_PAIRS = os.getenv(
    "WS_SUBSCRIBE_MATERIAL_WALLET_PAIRS", "1"
).strip().lower() in ("1", "true", "yes", "on")
# Persistence drift auto-heal (±N positions) — re-sync JSON from engine, no mass adopt.
PERSISTENCE_AUTO_HEAL_ENABLED = os.getenv("PERSISTENCE_AUTO_HEAL_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
PERSISTENCE_AUTO_HEAL_MAX_DRIFT = int(os.getenv("PERSISTENCE_AUTO_HEAL_MAX_DRIFT", "2") or 2)
# Live pair blacklist — hard entry skip (exits / recovery unaffected).
LIVE_PAIR_BLACKLIST_ENABLED = os.getenv("LIVE_PAIR_BLACKLIST_ENABLED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Optional hard entry skip (exits / recovery unaffected). Default off on Binance.
LIVE_PAIR_BLACKLIST = os.getenv("LIVE_PAIR_BLACKLIST", "").strip()
# Hybrid cross-exchange collision guard (same symbol, different token/price).
HYBRID_PAIR_COLLISION_ENABLED = os.getenv("HYBRID_PAIR_COLLISION_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
HYBRID_PAIR_COLLISION_MAX_FRAC = float(os.getenv("HYBRID_PAIR_COLLISION_MAX_FRAC", "0.25") or 0.25)
HYBRID_PAIR_COLLISION_CACHE_TTL_S = float(
    os.getenv("HYBRID_PAIR_COLLISION_CACHE_TTL_S", "3600") or 3600
)
HYBRID_PAIR_COLLISION_KNOWN = os.getenv("HYBRID_PAIR_COLLISION_KNOWN", "LIT/USDT").strip()
# Monitor mark price sanity (reject impossible jumps vs entry/last good mark).
MONITOR_PRICE_SANITY_ENABLED = os.getenv("MONITOR_PRICE_SANITY_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
MONITOR_PRICE_MAX_JUMP_FRAC = float(os.getenv("MONITOR_PRICE_MAX_JUMP_FRAC", "0.25") or 0.25)
# Trap pairs: high WR / poor payoff — scrutiny, not blacklist. Default off.
TRAP_PAIR_WATCH_BASES = os.getenv("TRAP_PAIR_WATCH_BASES", "").strip()
TRAP_PAIR_SIZE_MULT = float(os.getenv("TRAP_PAIR_SIZE_MULT", "0.5") or 0.5)
TRAP_PAIR_WALLET_ADOPT_MAX_PCT = float(os.getenv("TRAP_PAIR_WALLET_ADOPT_MAX_PCT", "0.08") or 0.08)
TRAP_PAIR_MIN_CONF_BOOST = float(os.getenv("TRAP_PAIR_MIN_CONF_BOOST", "0.05") or 0.05)
# Strategy allocation weights — multiply live/paper alloc after risk caps (audit P2).
STRATEGY_SIZE_MULT_TREND = float(os.getenv("STRATEGY_SIZE_MULT_TREND", "1.0") or 1.0)
STRATEGY_SIZE_MULT_CONSENSUS_CONT = float(
    os.getenv("STRATEGY_SIZE_MULT_CONSENSUS_CONT", "1.0") or 1.0
)
STRATEGY_SIZE_MULT_EARLY_MOMENTUM = float(
    os.getenv("STRATEGY_SIZE_MULT_EARLY_MOMENTUM", "1.0") or 1.0
)
STRATEGY_SIZE_MULT_DEFAULT = float(os.getenv("STRATEGY_SIZE_MULT_DEFAULT", "1.0") or 1.0)

# ══════════════════════════════════════════════════════
# ASYM_GUARD — asymmetric exit + portfolio risk layer
# ══════════════════════════════════════════════════════
ASYM_GUARD_ENABLED = os.getenv("ASYM_GUARD_ENABLED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Phase A = CONSENSUS_CONT only; Phase B = include TREND + EARLY_MOMENTUM
ASYM_GUARD_PHASE = os.getenv("ASYM_GUARD_PHASE", "A").strip().upper()
ASYM_GUARD_ALLOWED_SOURCES = os.getenv("ASYM_GUARD_ALLOWED_SOURCES", "CONSENSUS_CONT").strip()
ASYM_GUARD_ALLOWED_REGIMES_CONSENSUS_CONT = os.getenv(
    "ASYM_GUARD_ALLOWED_REGIMES_CONSENSUS_CONT", "TRENDING,SIDEWAYS"
).strip()
ASYM_GUARD_ALLOWED_REGIMES_TREND = os.getenv(
    "ASYM_GUARD_ALLOWED_REGIMES_TREND", "TRENDING"
).strip()
ASYM_GUARD_ALLOWED_REGIMES_EARLY_MOMENTUM = os.getenv(
    "ASYM_GUARD_ALLOWED_REGIMES_EARLY_MOMENTUM", "TRENDING,TRENDING_VOLATILE"
).strip()
ASYM_GUARD_MIN_PLANNED_RR = float(os.getenv("ASYM_GUARD_MIN_PLANNED_RR", "2.0") or 2.0)
ASYM_GUARD_MAX_ATR_PCT = float(os.getenv("ASYM_GUARD_MAX_ATR_PCT", "6.0") or 6.0)
ASYM_GUARD_MAX_ATR_REJECT_PCT = float(os.getenv("ASYM_GUARD_MAX_ATR_REJECT_PCT", "10.0") or 10.0)
ASYM_GUARD_HIGH_ATR_SIZE_MULT = float(os.getenv("ASYM_GUARD_HIGH_ATR_SIZE_MULT", "0.25") or 0.25)
ASYM_GUARD_STOP_ATR_MULT = float(os.getenv("ASYM_GUARD_STOP_ATR_MULT", "1.3") or 1.3)
ASYM_GUARD_MIN_STOP_PCT = float(os.getenv("ASYM_GUARD_MIN_STOP_PCT", "0.006") or 0.006)
ASYM_GUARD_MAX_STOP_PCT = float(os.getenv("ASYM_GUARD_MAX_STOP_PCT", "0.012") or 0.012)
ASYM_GUARD_CATASTROPHE_STOP_PCT = float(
    os.getenv("ASYM_GUARD_CATASTROPHE_STOP_PCT", "0.024") or 0.024
)
ASYM_GUARD_TP_PLACEHOLDER_PCT = float(
    os.getenv("ASYM_GUARD_TP_PLACEHOLDER_PCT", "0.15") or 0.15
)
ASYM_GUARD_BE_TRIGGER_PCT = float(os.getenv("ASYM_GUARD_BE_TRIGGER_PCT", "0.008") or 0.008)
ASYM_GUARD_BE_TRIGGER_R = float(os.getenv("ASYM_GUARD_BE_TRIGGER_R", "0.85") or 0.85)
ASYM_GUARD_TRAIL_TRIGGER_PCT = float(os.getenv("ASYM_GUARD_TRAIL_TRIGGER_PCT", "0.012") or 0.012)
ASYM_GUARD_TRAIL_TRIGGER_R = float(os.getenv("ASYM_GUARD_TRAIL_TRIGGER_R", "1.35") or 1.35)
ASYM_GUARD_TRAIL_ATR_MULT = float(os.getenv("ASYM_GUARD_TRAIL_ATR_MULT", "1.35") or 1.35)
ASYM_GUARD_TRAIL_MIN_PCT = float(os.getenv("ASYM_GUARD_TRAIL_MIN_PCT", "0.012") or 0.012)
# TREND stall exit — cut immediately-wrong TREND entries held with near-zero MFE.
ASYM_GUARD_TREND_STALL_EXIT_ENABLED = os.getenv(
    "ASYM_GUARD_TREND_STALL_EXIT_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
ASYM_GUARD_TREND_STALL_MIN_CANDLES = int(os.getenv("ASYM_GUARD_TREND_STALL_MIN_CANDLES", "6") or 6)
ASYM_GUARD_TREND_STALL_MAX_MFE_PCT = float(
    os.getenv("ASYM_GUARD_TREND_STALL_MAX_MFE_PCT", "0.003") or 0.003
)
ASYM_GUARD_TREND_SIZE_MULT = float(os.getenv("ASYM_GUARD_TREND_SIZE_MULT", "0.70") or 0.70)
ASYM_GUARD_TREND_MIN_VOL_RATIO = float(os.getenv("ASYM_GUARD_TREND_MIN_VOL_RATIO", "1.3") or 1.3)
ASYM_GUARD_TREND_MAX_CONCURRENT = int(os.getenv("ASYM_GUARD_TREND_MAX_CONCURRENT", "4") or 4)
ASYM_GUARD_TRAIL_MIN_PROFIT_PCT = float(os.getenv("ASYM_GUARD_TRAIL_MIN_PROFIT_PCT", "0.005") or 0.005)
# Post-entry abort (MFE flat + underwater after 3–6 candles) — disabled by default:
# pays round-trip execution cost to learn what entry gates should have blocked.
ASYM_GUARD_ENTRY_QUALITY_GATE_ENABLED = os.getenv(
    "ASYM_GUARD_ENTRY_QUALITY_GATE_ENABLED", "0"
).strip().lower() in ("1", "true", "yes", "on")
# Entry-time preflight for ASYM_GUARD (replaces exit-side abort philosophy).
ASYM_GUARD_ENTRY_PREFLIGHT_ENABLED = os.getenv(
    "ASYM_GUARD_ENTRY_PREFLIGHT_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
ASYM_GUARD_ENTRY_MIN_FINAL_SCORE = float(
    os.getenv("ASYM_GUARD_ENTRY_MIN_FINAL_SCORE", "0.58") or 0.58
)
ASYM_GUARD_ENTRY_MIN_ML_CONFIDENCE = float(
    os.getenv("ASYM_GUARD_ENTRY_MIN_ML_CONFIDENCE", "0.52") or 0.52
)
ASYM_GUARD_ENTRY_MIN_EXEC_QUALITY = float(
    os.getenv("ASYM_GUARD_ENTRY_MIN_EXEC_QUALITY", "0.40") or 0.40
)
ASYM_GUARD_ENTRY_QUALITY_MIN_CANDLES = int(
    os.getenv("ASYM_GUARD_ENTRY_QUALITY_MIN_CANDLES", "3") or 3
)
ASYM_GUARD_ENTRY_QUALITY_MAX_CANDLES = int(
    os.getenv("ASYM_GUARD_ENTRY_QUALITY_MAX_CANDLES", "6") or 6
)
ASYM_GUARD_ENTRY_QUALITY_MAX_MFE_PCT = float(
    os.getenv("ASYM_GUARD_ENTRY_QUALITY_MAX_MFE_PCT", "0.002") or 0.002
)
ASYM_GUARD_MAX_HOLD_CANDLES = int(os.getenv("ASYM_GUARD_MAX_HOLD_CANDLES", "36") or 36)
ASYM_GUARD_TIME_STOP_PEAK_PCT = float(os.getenv("ASYM_GUARD_TIME_STOP_PEAK_PCT", "0.003") or 0.003)
ASYM_GUARD_SIDEWAYS_STOP_ATR_MULT = float(os.getenv("ASYM_GUARD_SIDEWAYS_STOP_ATR_MULT", "2.0") or 2.0)
ASYM_GUARD_SIDEWAYS_MIN_STOP_PCT = float(os.getenv("ASYM_GUARD_SIDEWAYS_MIN_STOP_PCT", "0.008") or 0.008)
ASYM_GUARD_SIDEWAYS_MAX_STOP_PCT = float(os.getenv("ASYM_GUARD_SIDEWAYS_MAX_STOP_PCT", "0.020") or 0.020)
ASYM_GUARD_SIDEWAYS_MAX_HOLD_CANDLES = int(os.getenv("ASYM_GUARD_SIDEWAYS_MAX_HOLD_CANDLES", "48") or 48)
ASYM_GUARD_SIDEWAYS_TIME_STOP_PEAK_PCT = float(
    os.getenv("ASYM_GUARD_SIDEWAYS_TIME_STOP_PEAK_PCT", "0.002") or 0.002
)
# TIME_STOP context — majors / weekend / low-vol get longer hold + lower peak bar.
ASYM_GUARD_TIME_STOP_CONTEXT_ENABLED = os.getenv(
    "ASYM_GUARD_TIME_STOP_CONTEXT_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
ASYM_GUARD_TIME_STOP_MAJOR_ENABLED = os.getenv(
    "ASYM_GUARD_TIME_STOP_MAJOR_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
ASYM_GUARD_MAJOR_TIME_STOP_HOLD_MULT = float(
    os.getenv("ASYM_GUARD_MAJOR_TIME_STOP_HOLD_MULT", "1.5") or 1.5
)
ASYM_GUARD_MAJOR_TIME_STOP_PEAK_PCT = float(
    os.getenv("ASYM_GUARD_MAJOR_TIME_STOP_PEAK_PCT", "0.0015") or 0.0015
)
ASYM_GUARD_TIME_STOP_WEEKEND_ENABLED = os.getenv(
    "ASYM_GUARD_TIME_STOP_WEEKEND_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
ASYM_GUARD_WEEKEND_TIME_STOP_HOLD_MULT = float(
    os.getenv("ASYM_GUARD_WEEKEND_TIME_STOP_HOLD_MULT", "1.5") or 1.5
)
ASYM_GUARD_WEEKEND_TIME_STOP_PEAK_PCT = float(
    os.getenv("ASYM_GUARD_WEEKEND_TIME_STOP_PEAK_PCT", "0.0015") or 0.0015
)
ASYM_GUARD_TIME_STOP_LOW_VOL_ENABLED = os.getenv(
    "ASYM_GUARD_TIME_STOP_LOW_VOL_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
ASYM_GUARD_LOW_VOL_ATR_PCT_THRESHOLD = float(
    os.getenv("ASYM_GUARD_LOW_VOL_ATR_PCT_THRESHOLD", "0.45") or 0.45
)
ASYM_GUARD_LOW_VOL_TIME_STOP_HOLD_MULT = float(
    os.getenv("ASYM_GUARD_LOW_VOL_TIME_STOP_HOLD_MULT", "1.35") or 1.35
)
ASYM_GUARD_LOW_VOL_TIME_STOP_PEAK_PCT = float(
    os.getenv("ASYM_GUARD_LOW_VOL_TIME_STOP_PEAK_PCT", "0.0012") or 0.0012
)
ASYM_GUARD_TIME_STOP_MAX_HOLD_CANDLES = int(
    os.getenv("ASYM_GUARD_TIME_STOP_MAX_HOLD_CANDLES", "72") or 72
)
ASYM_GUARD_TIME_STOP_PEAK_FLOOR = float(
    os.getenv("ASYM_GUARD_TIME_STOP_PEAK_FLOOR", "0.0008") or 0.0008
)
# Skip TIME_STOP while position is underwater — let hard SL / BE handle losers.
ASYM_GUARD_TIME_STOP_SKIP_UNDERWATER = os.getenv(
    "ASYM_GUARD_TIME_STOP_SKIP_UNDERWATER", "1"
).strip().lower() in ("1", "true", "yes", "on")
ASYM_GUARD_PAIR_DAILY_LOSS_CAP = float(os.getenv("ASYM_GUARD_PAIR_DAILY_LOSS_CAP", "50.0") or 50.0)
ASYM_GUARD_ACCOUNT_DAILY_LOSS_CAP = float(
    os.getenv("ASYM_GUARD_ACCOUNT_DAILY_LOSS_CAP", "150.0") or 150.0
)

# ── PATCH T-A (20 Sep 2026): CAP RUGI HARIAN PROPORSIONAL MODAL ──────────
# MASALAH: cap sebelumnya NOMINAL TETAP (150 USDT akun, 50 USDT pair).
#   modal  500 -> 30,00% modal  (BAHAYA)
#   modal 2000 ->  7,50% modal  (terlalu longgar)
#   modal  40k ->  0,38% modal  (terlalu ketat)
# RANCANGAN: cap = MIN(nominal_lama, persen x ekuitas).
#   -> TIDAK PERNAH lebih longgar dari sebelumnya (aman).
#   -> menyesuaikan otomatis saat modal berubah.
# Fail-safe: persen 0 / ekuitas tidak terbaca -> pakai nominal lama.
ASYM_GUARD_ACCOUNT_DAILY_LOSS_PCT = float(
    os.getenv("ASYM_GUARD_ACCOUNT_DAILY_LOSS_PCT", "0.015") or 0.015
)
ASYM_GUARD_PAIR_DAILY_LOSS_PCT = float(
    os.getenv("ASYM_GUARD_PAIR_DAILY_LOSS_PCT", "0.005") or 0.005
)

ASYM_GUARD_LOSS_STREAK_PAUSE = int(os.getenv("ASYM_GUARD_LOSS_STREAK_PAUSE", "5") or 5)
ASYM_GUARD_COOLDOWN_MINUTES = float(os.getenv("ASYM_GUARD_COOLDOWN_MINUTES", "60.0") or 60.0)
ASYM_GUARD_MAX_TRADES_PER_DAY = int(os.getenv("ASYM_GUARD_MAX_TRADES_PER_DAY", "60") or 60)  # 0 = unlimited
ASYM_GUARD_MAX_CONCURRENT_POSITIONS = int(
    os.getenv("ASYM_GUARD_MAX_CONCURRENT_POSITIONS", "12") or 12
)
# High-conviction reserve — allow a few entries past hard caps (reduced size) so we do not miss setups.
ASYM_GUARD_SOFT_OVERFLOW_TRADES = int(os.getenv("ASYM_GUARD_SOFT_OVERFLOW_TRADES", "8") or 8)
ASYM_GUARD_SOFT_OVERFLOW_MIN_SCORE = float(
    os.getenv("ASYM_GUARD_SOFT_OVERFLOW_MIN_SCORE", "68.0") or 68.0
)
ASYM_GUARD_SOFT_OVERFLOW_SIZE_MULT = float(
    os.getenv("ASYM_GUARD_SOFT_OVERFLOW_SIZE_MULT", "0.6") or 0.6
)
ASYM_GUARD_SOFT_OVERFLOW_CONCURRENT = int(
    os.getenv("ASYM_GUARD_SOFT_OVERFLOW_CONCURRENT", "2") or 2
)
ASYM_GUARD_REGIME_OVERFLOW_TRADES = int(
    os.getenv("ASYM_GUARD_REGIME_OVERFLOW_TRADES", "10") or 10
)
ASYM_GUARD_REGIME_OVERFLOW_MIN_SCORE = float(
    os.getenv("ASYM_GUARD_REGIME_OVERFLOW_MIN_SCORE", "65.0") or 65.0
)
# Experiment integrity (P2): min ASYM_GUARD-era closes before stress can leave NEUTRAL
STRESS_MIN_SAMPLE = int(os.getenv("STRESS_MIN_SAMPLE", "10") or 10)
# One-shot: force fresh stress window on next boot; consumed via asym_guard_state.json
ASYM_GUARD_RESET_STRESS = os.getenv("ASYM_GUARD_RESET_STRESS", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)

# Pair loss attention — heavy losers: skip entries unless tape + score are strong.
PAIR_LOSS_ATTENTION_ENABLED = os.getenv("PAIR_LOSS_ATTENTION_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
PAIR_LOSS_ATTENTION_BASES = os.getenv("PAIR_LOSS_ATTENTION_BASES", "").strip()
PAIR_LOSS_ATTENTION_MIN_SCORE = float(os.getenv("PAIR_LOSS_ATTENTION_MIN_SCORE", "72.0") or 72.0)
PAIR_LOSS_ATTENTION_MIN_BREADTH = float(os.getenv("PAIR_LOSS_ATTENTION_MIN_BREADTH", "0.28") or 0.28)
PAIR_LOSS_ATTENTION_BLOCK_REGIMES = os.getenv(
    "PAIR_LOSS_ATTENTION_BLOCK_REGIMES", "TRENDING_VOLATILE"
).strip()
PAIR_LOSS_ATTENTION_BLOCK_BTC_BIAS = os.getenv(
    "PAIR_LOSS_ATTENTION_BLOCK_BTC_BIAS", "bearish"
).strip()
PAIR_LOSS_ATTENTION_REQUIRE_BULLISH_BTC = os.getenv(
    "PAIR_LOSS_ATTENTION_REQUIRE_BULLISH_BTC", "1"
).strip().lower() in ("1", "true", "yes", "on")
PAIR_LOSS_ATTENTION_SIZE_MULT = float(os.getenv("PAIR_LOSS_ATTENTION_SIZE_MULT", "0.45") or 0.45)
PAIR_LOSS_ATTENTION_CATASTROPHE_BLOCK_COUNT = int(
    os.getenv("PAIR_LOSS_ATTENTION_CATASTROPHE_BLOCK_COUNT", "2") or 2
)
# Low-liquidity WIB session — block new entries (02:00–05:30 default).
LOW_LIQ_SESSION_GATE_ENABLED = os.getenv("LOW_LIQ_SESSION_GATE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
LOW_LIQ_SESSION_START_WIB = int(os.getenv("LOW_LIQ_SESSION_START_WIB", "2") or 2)
LOW_LIQ_SESSION_START_MINUTE_WIB = int(os.getenv("LOW_LIQ_SESSION_START_MINUTE_WIB", "0") or 0)
LOW_LIQ_SESSION_END_WIB = int(os.getenv("LOW_LIQ_SESSION_END_WIB", "5") or 5)
LOW_LIQ_SESSION_END_MINUTE_WIB = int(os.getenv("LOW_LIQ_SESSION_END_MINUTE_WIB", "30") or 30)
# News intelligence — contextual advisory layer (never triggers BUY/SELL).
NEWS_INTELLIGENCE_ENABLED = os.getenv("NEWS_INTELLIGENCE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
NEWS_INTELLIGENCE_COLLECT_INTERVAL_S = float(
    os.getenv("NEWS_INTELLIGENCE_COLLECT_INTERVAL_S", "300") or 300
)
NEWS_INTELLIGENCE_BRIEF_INTERVAL_S = float(
    os.getenv("NEWS_INTELLIGENCE_BRIEF_INTERVAL_S", "1800") or 1800
)
NEWS_INTELLIGENCE_CONFIDENCE_MAX_PCT = float(
    os.getenv("NEWS_INTELLIGENCE_CONFIDENCE_MAX_PCT", "0.15") or 0.15
)
NEWS_RSS_TIMEOUT_S = float(os.getenv("NEWS_RSS_TIMEOUT_S", "7") or 7)
NEWS_NARRATIVE_WINDOW_H = float(os.getenv("NEWS_NARRATIVE_WINDOW_H", "24") or 24)
# Capital Flow Intelligence — price/volume-first sector capital tracking.
CAPITAL_FLOW_ENABLED = os.getenv("CAPITAL_FLOW_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
CAPITAL_FLOW_COLLECT_INTERVAL_S = float(os.getenv("CAPITAL_FLOW_COLLECT_INTERVAL_S", "300") or 300)
CAPITAL_FLOW_BRIEF_INTERVAL_S = float(os.getenv("CAPITAL_FLOW_BRIEF_INTERVAL_S", "1800") or 1800)
CAPITAL_FLOW_MAX_ENTRY_INFLUENCE = float(os.getenv("CAPITAL_FLOW_MAX_ENTRY_INFLUENCE", "0.15") or 0.15)
CAPITAL_FLOW_TOP3_BOOST = float(os.getenv("CAPITAL_FLOW_TOP3_BOOST", "0.10") or 0.10)
CAPITAL_FLOW_HOT_BOOST = float(os.getenv("CAPITAL_FLOW_HOT_BOOST", "0.15") or 0.15)
CAPITAL_FLOW_COLD_PENALTY = float(os.getenv("CAPITAL_FLOW_COLD_PENALTY", "-0.15") or -0.15)
CAPITAL_FLOW_LEADER_BONUS_MAX = float(os.getenv("CAPITAL_FLOW_LEADER_BONUS_MAX", "0.05") or 0.05)
CAPITAL_FLOW_COLLAPSE_PENALTY = float(os.getenv("CAPITAL_FLOW_COLLAPSE_PENALTY", "-0.08") or -0.08)
CAPITAL_FLOW_OTHER_TARGET_RATIO = float(os.getenv("CAPITAL_FLOW_OTHER_TARGET_RATIO", "0.10") or 0.10)
ACCOUNTING_CORRUPTION_MIN_PNL = float(os.getenv("ACCOUNTING_CORRUPTION_MIN_PNL", "5.0") or 5.0)
WALLET_RECON_LOG_DETAIL = os.getenv("WALLET_RECON_LOG_DETAIL", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Wallet consistency layer — monitoring-only equity alignment (no trading impact)
WALLET_CONSISTENCY_ENABLED = os.getenv(
    "WALLET_CONSISTENCY_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
WALLET_DESYNC_ALERT_PCT = float(os.getenv("WALLET_DESYNC_ALERT_PCT", "0.01") or 0.01)
# After bot submits a live sell, ignore zero-exchange-qty manual detection briefly (race safety).
MANUAL_OVERRIDE_GRACE_AFTER_SELL_SEC = float(
    os.getenv("MANUAL_OVERRIDE_GRACE_AFTER_SELL_SEC", "75") or 75
)

# ── CapitalTracker (live baseline alignment) — monitoring only ──────────────
# Startup window where abnormal equity warnings are suppressed while the
# wallet/engine state warms up (paper<->live transitions, exchange migration).
CAPITAL_STARTUP_GRACE_SEC = float(os.getenv("CAPITAL_STARTUP_GRACE_SEC", "180") or 180)

# When TRADING_MODE=live, if persisted CapitalTracker baseline differs from
# exchange equity by more than this threshold, rebase baseline to the current
# exchange equity (unless a recent withdrawal is detected from capital_flow.csv).
CAPITAL_LIVE_BASELINE_REBASE_THRESHOLD_PCT = float(
    os.getenv("CAPITAL_LIVE_BASELINE_REBASE_THRESHOLD_PCT", "0.25") or 0.25
)

# If the last capital flow record is WITHDRAW within this safety window,
# skip live baseline rebase (prevents overwriting a legitimate withdrawal).
CAPITAL_WITHDRAW_REBASE_SAFETY_SEC = float(
    os.getenv("CAPITAL_WITHDRAW_REBASE_SAFETY_SEC", "180") or 180
)
# Min |equity delta| to classify as deposit/withdraw/off-trading move (USDT live).
CAPITAL_FLOW_THRESHOLD_USDT = float(os.getenv("CAPITAL_FLOW_THRESHOLD_USDT", "50") or 50)
# Aggressive exits: shorter poll window so the main loop returns faster (still synchronous).
SELL_POLL_FAST_MAX_SEC = float(os.getenv("SELL_POLL_FAST_MAX_SEC", "28") or 28)
SELL_POLL_FAST_INTERVAL_SEC = float(os.getenv("SELL_POLL_FAST_INTERVAL_SEC", "1.25") or 1.25)
# Trailing: lock stop at least entry + round-trip taker fees when peak profit exceeds floor.
TRAIL_LOCK_BREAKEVEN_FEE_FRAC = float(
    os.getenv("TRAIL_LOCK_BREAKEVEN_FEE_FRAC", str(FEE_ROUND_TRIP_TAKER)) or FEE_ROUND_TRIP_TAKER
)
TRAIL_LOCK_FLOOR_PEAK_FRAC = float(os.getenv("TRAIL_LOCK_FLOOR_PEAK_FRAC", "0.010") or 0.010)
TRAIL_LOCK_TIGHTEN_PEAK_2 = float(os.getenv("TRAIL_LOCK_TIGHTEN_PEAK_2", "0.025") or 0.025)
TRAIL_LOCK_TIGHTEN_PEAK_3 = float(os.getenv("TRAIL_LOCK_TIGHTEN_PEAK_3", "0.040") or 0.040)
# Dashboard / exit-intel: spread gate for "blocked near TP" display (not live order blocking).
EXIT_BLOCKED_SPREAD_FRAC = float(os.getenv("EXIT_BLOCKED_SPREAD_FRAC", "0.0045") or 0.0045)
SLIPPAGE_EXIT_BLOCKED_MAX_MINUTES = float(
    os.getenv("SLIPPAGE_EXIT_BLOCKED_MAX_MINUTES", "22") or 22
)
EXIT_INTEL_SPREAD_WARN_FRAC = float(os.getenv("EXIT_INTEL_SPREAD_WARN_FRAC", "0.0022") or 0.0022)
EXIT_INTEL_SPREAD_DEFER_WARN_FRAC = float(
    os.getenv("EXIT_INTEL_SPREAD_DEFER_WARN_FRAC", "0.0042") or 0.0042
)
# Indodax sell log: spread_pct above this logs decision=BLOCK (order still placed unless gated elsewhere).
SLIPPAGE_GUARD_BLOCK_LOG_SPREAD_PCT = float(
    os.getenv("SLIPPAGE_GUARD_BLOCK_LOG_SPREAD_PCT", "0.85") or 0.85
)
SLIPPAGE_GUARD_SOFT_SPREAD_PCT = float(
    os.getenv("SLIPPAGE_GUARD_SOFT_SPREAD_PCT", "0.35") or 0.35
)
# Hold-quality / capital-efficiency (PQS + exit-intel + trailing distance only; read-only to orders).
HOLD_DECAY_PQS_CAP = float(os.getenv("HOLD_DECAY_PQS_CAP", "0.2") or 0.2)
CHOP_RANGE_FRAC_MAX = float(os.getenv("CHOP_RANGE_FRAC_MAX", "0.024") or 0.024)
CHOP_MODE_CONFIDENCE_MIN = float(os.getenv("CHOP_MODE_CONFIDENCE_MIN", "0.5") or 0.5)
STALE_POSITION_SCORE_THRESH = float(
    os.getenv("STALE_POSITION_SCORE_THRESH", "0.42") or 0.42
)
STALE_PQS_WEIGHT = float(os.getenv("STALE_PQS_WEIGHT", "0.14") or 0.14)
CHOP_PQS_WEIGHT = float(os.getenv("CHOP_PQS_WEIGHT", "0.07") or 0.07)
WEAK_CONT_PQS_WEIGHT = float(os.getenv("WEAK_CONT_PQS_WEIGHT", "0.045") or 0.045)
TIME_TRAIL_MAX_TIGHTEN_FRAC = float(
    os.getenv("TIME_TRAIL_MAX_TIGHTEN_FRAC", "0.16") or 0.16
)
TIME_TRAIL_LOG_MIN_MINUTES = float(
    os.getenv("TIME_TRAIL_LOG_MIN_MINUTES", "180") or 180
)
PQS_TIME_PATIENCE_EXP = float(os.getenv("PQS_TIME_PATIENCE_EXP", "1.2") or 1.2)
ROTATION_WEAK_PQS = float(os.getenv("ROTATION_WEAK_PQS", "0.3") or 0.3)
ROTATION_ALLOW_CONSERVATIVE = float(
    os.getenv("ROTATION_ALLOW_CONSERVATIVE", "0") or 0
)
ML_HQ_SHADOW_INTERVAL_SEC = float(
    os.getenv("ML_HQ_SHADOW_INTERVAL_SEC", "5400") or 5400
)
# ── Predictive market-behavior layer (deterministic; pre-signal + post-signal gates) ──
PREDICTIVE_LAYER_ENABLED = os.getenv("PREDICTIVE_LAYER_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
PREDICTIVE_WEIGHT_SIGNAL = float(os.getenv("PREDICTIVE_WEIGHT_SIGNAL", "0.46") or 0.46)
PREDICTIVE_MIN_COMBINED_CONFIDENCE = float(
    os.getenv("PREDICTIVE_MIN_COMBINED_CONFIDENCE", "0.48") or 0.48
)
PREDICTIVE_MIN_RAW_CONFIDENCE = float(
    os.getenv("PREDICTIVE_MIN_RAW_CONFIDENCE", "0.38") or 0.38
)
PREDICTIVE_HARD_VETO_EXEC_QUALITY = float(
    os.getenv("PREDICTIVE_HARD_VETO_EXEC_QUALITY", "0.14") or 0.14
)
PREDICTIVE_HARD_VETO_TRAP = float(os.getenv("PREDICTIVE_HARD_VETO_TRAP", "0.72") or 0.72)
PREDICTIVE_PRE_SPREAD_FRAC = float(os.getenv("PREDICTIVE_PRE_SPREAD_FRAC", "0.92") or 0.92)
PREDICTIVE_MIN_TP_REACH = float(os.getenv("PREDICTIVE_MIN_TP_REACH", "0.36") or 0.36)
PREDICTIVE_MAX_STAGNATION = float(os.getenv("PREDICTIVE_MAX_STAGNATION", "0.72") or 0.72)
PREDICTIVE_AGGRESSIVE_VETO_ENABLED = os.getenv(
    "PREDICTIVE_AGGRESSIVE_VETO_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
PREDICTIVE_VETO_HIGH_ATR_FRAC = float(
    os.getenv("PREDICTIVE_VETO_HIGH_ATR_FRAC", "0.028") or 0.028
)
PREDICTIVE_VETO_SPREAD_EXP_RISK = float(
    os.getenv("PREDICTIVE_VETO_SPREAD_EXP_RISK", "0.72") or 0.72
)
PREDICTIVE_VETO_WALL_MAX_PCT = float(
    os.getenv("PREDICTIVE_VETO_WALL_MAX_PCT", "0.5") or 0.5
)
PREDICTIVE_VETO_ATR_EXEC_Q_MAX = float(
    os.getenv("PREDICTIVE_VETO_ATR_EXEC_Q_MAX", "0.35") or 0.35
)
MEME_DEFAULT_TRAP_FLOOR = float(os.getenv("MEME_DEFAULT_TRAP_FLOOR", "0.38") or 0.38)
MEME_SPREAD_STRICTNESS_MULT = float(os.getenv("MEME_SPREAD_STRICTNESS_MULT", "0.75") or 0.75)
PREDICTIVE_TRAP_SOFT_THRESHOLD = float(
    os.getenv("PREDICTIVE_TRAP_SOFT_THRESHOLD", "0.45") or 0.45
)
PREDICTIVE_TRAP_HARD_VETO = float(os.getenv("PREDICTIVE_TRAP_HARD_VETO", "0.52") or 0.52)
PREDICTIVE_TRAP_ABSOLUTE_VETO = float(os.getenv("PREDICTIVE_TRAP_ABSOLUTE_VETO", "0.65") or 0.65)
PREDICTIVE_TRAP_SOFT_CONF_MULT = float(
    os.getenv("PREDICTIVE_TRAP_SOFT_CONF_MULT", "0.70") or 0.70
)
PREDICTIVE_LOW_EXEC_Q_THRESHOLD = float(
    os.getenv("PREDICTIVE_LOW_EXEC_Q_THRESHOLD", "0.32") or 0.32
)
PREDICTIVE_LOW_EXEC_Q_MULT = float(os.getenv("PREDICTIVE_LOW_EXEC_Q_MULT", "0.82") or 0.82)
STABLECOIN_HARD_TP_CAP_PCT = float(os.getenv("STABLECOIN_HARD_TP_CAP_PCT", "0.010") or 0.010)
STABLECOIN_MIN_FINAL_SCORE = float(os.getenv("STABLECOIN_MIN_FINAL_SCORE", "0.50") or 0.50)
CONTINUATION_MEME_PENALTY_VETO = float(os.getenv("CONTINUATION_MEME_PENALTY_VETO", "0.10") or 0.10)
_vol_meme = os.getenv("VOLATILE_MEME_BASE_SYMBOLS", "DOGE,XRP,TRX").strip()
VOLATILE_MEME_BASE_SYMBOLS = tuple(x.strip().upper() for x in _vol_meme.split(",") if x.strip())

# ── Directional validation (long-only bot) ─────────────────────────────
DIRECTIONAL_HARD_BLOCK_ENABLED = os.getenv(
    "DIRECTIONAL_HARD_BLOCK_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
DIRECTIONAL_BEARISH_LONG_PENALTY = float(
    os.getenv("DIRECTIONAL_BEARISH_LONG_PENALTY", "0.18") or 0.18
)
DIRECTIONAL_BEARISH_TRAP_BOOST = float(
    os.getenv("DIRECTIONAL_BEARISH_TRAP_BOOST", "0.12") or 0.12
)
DIRECTIONAL_BEARISH_CONT_SUPPRESS = float(
    os.getenv("DIRECTIONAL_BEARISH_CONT_SUPPRESS", "0.15") or 0.15
)
DIRECTIONAL_HARD_BLOCK_ADX = float(os.getenv("DIRECTIONAL_HARD_BLOCK_ADX", "28") or 28)
DIRECTIONAL_ADX_CONT_SUPPRESS = float(os.getenv("DIRECTIONAL_ADX_CONT_SUPPRESS", "24") or 24)
DIRECTIONAL_HIGH_ADX_CONT_SUPPRESS = float(
    os.getenv("DIRECTIONAL_HIGH_ADX_CONT_SUPPRESS", "0.22") or 0.22
)
DIRECTIONAL_BTC_BEARISH_TRAP_BOOST = float(
    os.getenv("DIRECTIONAL_BTC_BEARISH_TRAP_BOOST", "0.08") or 0.08
)
DIRECTIONAL_BTC_BEARISH_PENALTY = float(
    os.getenv("DIRECTIONAL_BTC_BEARISH_PENALTY", "0.10") or 0.10
)

# ── Equity-scaled spread limits ─────────────────────────────────────────
# Equity spread tiers — exchange-aware
# Bybit: thresholds in USDT (paper = 300 USDT, live = varies)
# Indodax: thresholds in IDR
EQUITY_SPREAD_TIER_SMALL_QUOTE = _env_float("EQUITY_SPREAD_TIER_SMALL_QUOTE", "EQUITY_SPREAD_TIER_SMALL_IDR", "200")    # USDT
EQUITY_SPREAD_TIER_MID_QUOTE   = _env_float("EQUITY_SPREAD_TIER_MID_QUOTE", "EQUITY_SPREAD_TIER_MID_IDR", "1000")  # USDT
EQUITY_SPREAD_MAX_SMALL_ACCOUNT = float(
    os.getenv("EQUITY_SPREAD_MAX_SMALL_ACCOUNT", "0.0035") or 0.0035
)
EQUITY_SPREAD_MAX_MID_ACCOUNT = float(
    os.getenv("EQUITY_SPREAD_MAX_MID_ACCOUNT", "0.0045") or 0.0045
)
EQUITY_SPREAD_MIN_FRAC = float(os.getenv("EQUITY_SPREAD_MIN_FRAC", "0.0018") or 0.0018)

# ── Universe quality (scanner) ───────────────────────────────────────────
UNIVERSE_QUALITY_MODE = os.getenv("UNIVERSE_QUALITY_MODE", "aggressive").strip().lower()
UNIVERSE_AUTO_SAFE_BELOW_QUOTE = _env_float("UNIVERSE_AUTO_SAFE_BELOW_QUOTE", "UNIVERSE_AUTO_SAFE_BELOW_IDR", "0")
UNIVERSE_AUTO_BALANCED_BELOW_QUOTE = _env_float("UNIVERSE_AUTO_BALANCED_BELOW_QUOTE", "UNIVERSE_AUTO_BALANCED_BELOW_IDR", "0")

# ── Aggressive discovery / safe selection (scan wide, enter strict) ───────
AGGRESSIVE_DISCOVERY_ENABLED = os.getenv("AGGRESSIVE_DISCOVERY_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SAFE_SELECTION_STRICT_ENTRY = os.getenv("SAFE_SELECTION_STRICT_ENTRY", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
DISCOVERY_WATCHLIST_HEADROOM = int(os.getenv("DISCOVERY_WATCHLIST_HEADROOM", "68") or 68)
DISCOVERY_WATCHLIST_MIN = int(os.getenv("DISCOVERY_WATCHLIST_MIN", "55") or 55)
DISCOVERY_SCANNER_STAGE1_TOP_N = int(os.getenv("DISCOVERY_SCANNER_STAGE1_TOP_N", "160") or 160)
DISCOVERY_SCANNER_STAGE2_MAX_DEEP = int(os.getenv("DISCOVERY_SCANNER_STAGE2_MAX_DEEP", "48") or 48)
DISCOVERY_SCANNER_BATCH_SIZE = int(os.getenv("DISCOVERY_SCANNER_BATCH_SIZE", "440") or 440)
DISCOVERY_SCANNER_MOMENTUM_CARVEOUT_N = int(
    os.getenv("DISCOVERY_SCANNER_MOMENTUM_CARVEOUT_N", "35") or 35
)
DISCOVERY_SCANNER_STAGE2_DEADLINE_S = float(
    os.getenv("DISCOVERY_SCANNER_STAGE2_DEADLINE_S", "42") or 42
)
DISCOVERY_SCANNER_STAGE_MAX_S = float(
    os.getenv("DISCOVERY_SCANNER_STAGE_MAX_S", "75") or 75
)
DISCOVERY_PAIR_REFRESH_CYCLES = int(os.getenv("DISCOVERY_PAIR_REFRESH_CYCLES", "20") or 20)
DISCOVERY_WATCHLIST_PAD_STAGE1 = os.getenv("DISCOVERY_WATCHLIST_PAD_STAGE1", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Keep screening active while entry slots remain (even near soft ceiling).
LIVE_MASSIVE_SCREENING_ALWAYS = os.getenv("LIVE_MASSIVE_SCREENING_ALWAYS", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SAFE_DISCOVERY_MIN_VOLUME_QUOTE = _env_float(
    "SAFE_DISCOVERY_MIN_VOLUME_QUOTE", "SAFE_DISCOVERY_MIN_VOLUME_IDR", "50000"
)
SAFE_DISCOVERY_MAX_SPREAD_PCT = float(
    os.getenv("SAFE_DISCOVERY_MAX_SPREAD_PCT", "0.004") or 0.004
)

# ── Adaptive risk compression (streak + peak drawdown); operational only ──
COMPRESS_DD_FRAC_MODERATE = float(os.getenv("COMPRESS_DD_FRAC_MODERATE", "0.15") or 0.15)
COMPRESS_DD_FRAC_SEVERE = float(os.getenv("COMPRESS_DD_FRAC_SEVERE", "0.25") or 0.25)
COMPRESS_DD_MAX_POSITIONS_MODERATE = int(
    os.getenv("COMPRESS_DD_MAX_POSITIONS_MODERATE", "5") or 5
)
COMPRESS_DD_MAX_POSITIONS_SEVERE = int(
    os.getenv("COMPRESS_DD_MAX_POSITIONS_SEVERE", "3") or 3
)
COMPRESS_DD_TQ_DELTA_MODERATE = float(
    os.getenv("COMPRESS_DD_TQ_DELTA_MODERATE", "0.03") or 0.03
)
COMPRESS_DD_TQ_DELTA_SEVERE = float(
    os.getenv("COMPRESS_DD_TQ_DELTA_SEVERE", "0.06") or 0.06
)
COMPRESS_TARGET_STREAK2 = int(os.getenv("COMPRESS_TARGET_STREAK2", "2") or 2)
COMPRESS_TARGET_STREAK4 = int(os.getenv("COMPRESS_TARGET_STREAK4", "4") or 4)
COMPRESS_TARGET_DELTA_SOFT = int(os.getenv("COMPRESS_TARGET_DELTA_SOFT", "1") or 1)
COMPRESS_TARGET_DELTA_STRONG = int(os.getenv("COMPRESS_TARGET_DELTA_STRONG", "2") or 2)
COMPRESS_DD_FRAC_SOFT = float(os.getenv("COMPRESS_DD_FRAC_SOFT", "0.05") or 0.05)
COMPRESS_DD_FRAC_HARD = float(os.getenv("COMPRESS_DD_FRAC_HARD", "0.08") or 0.08)
COMPRESS_TARGET_DD_STEP = int(os.getenv("COMPRESS_TARGET_DD_STEP", "1") or 1)
COMPRESS_TARGET_MIN_FLOOR = int(os.getenv("COMPRESS_TARGET_MIN_FLOOR", "1") or 1)
COMPRESS_SOFT_STREAK_MIN = int(os.getenv("COMPRESS_SOFT_STREAK_MIN", "2") or 2)
COMPRESS_SOFT_LIMIT_DELTA = int(os.getenv("COMPRESS_SOFT_LIMIT_DELTA", "1") or 1)
SIZE_MULT_STREAK2 = int(os.getenv("SIZE_MULT_STREAK2", "2") or 2)
SIZE_MULT_STREAK4 = int(os.getenv("SIZE_MULT_STREAK4", "4") or 4)
SIZE_MULT_STREAK2_VALUE = float(os.getenv("SIZE_MULT_STREAK2_VALUE", "0.72") or 0.72)
SIZE_MULT_STREAK4_VALUE = float(os.getenv("SIZE_MULT_STREAK4_VALUE", "0.52") or 0.52)
SIZE_MULT_DD_SOFT = float(os.getenv("SIZE_MULT_DD_SOFT", "0.05") or 0.05)
SIZE_MULT_DD_HARD = float(os.getenv("SIZE_MULT_DD_HARD", "0.08") or 0.08)
SIZE_MULT_DD_SOFT_VALUE = float(os.getenv("SIZE_MULT_DD_SOFT_VALUE", "0.80") or 0.80)
SIZE_MULT_DD_HARD_VALUE = float(os.getenv("SIZE_MULT_DD_HARD_VALUE", "0.65") or 0.65)
SIZE_MULT_FLOOR = float(os.getenv("SIZE_MULT_FLOOR", "0.45") or 0.45)
SIZE_MULT_CAP = float(os.getenv("SIZE_MULT_CAP", "1.0") or 1.0)
ADAPTIVE_COMPRESSION_ENTRY_CAP_ENABLED = os.getenv(
    "ADAPTIVE_COMPRESSION_ENTRY_CAP_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")

# ── Trade quality floor (live); stricter when many concurrent positions ──
TRADE_QUALITY_MIN_FINAL_SCORE = float(
    os.getenv("TRADE_QUALITY_MIN_FINAL_SCORE", "0.76") or 0.76
)
TRADE_QUALITY_CROWDED_POSITIONS_GT = int(
    os.getenv("TRADE_QUALITY_CROWDED_POSITIONS_GT", "3") or 3
)
TRADE_QUALITY_MIN_FINAL_SCORE_CROWDED = float(
    os.getenv("TRADE_QUALITY_MIN_FINAL_SCORE_CROWDED", "0.82") or 0.82
)

# ── Continuation exhaustion (pre-signal, OHLCV-only) ──
CONTINUATION_EXHAUSTION_ENABLED = os.getenv(
    "CONTINUATION_EXHAUSTION_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
CONTINUATION_VWAP_BARS_MIN = int(os.getenv("CONTINUATION_VWAP_BARS_MIN", "48") or 48)
CONTINUATION_ATR_BODY_BLOCK = float(os.getenv("CONTINUATION_ATR_BODY_BLOCK", "1.5") or 1.5)
CONTINUATION_VWAP_DIST_BLOCK_ATR = float(
    os.getenv("CONTINUATION_VWAP_DIST_BLOCK_ATR", "2.0") or 2.0
)
CONTINUATION_IMPULSE_BLOCK_ATR = float(
    os.getenv("CONTINUATION_IMPULSE_BLOCK_ATR", "3.0") or 3.0
)
CONTINUATION_EMA_DIST_BLOCK_ATR = float(
    os.getenv("CONTINUATION_EMA_DIST_BLOCK_ATR", "2.2") or 2.2
)
CONTINUATION_EMA_DIST_PENALTY_ATR = float(
    os.getenv("CONTINUATION_EMA_DIST_PENALTY_ATR", "1.6") or 1.6
)
CONTINUATION_EXPANSION_RATIO_BLOCK = float(
    os.getenv("CONTINUATION_EXPANSION_RATIO_BLOCK", "1.85") or 1.85
)
CONTINUATION_ATR_SPIKE_BLOCK = float(
    os.getenv("CONTINUATION_ATR_SPIKE_BLOCK", "1.65") or 1.65
)
CONTINUATION_VERTICAL_BLOCK = os.getenv(
    "CONTINUATION_VERTICAL_BLOCK", "0"
).strip().lower() in ("1", "true", "yes", "on")
CONTINUATION_ATR_BODY_PENALTY = float(
    os.getenv("CONTINUATION_ATR_BODY_PENALTY", "1.2") or 1.2
)
CONTINUATION_VWAP_DIST_PENALTY_ATR = float(
    os.getenv("CONTINUATION_VWAP_DIST_PENALTY_ATR", "1.5") or 1.5
)
CONTINUATION_EXHAUSTION_SCORE_PENALTY = float(
    os.getenv("CONTINUATION_EXHAUSTION_SCORE_PENALTY", "0.12") or 0.12
)

# ── Momentum Continuation Engine (MCE) — healthy momentum vs euphoric blowoff ──
MCE_ENABLED = os.getenv("MCE_ENABLED", "1").strip().lower() in ("1", "true", "yes", "on")
MCE_GOVERNANCE_ENABLED = os.getenv("MCE_GOVERNANCE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
MCE_MIN_RV_SCORE = float(os.getenv("MCE_MIN_RV_SCORE", "1.35") or 1.35)
MCE_LIVE_RV_RELAX_MULT = float(os.getenv("MCE_LIVE_RV_RELAX_MULT", "0.72") or 0.72)
MCE_LIVE_RV_TREND_BYPASS = float(os.getenv("MCE_LIVE_RV_TREND_BYPASS", "0.55") or 0.55)
MCE_LIVE_RV_LIQ_BYPASS = float(os.getenv("MCE_LIVE_RV_LIQ_BYPASS", "0.50") or 0.50)
MCE_LIVE_RV_EXEC_BYPASS = float(os.getenv("MCE_LIVE_RV_EXEC_BYPASS", "0.55") or 0.55)
MCE_MIN_CONTINUATION_SCORE = float(os.getenv("MCE_MIN_CONTINUATION_SCORE", "0.42") or 0.42)
# Live continuation gate (shadow uses SHADOW_CONTINUATION_THRESHOLD below)
LIVE_CONTINUATION_THRESHOLD = float(
    os.getenv("LIVE_CONTINUATION_THRESHOLD", "0.42") or 0.42
)
MCE_OVEREXTENDED_SOFT_ALLOW_ENABLED = os.getenv(
    "MCE_OVEREXTENDED_SOFT_ALLOW_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
MCE_OVEREXTENDED_SOFT_MIN_CONT = float(
    os.getenv("MCE_OVEREXTENDED_SOFT_MIN_CONT", "0.38") or 0.38
)
MCE_MIN_EXPANSION_QUALITY = float(os.getenv("MCE_MIN_EXPANSION_QUALITY", "0.40") or 0.40)
MCE_MAX_EUPHORIA_FOR_ALLOW = float(os.getenv("MCE_MAX_EUPHORIA_FOR_ALLOW", "0.58") or 0.58)
MCE_MAX_TRAP_FOR_ALLOW = float(os.getenv("MCE_MAX_TRAP_FOR_ALLOW", "0.55") or 0.55)
MCE_RV_PARTIAL_BAR_FRAC = float(os.getenv("MCE_RV_PARTIAL_BAR_FRAC", "0.42") or 0.42)
MCE_EXPANSION_PENALTY_MULT = float(os.getenv("MCE_EXPANSION_PENALTY_MULT", "0.12") or 0.12)
MCE_LOG_RV_DIAGNOSTICS = os.getenv("MCE_LOG_RV_DIAGNOSTICS", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
MCE_LOG_BREAKDOWN = os.getenv("MCE_LOG_BREAKDOWN", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
CONTINUATION_EXPANSION_PENALTY_MULT = float(
    os.getenv("CONTINUATION_EXPANSION_PENALTY_MULT", "0.12") or 0.12
)
CONTINUATION_EXPANSION_TRAP_MAX = float(
    os.getenv("CONTINUATION_EXPANSION_TRAP_MAX", "0.48") or 0.48
)
CONTINUATION_EXPANSION_EXEC_Q_MIN = float(
    os.getenv("CONTINUATION_EXPANSION_EXEC_Q_MIN", "0.62") or 0.62
)
SPREAD_RELIEF_TRAP_MAX = float(os.getenv("SPREAD_RELIEF_TRAP_MAX", "0.48") or 0.48)
SPREAD_RELIEF_CONF_MIN = float(os.getenv("SPREAD_RELIEF_CONF_MIN", "0.62") or 0.62)
SPREAD_RELIEF_EXEC_Q_MIN = float(os.getenv("SPREAD_RELIEF_EXEC_Q_MIN", "0.62") or 0.62)
BTC_BEARISH_SCORE_STRONG_TREND = float(
    os.getenv("BTC_BEARISH_SCORE_STRONG_TREND", "0.42") or 0.42
)
BTC_BEARISH_SCORE_DEFAULT = float(os.getenv("BTC_BEARISH_SCORE_DEFAULT", "0.32") or 0.32)
BLOCKED_CONTINUATION_TRACKING_ENABLED = os.getenv(
    "BLOCKED_CONTINUATION_TRACKING_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
BLOCKED_CONT_TP_PCT = float(os.getenv("BLOCKED_CONT_TP_PCT", "1.1") or 1.1)
BLOCKED_CONT_FAIL_PCT = float(os.getenv("BLOCKED_CONT_FAIL_PCT", "0.85") or 0.85)
BLOCKED_CONT_REVERSE_PCT = float(os.getenv("BLOCKED_CONT_REVERSE_PCT", "1.0") or 1.0)

# ── Trading intelligence architecture (selectivity layer) ──
TRADING_INTELLIGENCE_ENABLED = os.getenv("TRADING_INTELLIGENCE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
TRADE_QUALITY_MEMORY_ENABLED = os.getenv("TRADE_QUALITY_MEMORY_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Win lessons — every live/shadow win stored with attributed drivers for cross-pair learning
WIN_LESSON_ENABLED = os.getenv("WIN_LESSON_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
WIN_LESSON_MIN_PATTERN_SAMPLES = int(os.getenv("WIN_LESSON_MIN_PATTERN_SAMPLES", "3") or 3)
WIN_LESSON_MAX_SCORE_ADJ = float(os.getenv("WIN_LESSON_MAX_SCORE_ADJ", "0.05") or 0.05)
WIN_LESSON_MAX_JSONL_LINES = int(os.getenv("WIN_LESSON_MAX_JSONL_LINES", "5000") or 5000)
# Lose lessons — avoid repeating the same pitfalls across pairs (live + shadow)
LOSE_LESSON_ENABLED = os.getenv("LOSE_LESSON_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
LOSE_LESSON_MIN_PATTERN_SAMPLES = int(os.getenv("LOSE_LESSON_MIN_PATTERN_SAMPLES", "3") or 3)
LOSE_LESSON_MAX_PENALTY_ADJ = float(os.getenv("LOSE_LESSON_MAX_PENALTY_ADJ", "0.07") or 0.07)
LOSE_LESSON_MAX_JSONL_LINES = int(os.getenv("LOSE_LESSON_MAX_JSONL_LINES", "5000") or 5000)
TRADE_QUALITY_DECAY_HALF_LIFE_DAYS = float(
    os.getenv("TRADE_QUALITY_DECAY_HALF_LIFE_DAYS", "21") or 21
)
ADAPTIVE_VETO_ENABLED = os.getenv("ADAPTIVE_VETO_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
ADAPTIVE_VETO_HARD_BLOCK_MIN = float(os.getenv("ADAPTIVE_VETO_HARD_BLOCK_MIN", "0.86") or 0.86)
ADAPTIVE_VETO_PENALIZE_MIN = float(os.getenv("ADAPTIVE_VETO_PENALIZE_MIN", "0.52") or 0.52)
ADAPTIVE_VETO_MAX_PENALTY = float(os.getenv("ADAPTIVE_VETO_MAX_PENALTY", "0.14") or 0.14)
VETO_WEIGHT_EUPHORIA = float(os.getenv("VETO_WEIGHT_EUPHORIA", "0.30") or 0.30)
VETO_WEIGHT_TRAP = float(os.getenv("VETO_WEIGHT_TRAP", "0.32") or 0.32)
VETO_WEIGHT_MARKET = float(os.getenv("VETO_WEIGHT_MARKET", "0.23") or 0.23)
VETO_WEIGHT_CONTEXT = float(os.getenv("VETO_WEIGHT_CONTEXT", "0.15") or 0.15)
VETO_CONTINUATION_RELIEF = float(os.getenv("VETO_CONTINUATION_RELIEF", "0.18") or 0.18)
OPPORTUNITY_SCANNER_ENABLED = os.getenv("OPPORTUNITY_SCANNER_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
OPPORTUNITY_SCANNER_LOG = os.getenv("OPPORTUNITY_SCANNER_LOG", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)

# ── V4 Event-Driven Candidate Discovery ─────────────────────────────────────
EVENT_ENGINE_ENABLED = os.getenv("EVENT_ENGINE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
EVENT_ENGINE_SHADOW_MODE = os.getenv("EVENT_ENGINE_SHADOW_MODE", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
EVENT_ENGINE_ACTIVE_SCREEN = os.getenv("EVENT_ENGINE_ACTIVE_SCREEN", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
EVENT_ENGINE_LOG = os.getenv("EVENT_ENGINE_LOG", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
EVENT_PRIORITY_QUEUE_MAX = int(os.getenv("EVENT_PRIORITY_QUEUE_MAX", "200") or 200)
EVENT_WATCHER_MAX_PAIRS = int(os.getenv("EVENT_WATCHER_MAX_PAIRS", "82") or 82)
EVENT_WATCHER_KLINE_TF = os.getenv("EVENT_WATCHER_KLINE_TF", "5m").strip() or "5m"
EVENT_FAST_FILTER_MAX_CANDIDATES = int(os.getenv("EVENT_FAST_FILTER_MAX_CANDIDATES", "5") or 5)
EVENT_FAST_FILTER_MIN_STRENGTH = float(os.getenv("EVENT_FAST_FILTER_MIN_STRENGTH", "0.55") or 0.55)
EVENT_MIN_VOLUME_SPIKE_RATIO = float(os.getenv("EVENT_MIN_VOLUME_SPIKE_RATIO", "2.2") or 2.2)
EVENT_TICKER_SURGE_MIN_PCT = float(os.getenv("EVENT_TICKER_SURGE_MIN_PCT", "1.2") or 1.2)
# Phase 1=shadow watchers, 2=exclusive event screen, 3=AI gate, 4=full event-driven (no bulk stage2 timer)
EVENT_ENGINE_PHASE = int(os.getenv("EVENT_ENGINE_PHASE", "4") or 4)
EVENT_AI_GATE_ENABLED = os.getenv("EVENT_AI_GATE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
EVENT_AI_BUY_MIN_SCORE = float(os.getenv("EVENT_AI_BUY_MIN_SCORE", "0.62") or 0.62)
EVENT_AI_WAIT_MIN_SCORE = float(os.getenv("EVENT_AI_WAIT_MIN_SCORE", "0.48") or 0.48)
EVENT_UNIVERSE_REFRESH_CYCLES = int(os.getenv("EVENT_UNIVERSE_REFRESH_CYCLES", "60") or 60)
EVENT_FULL_SCAN_EVERY_N_CYCLES = int(os.getenv("EVENT_FULL_SCAN_EVERY_N_CYCLES", "0") or 0)
EVENT_ON_DEMAND_DEEP_DEADLINE_S = float(os.getenv("EVENT_ON_DEMAND_DEEP_DEADLINE_S", "8") or 8)
EVENT_EMPTY_QUEUE_PROBE_N = int(os.getenv("EVENT_EMPTY_QUEUE_PROBE_N", "3") or 3)

TRENDING_COIN_ENABLED = os.getenv("TRENDING_COIN_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
TRENDING_PRIORITY_BOOST = float(os.getenv("TRENDING_PRIORITY_BOOST", "1.15") or 1.15)
TRENDING_MAX_BOOST = float(os.getenv("TRENDING_MAX_BOOST", "1.30") or 1.30)
TRENDING_BOOST_DECAY_MINUTES = float(os.getenv("TRENDING_BOOST_DECAY_MINUTES", "30") or 30)
TRENDING_REQUIRE_LIQUIDITY_CONFIRMATION = os.getenv(
    "TRENDING_REQUIRE_LIQUIDITY_CONFIRMATION", "1"
).strip().lower() in ("1", "true", "yes", "on")
TRENDING_REQUIRE_SPREAD_VALIDATION = os.getenv(
    "TRENDING_REQUIRE_SPREAD_VALIDATION", "1"
).strip().lower() in ("1", "true", "yes", "on")
TRENDING_REQUIRE_VOLUME_ACCELERATION = os.getenv(
    "TRENDING_REQUIRE_VOLUME_ACCELERATION", "1"
).strip().lower() in ("1", "true", "yes", "on")
TRENDING_MIN_LIQUIDITY_ACCELERATION = float(
    os.getenv("TRENDING_MIN_LIQUIDITY_ACCELERATION", "0.75") or 0.75
)
TRENDING_MAX_SPREAD_PCT = float(os.getenv("TRENDING_MAX_SPREAD_PCT", "0.015") or 0.015)
TRENDING_MAX_VOLATILITY_PCT = float(os.getenv("TRENDING_MAX_VOLATILITY_PCT", "0.06") or 0.06)
CONFIDENCE_CALIBRATION_ENABLED = os.getenv(
    "CONFIDENCE_CALIBRATION_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
POST_ANALYTICS_BACKGROUND = os.getenv("POST_ANALYTICS_BACKGROUND", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Live exchange truth reconciliation (startup / shutdown / drift)
LIVE_EXCHANGE_RECONCILIATION_ENABLED = os.getenv(
    "LIVE_EXCHANGE_RECONCILIATION_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
LIVE_EXCHANGE_AS_SOURCE_OF_TRUTH = os.getenv(
    "LIVE_EXCHANGE_AS_SOURCE_OF_TRUTH", "1"
).strip().lower() in ("1", "true", "yes", "on")
LIVE_STARTUP_RECONCILE_BLOCK = os.getenv("LIVE_STARTUP_RECONCILE_BLOCK", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
LIVE_SHUTDOWN_RECONCILE_GUARD = os.getenv("LIVE_SHUTDOWN_RECONCILE_GUARD", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
LIVE_RECONCILE_EVERY_N_CYCLES = int(os.getenv("LIVE_RECONCILE_EVERY_N_CYCLES", "25") or 25)
# Reuse one balance+price snapshot per main-loop cycle (pre-monitor, fast reconcile, persist).
LIVE_CYCLE_EXCHANGE_CACHE_ENABLED = os.getenv(
    "LIVE_CYCLE_EXCHANGE_CACHE_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
LIVE_DRIFT_BLOCK_SEC = float(os.getenv("LIVE_DRIFT_BLOCK_SEC", "30") or 30)

POST_ANALYTICS_INCREMENTAL = os.getenv("POST_ANALYTICS_INCREMENTAL", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
POST_ANALYTICS_WATERMARK_KEY_CAP = int(os.getenv("POST_ANALYTICS_WATERMARK_KEY_CAP", "5000") or 5000)
POST_ANALYTICS_DUP_LOG_WINDOW_S = float(os.getenv("POST_ANALYTICS_DUP_LOG_WINDOW_S", "60") or 60)
POST_ANALYTICS_OVERTRADE_DAILY = int(os.getenv("POST_ANALYTICS_OVERTRADE_DAILY", "12") or 12)

# Expectancy survival floor — prevent collapse on small samples
MIN_EXPECTANCY_SAMPLES = int(os.getenv("MIN_EXPECTANCY_SAMPLES", "30") or 30)
EXPECTANCY_LOW_SAMPLE_PENALTY_SCALE = float(os.getenv("EXPECTANCY_LOW_SAMPLE_PENALTY_SCALE", "0.30") or 0.30)
EXPECTANCY_LOW_SAMPLE_FLOOR = float(os.getenv("EXPECTANCY_LOW_SAMPLE_FLOOR", "0.15") or 0.15)
EXPECTANCY_NORMAL_FLOOR = float(os.getenv("EXPECTANCY_NORMAL_FLOOR", "0.05") or 0.05)
EXPECTANCY_PRIOR_EXPECTANCY = float(os.getenv("EXPECTANCY_PRIOR_EXPECTANCY", "0.25") or 0.25)
EXPECTANCY_PRIOR_WEIGHT = float(os.getenv("EXPECTANCY_PRIOR_WEIGHT", "30") or 30)
EXPECTANCY_LOW_CONF_MIN_SAMPLES = int(os.getenv("EXPECTANCY_LOW_CONF_MIN_SAMPLES", "50") or 50)
EXPECTANCY_MIN_FLOOR = float(os.getenv("EXPECTANCY_MIN_FLOOR", "0.10") or 0.10)
ADAPTIVE_FEEDBACK_ENABLED = os.getenv("ADAPTIVE_FEEDBACK_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
ADAPTIVE_FEEDBACK_WINDOW = int(os.getenv("ADAPTIVE_FEEDBACK_WINDOW", "80") or 80)
PORTFOLIO_STRESS_SIZE_MULT = float(os.getenv("PORTFOLIO_STRESS_SIZE_MULT", "0.75") or 0.75)

# ── Unified decision pipeline (hierarchical, single final_edge_score) ──
DECISION_PIPELINE_ENABLED = os.getenv("DECISION_PIPELINE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
DECISION_TRACE_PERSIST = os.getenv("DECISION_TRACE_PERSIST", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
EDGE_GRADE_ELITE = float(os.getenv("EDGE_GRADE_ELITE", "0.82") or 0.82)
EDGE_GRADE_STRONG = float(os.getenv("EDGE_GRADE_STRONG", "0.70") or 0.70)
EDGE_GRADE_MODERATE = float(os.getenv("EDGE_GRADE_MODERATE", "0.58") or 0.58)
EDGE_GRADE_ACCEPTABLE = float(os.getenv("EDGE_GRADE_ACCEPTABLE", "0.58") or 0.58)
EDGE_GRADE_SPECULATIVE = float(os.getenv("EDGE_GRADE_SPECULATIVE", "0.45") or 0.45)
EDGE_REQUIRED_BASE = float(os.getenv("EDGE_REQUIRED_BASE", "0.45") or 0.45)
EDGE_REQUIRED_BEARISH_DELTA = float(os.getenv("EDGE_REQUIRED_BEARISH_DELTA", "0.06") or 0.06)
EDGE_REQUIRED_TREND_DELTA = float(os.getenv("EDGE_REQUIRED_TREND_DELTA", "-0.04") or -0.04)
EDGE_REQUIRED_VOLATILE_DELTA = float(os.getenv("EDGE_REQUIRED_VOLATILE_DELTA", "0.06") or 0.06)
EDGE_REQUIRED_MIN = float(os.getenv("EDGE_REQUIRED_MIN", "0.42") or 0.42)
EDGE_REQUIRED_MAX = float(os.getenv("EDGE_REQUIRED_MAX", "0.65") or 0.65)
EDGE_SIZE_MULT_ELITE = float(os.getenv("EDGE_SIZE_MULT_ELITE", "1.50") or 1.50)
EDGE_SIZE_MULT_STRONG = float(os.getenv("EDGE_SIZE_MULT_STRONG", "1.00") or 1.00)
EDGE_SIZE_MULT_MODERATE = float(os.getenv("EDGE_SIZE_MULT_MODERATE", "0.70") or 0.70)
EDGE_SIZE_MULT_SPECULATIVE = float(os.getenv("EDGE_SIZE_MULT_SPECULATIVE", "0.35") or 0.35)
EDGE_SIZE_MULT_CAP = float(os.getenv("EDGE_SIZE_MULT_CAP", "1.55") or 1.55)
# Live commit grade ladder (conviction_sizing.apply_grade_position_sizing)
GRADE_POSITION_SIZING_ENABLED = os.getenv("GRADE_POSITION_SIZING_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SIZE_GRADE_A_MULT = float(os.getenv("SIZE_GRADE_A_MULT", "1.0") or 1.0)
SIZE_GRADE_B_MULT = float(os.getenv("SIZE_GRADE_B_MULT", "0.5") or 0.5)
SIZE_GRADE_C_MULT = float(os.getenv("SIZE_GRADE_C_MULT", "0.25") or 0.25)
# Structure penalty system (soft degradation, not hard edge collapse)
STRUCTURE_PENALTY_OVEREXTENDED = float(os.getenv("STRUCTURE_PENALTY_OVEREXTENDED", "0.15") or 0.15)
STRUCTURE_PENALTY_EUPHORIC = float(os.getenv("STRUCTURE_PENALTY_EUPHORIC", "0.18") or 0.18)
STRUCTURE_PENALTY_VERTICAL = float(os.getenv("STRUCTURE_PENALTY_VERTICAL", "0.12") or 0.12)
STRUCTURE_PENALTY_CEX_HARD = float(os.getenv("STRUCTURE_PENALTY_CEX_HARD", "0.20") or 0.20)
STRUCTURE_THIN_SPREAD_FRAC = float(os.getenv("STRUCTURE_THIN_SPREAD_FRAC", "0.008") or 0.008)
STRUCTURE_CATASTROPHIC_TRAP = float(os.getenv("STRUCTURE_CATASTROPHIC_TRAP", "0.85") or 0.85)
RV_PENALTY_MAJOR_MULT = float(os.getenv("RV_PENALTY_MAJOR_MULT", "0.35") or 0.35)
RV_PENALTY_TREND_MULT = float(os.getenv("RV_PENALTY_TREND_MULT", "0.55") or 0.55)
EXPANSION_BLOWOFF_PENALTY_MULT = float(os.getenv("EXPANSION_BLOWOFF_PENALTY_MULT", "0.18") or 0.18)
EXPANSION_BLOWOFF_EDGE_PENALTY = float(os.getenv("EXPANSION_BLOWOFF_EDGE_PENALTY", "0.08") or 0.08)
HEALTHY_EXPANSION_EDGE_BOOST = float(os.getenv("HEALTHY_EXPANSION_EDGE_BOOST", "0.04") or 0.04)
# Meme trap: hard veto only under compound stress
MEME_TRAP_HARD_VETO_ABOVE = float(os.getenv("MEME_TRAP_HARD_VETO_ABOVE", "0.70") or 0.70)
MEME_TRAP_HARD_EXEC_Q_MAX = float(os.getenv("MEME_TRAP_HARD_EXEC_Q_MAX", "0.45") or 0.45)
MEME_TRAP_SPREAD_RISK_MIN = float(os.getenv("MEME_TRAP_SPREAD_RISK_MIN", "0.65") or 0.65)
# Confidence floor (predictive must retain influence)
CONFIDENCE_FLOOR_PRED_MIN = float(os.getenv("CONFIDENCE_FLOOR_PRED_MIN", "0.70") or 0.70)
CONFIDENCE_FLOOR_VALUE_HIGH = float(os.getenv("CONFIDENCE_FLOOR_VALUE_HIGH", "0.35") or 0.35)
CONFIDENCE_FLOOR_PRED_MID = float(os.getenv("CONFIDENCE_FLOOR_PRED_MID", "0.55") or 0.55)
CONFIDENCE_FLOOR_VALUE_MID = float(os.getenv("CONFIDENCE_FLOOR_VALUE_MID", "0.28") or 0.28)
CONFIDENCE_CATASTROPHIC_TRAP = float(os.getenv("CONFIDENCE_CATASTROPHIC_TRAP", "0.85") or 0.85)
CONFIDENCE_CATASTROPHIC_SPREAD = float(os.getenv("CONFIDENCE_CATASTROPHIC_SPREAD", "1.2") or 1.2)
MISSED_EDGE_TRACKING_ENABLED = os.getenv("MISSED_EDGE_TRACKING_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
MISSED_EDGE_RALLY_PCT = float(os.getenv("MISSED_EDGE_RALLY_PCT", "4.0") or 4.0)
PREDICTIVE_TRAP_HARD_VETO_MIN = float(os.getenv("PREDICTIVE_TRAP_HARD_VETO_MIN", "0.70") or 0.70)
PREDICTIVE_TRAP_EDGE_PENALTY_MULT = float(os.getenv("PREDICTIVE_TRAP_EDGE_PENALTY_MULT", "0.35") or 0.35)
CALIBRATION_MIN_BIN_SAMPLES = int(os.getenv("CALIBRATION_MIN_BIN_SAMPLES", "8") or 8)
CALIBRATION_COLD_START_RAW_BLEND = float(
    os.getenv("CALIBRATION_COLD_START_RAW_BLEND", "0.72") or 0.72
)
CALIBRATION_MAX_UNCERTAINTY_DECAY = float(
    os.getenv("CALIBRATION_MAX_UNCERTAINTY_DECAY", "0.22") or 0.22
)
CALIBRATION_CONFIDENCE_FLOOR_MULT = float(
    os.getenv("CALIBRATION_CONFIDENCE_FLOOR_MULT", "0.62") or 0.62
)
MARKET_BEARISH_RISK_MULT = float(os.getenv("MARKET_BEARISH_RISK_MULT", "0.92") or 0.92)

# ── Consensus architecture (specialist + fusion + ranking) ──
CONSENSUS_MODE_ENABLED = os.getenv("CONSENSUS_MODE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
CONSENSUS_RANKING_ENABLED = os.getenv("CONSENSUS_RANKING_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
CONSENSUS_W_REGIME = float(os.getenv("CONSENSUS_W_REGIME", "0.20") or 0.20)
CONSENSUS_W_MCE = float(os.getenv("CONSENSUS_W_MCE", "0.25") or 0.25)
CONSENSUS_W_PREDICTIVE = float(os.getenv("CONSENSUS_W_PREDICTIVE", "0.15") or 0.15)
CONSENSUS_W_MEMORY = float(os.getenv("CONSENSUS_W_MEMORY", "0.15") or 0.15)
CONSENSUS_W_LIQUIDITY = float(os.getenv("CONSENSUS_W_LIQUIDITY", "0.15") or 0.15)
CONSENSUS_W_BTC = float(os.getenv("CONSENSUS_W_BTC", "0.10") or 0.10)
CONSENSUS_MIN_SCORE = float(os.getenv("CONSENSUS_MIN_SCORE", "55.0") or 55.0)
CONSENSUS_TOP_N_PER_CYCLE = int(os.getenv("CONSENSUS_TOP_N_PER_CYCLE", "4") or 4)
CONSENSUS_TOP_N_MAX = int(os.getenv("CONSENSUS_TOP_N_MAX", "5") or 5)
CONSENSUS_TOP_N_FLOOR = int(os.getenv("CONSENSUS_TOP_N_FLOOR", "2") or 2)
CONSENSUS_TOP_N_ADAPTIVE_ENABLED = os.getenv(
    "CONSENSUS_TOP_N_ADAPTIVE_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
# Boost slots when book is healthy (applied after stress reduce, before floor/cap).
CONSENSUS_TOP_N_BOOST_NORMAL = int(os.getenv("CONSENSUS_TOP_N_BOOST_NORMAL", "1") or 1)
CONSENSUS_TOP_N_BOOST_WR = float(os.getenv("CONSENSUS_TOP_N_BOOST_WR", "0.48") or 0.48)
CONSENSUS_TOP_N_BOOST_LOW_STREAK = int(
    os.getenv("CONSENSUS_TOP_N_BOOST_LOW_STREAK", "1") or 1
)
CONSENSUS_TOP_N_BOOST_STREAK_MAX = int(
    os.getenv("CONSENSUS_TOP_N_BOOST_STREAK_MAX", "1") or 1
)
CONSENSUS_TOP_N_BOOST_HEADROOM = int(
    os.getenv("CONSENSUS_TOP_N_BOOST_HEADROOM", "1") or 1
)
CONSENSUS_TOP_N_BOOST_DEPLOY_LT = float(
    os.getenv("CONSENSUS_TOP_N_BOOST_DEPLOY_LT", "0.35") or 0.35
)
CONSENSUS_BYPASS_SIZE_MULT = float(os.getenv("CONSENSUS_BYPASS_SIZE_MULT", "0.45") or 0.45)
CONSENSUS_LIVE_SCORE_BLEND = float(os.getenv("CONSENSUS_LIVE_SCORE_BLEND", "0.12") or 0.12)
CONSENSUS_LIVE_SCORE_OVERRIDE = float(os.getenv("CONSENSUS_LIVE_SCORE_OVERRIDE", "58.0") or 58.0)
CONSENSUS_FALLBACK_ENABLED = os.getenv("CONSENSUS_FALLBACK_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
CONSENSUS_FALLBACK_MIN_SCORE = float(os.getenv("CONSENSUS_FALLBACK_MIN_SCORE", "55.0") or 55.0)
CONSENSUS_FALLBACK_MIN_EXEC_Q = float(os.getenv("CONSENSUS_FALLBACK_MIN_EXEC_Q", "0.22") or 0.22)
# Relaxed RR for consensus continuation only (main MIN_RISK_REWARD stays 2.0).
CONSENSUS_FALLBACK_MIN_RR = float(os.getenv("CONSENSUS_FALLBACK_MIN_RR", "1.35") or 1.35)
CONSENSUS_FALLBACK_MAX_TP_PCT = float(os.getenv("CONSENSUS_FALLBACK_MAX_TP_PCT", "0.12") or 0.12)
# Regime-aware CONSENSUS — prefers TRENDING_VOLATILE.
CONSENSUS_REGIME_GATE_ENABLED = os.getenv("CONSENSUS_REGIME_GATE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
CONSENSUS_PREFERRED_REGIMES = os.getenv("CONSENSUS_PREFERRED_REGIMES", "TRENDING_VOLATILE").strip()
CONSENSUS_RESTRICT_FALLBACK_REGIMES = os.getenv(
    "CONSENSUS_RESTRICT_FALLBACK_REGIMES", "TRENDING,SIDEWAYS"
).strip()
CONSENSUS_PREFERRED_MIN_SCORE = float(os.getenv("CONSENSUS_PREFERRED_MIN_SCORE", "55.0") or 55.0)
CONSENSUS_RESTRICTED_MIN_SCORE_BOOST = float(
    os.getenv("CONSENSUS_RESTRICTED_MIN_SCORE_BOOST", "8.0") or 8.0
)
CONSENSUS_PREFERRED_TOP_N_BONUS = int(os.getenv("CONSENSUS_PREFERRED_TOP_N_BONUS", "1") or 1)
CONSENSUS_ATR_PENALTY_ENABLED = os.getenv("CONSENSUS_ATR_PENALTY_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)

# ── Adaptive probabilistic live execution (MODE A) ──
ADAPTIVE_EXECUTION_ENABLED = os.getenv("ADAPTIVE_EXECUTION_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
BORDERLINE_EXECUTION_MODE = os.getenv("BORDERLINE_EXECUTION_MODE", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
EXEC_CONF_TIER_A = float(os.getenv("EXEC_CONF_TIER_A", "0.75") or 0.75)
EXEC_CONF_TIER_B = float(os.getenv("EXEC_CONF_TIER_B", "0.65") or 0.65)
EXEC_CONF_TIER_C = float(os.getenv("EXEC_CONF_TIER_C", "0.55") or 0.55)
EXEC_CONF_HARD_REJECT = float(os.getenv("EXEC_CONF_HARD_REJECT", "0.48") or 0.48)
EXEC_SIZE_TIER_A = float(os.getenv("EXEC_SIZE_TIER_A", "1.0") or 1.0)
EXEC_SIZE_TIER_A_HIGH = float(os.getenv("EXEC_SIZE_TIER_A_HIGH", "1.0") or 1.0)
EXEC_SIZE_TIER_B = float(os.getenv("EXEC_SIZE_TIER_B", "0.70") or 0.70)
EXEC_SIZE_TIER_C = float(os.getenv("EXEC_SIZE_TIER_C", "0.40") or 0.40)
EXEC_SIZE_MICRO = float(os.getenv("EXEC_SIZE_MICRO", "0.18") or 0.18)
EXEC_SIZE_FLOOR = float(os.getenv("EXEC_SIZE_FLOOR", "0.12") or 0.12)
EXEC_SIZE_CAP = float(os.getenv("EXEC_SIZE_CAP", "1.55") or 1.55)
BTC_SIZE_MULT_BULLISH = float(os.getenv("BTC_SIZE_MULT_BULLISH", "1.0") or 1.0)
BTC_SIZE_MULT_NEUTRAL = float(os.getenv("BTC_SIZE_MULT_NEUTRAL", "0.88") or 0.88)
BTC_SIZE_MULT_BEARISH = float(os.getenv("BTC_SIZE_MULT_BEARISH", "0.62") or 0.62)
BTC_BEARISH_BLOCKS_ENTRIES = os.getenv("BTC_BEARISH_BLOCKS_ENTRIES", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
ADAPTIVE_CONT_SOFT_BAND = float(os.getenv("ADAPTIVE_CONT_SOFT_BAND", "0.12") or 0.12)
BORDERLINE_CONT_BOOST = float(os.getenv("BORDERLINE_CONT_BOOST", "0.06") or 0.06)
BORDERLINE_SIZE_EXTRA_MULT = float(os.getenv("BORDERLINE_SIZE_EXTRA_MULT", "0.85") or 0.85)
ADAPTIVE_TRAP_HARD_REJECT = float(os.getenv("ADAPTIVE_TRAP_HARD_REJECT", "0.72") or 0.72)
ADAPTIVE_LIQ_HARD_REJECT = float(os.getenv("ADAPTIVE_LIQ_HARD_REJECT", "0.22") or 0.22)
ADAPTIVE_EXEC_Q_HARD_REJECT = float(os.getenv("ADAPTIVE_EXEC_Q_HARD_REJECT", "0.25") or 0.25)
ADAPTIVE_BEARISH_LONG_CONF_PENALTY = float(
    os.getenv("ADAPTIVE_BEARISH_LONG_CONF_PENALTY", "0.12") or 0.12
)
ADAPTIVE_BEARISH_EDGE_DELTA = float(os.getenv("ADAPTIVE_BEARISH_EDGE_DELTA", "0.02") or 0.02)
ADAPTIVE_EUPH_PENALTY_SLOPE = float(os.getenv("ADAPTIVE_EUPH_PENALTY_SLOPE", "0.35") or 0.35)
ADAPTIVE_EUPHORIC_STATE_PENALTY = float(os.getenv("ADAPTIVE_EUPHORIC_STATE_PENALTY", "0.18") or 0.18)
ADAPTIVE_COLLAPSING_STATE_PENALTY = float(os.getenv("ADAPTIVE_COLLAPSING_STATE_PENALTY", "0.25") or 0.25)
ADAPTIVE_EXPOSURE_CONF_BYPASS = float(os.getenv("ADAPTIVE_EXPOSURE_CONF_BYPASS", "0.55") or 0.55)

MCE_HARD_TRAP_BLOCK = float(os.getenv("MCE_HARD_TRAP_BLOCK", "0.65") or 0.65)
MCE_MAX_SPREAD_FRAC = float(os.getenv("MCE_MAX_SPREAD_FRAC", "0.012") or 0.012)
MCE_EXHAUSTION_RELIEF_PENALTY = float(
    os.getenv("MCE_EXHAUSTION_RELIEF_PENALTY", "0.05") or 0.05
)
MCE_PENALTY_RELIEF_MULT = float(os.getenv("MCE_PENALTY_RELIEF_MULT", "0.45") or 0.45)
MCE_LOG_EVALUATIONS = os.getenv("MCE_LOG_EVALUATIONS", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)

# ── ML stress: raise floors when predictive rejects cluster ──
PREDICTION_STRESS_LOOKBACK = int(os.getenv("PREDICTION_STRESS_LOOKBACK", "120") or 120)
MIN_ML_PROBABILITY_STRESS_STEP = float(
    os.getenv("MIN_ML_PROBABILITY_STRESS_STEP", "0.045") or 0.045
)
MIN_SCORE_PREDICTION_STRESS_STEP = float(
    os.getenv("MIN_SCORE_PREDICTION_STRESS_STEP", "0.04") or 0.04
)
MIN_SCORE_STREAK_SOFT = float(os.getenv("MIN_SCORE_STREAK_SOFT", "2.0") or 2.0)
MIN_SCORE_STREAK_HARD = float(os.getenv("MIN_SCORE_STREAK_HARD", "4.0") or 4.0)
MIN_SCORE_STREAK_STEP = float(os.getenv("MIN_SCORE_STREAK_STEP", "0.03") or 0.03)
MIN_SCORE_STREAK_STEP2 = float(os.getenv("MIN_SCORE_STREAK_STEP2", "0.04") or 0.04)
ML_MIN_PROB_STREAK_SOFT = float(os.getenv("ML_MIN_PROB_STREAK_SOFT", "2.0") or 2.0)
ML_MIN_PROB_STREAK_HARD = float(os.getenv("ML_MIN_PROB_STREAK_HARD", "4.0") or 4.0)
ML_MIN_PROB_STREAK_STEP = float(os.getenv("ML_MIN_PROB_STREAK_STEP", "0.03") or 0.03)
ML_MIN_PROB_STREAK_STEP2 = float(os.getenv("ML_MIN_PROB_STREAK_STEP2", "0.04") or 0.04)
ML_MIN_PROBABILITY_CAP = float(os.getenv("ML_MIN_PROBABILITY_CAP", "0.72") or 0.72)
ML_WEEKLY_NUMERIC_LOSS_THRESH = float(
    os.getenv("ML_WEEKLY_NUMERIC_LOSS_THRESH", "0.45") or 0.45
)
ENABLE_ML_SQLITE_MIRROR = os.getenv("ENABLE_ML_SQLITE_MIRROR", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
ML_APPEND_LABELED_CSV = os.getenv("ML_APPEND_LABELED_CSV", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
ML_TRADE_LEARNING_JSONL = os.getenv(
    "ML_TRADE_LEARNING_JSONL", "data/ml_trade_learning.jsonl"
)
ML_WEEKLY_SUMMARY_LOG = os.getenv("ML_WEEKLY_SUMMARY_LOG", "data/ml_weekly_learning_summary.log")
SAFE_MODE = os.getenv("SAFE_MODE", "").strip().lower() in ("1", "true", "yes", "on")

# ══════════════════════════════════════════════════════
# HTTP / API CLIENT
# ══════════════════════════════════════════════════════
API_TIMEOUT            = 6   # was 10 — faster fail on hung connections
API_CONNECT_TIMEOUT_SEC = 4   # was 5
API_READ_TIMEOUT_SEC    = 6   # was 10
API_RETRY_COUNT         = 2   # was 3
API_RETRY_BACKOFF       = 1.0
API_RETRY_ATTEMPTS      = 2   # was 3 — reduce max cumulative wait per endpoint
API_DELAY               = 0.2

API_THROTTLE_PUBLIC_SEC  = 0.20
API_THROTTLE_PRIVATE_SEC = 1.00
API_THROTTLE_OHLCV_SEC   = 0.30

# ══════════════════════════════════════════════════════
# CIRCUIT BREAKER
# ══════════════════════════════════════════════════════
CB_WINDOW_SIZE      = 20
CB_ERROR_THRESHOLD  = 0.40
CB_COOLDOWN_SEC     = 120.0
CB_MIN_REQUESTS     = 5
ERROR_THRESHOLD     = 0.40

# ══════════════════════════════════════════════════════
# MAIN LOOP  — NEAR-CONTINUOUS TIMING
# ══════════════════════════════════════════════════════
# Bybit: 1s interval — API budget up to 3000/min; cache TTL 4-60s reduces REST volume
# Indodax: 5s interval — API 180/min budget, lebih hemat
LOOP_INTERVAL_SEC = 1
WARMUP_MINUTES        = 2

# Adaptive timing: fast cycle for open-position monitoring, slow for new signals
# When entry book is full, skip screening and use shorter sleep (see adaptive_cycle_focus).
ADAPTIVE_CYCLE_FOCUS_ENABLED = os.getenv(
    "ADAPTIVE_CYCLE_FOCUS_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
ADAPTIVE_FOCUS_MONITOR_SLEEP_SEC = float(
    os.getenv("ADAPTIVE_FOCUS_MONITOR_SLEEP_SEC", "1") or 1
)
ADAPTIVE_FOCUS_SCAN_SLEEP_SEC = float(
    os.getenv("ADAPTIVE_FOCUS_SCAN_SLEEP_SEC", str(LOOP_INTERVAL_SEC)) or LOOP_INTERVAL_SEC
)
ADAPTIVE_FOCUS_PROBE_EVERY_N_CYCLES = int(
    os.getenv("ADAPTIVE_FOCUS_PROBE_EVERY_N_CYCLES", "15") or 15
)
# When book is full, still evaluate pinned Bybit-only winners (MNT/USDT, etc.).
ADAPTIVE_FOCUS_RADAR_ALWAYS_EVAL = os.getenv(
    "ADAPTIVE_FOCUS_RADAR_ALWAYS_EVAL", "1"
).strip().lower() in ("1", "true", "yes", "on")
ADAPTIVE_FOCUS_SKIP_SHADOW_WHEN_FULL = os.getenv(
    "ADAPTIVE_FOCUS_SKIP_SHADOW_WHEN_FULL", "1"
).strip().lower() in ("1", "true", "yes", "on")

# ══════════════════════════════════════════════════════
# LOGGING
# ══════════════════════════════════════════════════════
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
LOG_FILE_LEVEL = os.getenv("LOG_FILE_LEVEL", os.getenv("LOG_LEVEL", "INFO"))
# Terminal/stdout — operational visibility only (forensic detail on disk)
LOG_CONSOLE_LEVEL = os.getenv("LOG_CONSOLE_LEVEL", "WARNING")
LOG_FILE  = os.getenv("LOG_FILE",  "logs/bot.log")

# Shadow log efficiency (Phase B/C) — per-candidate detail only when enabled
SHADOW_VERBOSE_TRACE = os.getenv("SHADOW_VERBOSE_TRACE", "0").strip().lower() in (
    "1", "true", "yes", "on",
)
SHADOW_SUMMARY_EVERY_N_CYCLES = int(os.getenv("SHADOW_SUMMARY_EVERY_N_CYCLES", "100") or 100)

# Pipeline forensic force-emit rate limit (Phase D)
PIPELINE_FORENSIC_FORCE_MIN_CYCLES = int(
    os.getenv("PIPELINE_FORENSIC_FORCE_MIN_CYCLES", "500") or 500
)

# Flow alert throttle (Phase E)
FLOW_ALERT_COOLDOWN_S = float(os.getenv("FLOW_ALERT_COOLDOWN_S", "300") or 300)

# execution_trace.log JSON persist sampling (Phase F) — critical rows always kept
EXECUTION_TRACE_SAMPLE_RATE = float(os.getenv("EXECUTION_TRACE_SAMPLE_RATE", "0.10") or 0.10)

# ══════════════════════════════════════════════════════
# AI VALIDATOR
# ══════════════════════════════════════════════════════
CLAUDE_API_KEY = os.getenv("CLAUDE_API_KEY", "")

# ══════════════════════════════════════════════════════
# BTC BIAS — SOFT SCORING (no hard block)
# ══════════════════════════════════════════════════════
# BTC bias is now a SCORE COMPONENT, not a gate.
# Neutral BTC contributes 0 to score; bearish contributes negative weight.

# Strong trend override: if ADX >= this AND regime=TRENDING, ignore BTC bias entirely
ALLOW_NEUTRAL_BTC_IN_STRONG_TREND = True
BTC_NEUTRAL_ADX_OVERRIDE          = 28   # ADX ≥ 28 in TRENDING → BTC bias ignored

# ══════════════════════════════════════════════════════
# EMA CONTINUATION — RELAXED FOR SWING
# ══════════════════════════════════════════════════════
# Healthy pullbacks in a trend are entries, not failures.
EMA_PULLBACK_TOLERANCE    = 0.025  # allow entry up to 2.5% below EMA in strong trend
EMA_WEAK_GAP_THRESHOLD    = -0.003 # only reject if fast EMA >0.3% below slow EMA
# Trend strategy relaxations (audit Jun-13: falling_knife blocked majority of candidates)
TREND_FALLING_KNIFE_ADX_MIN = float(os.getenv("TREND_FALLING_KNIFE_ADX_MIN", "16") or 16)
TREND_MODERATE_ADX_MIN = float(os.getenv("TREND_MODERATE_ADX_MIN", "18") or 18)
TREND_SWING_ADX_MIN = float(os.getenv("TREND_SWING_ADX_MIN", "26") or 26)
TREND_LOCAL_SCORE_MIN = int(os.getenv("TREND_LOCAL_SCORE_MIN", "0") or 0)
TREND_CLOSE_BELOW_EMA_MAX_GAP = float(
    os.getenv("TREND_CLOSE_BELOW_EMA_MAX_GAP", "-2.0") or -2.0
)
TREND_DEEP_PULLBACK_ATR_MULT = float(
    os.getenv("TREND_DEEP_PULLBACK_ATR_MULT", "2.5") or 2.5
)
TREND_FALLBACK_SL_ATR_MULT = float(os.getenv("TREND_FALLBACK_SL_ATR_MULT", "1.6") or 1.6)
TREND_FALLBACK_TP_ATR_MULT = float(os.getenv("TREND_FALLBACK_TP_ATR_MULT", "3.2") or 3.2)
TREND_FALLBACK_MIN_RR = float(os.getenv("TREND_FALLBACK_MIN_RR", "1.25") or 1.25)
# Live commit floor for TREND (only when LIVE_RR_GUARD_ENABLED=1).
TREND_LIVE_MIN_RR = float(os.getenv("TREND_LIVE_MIN_RR", str(MIN_RISK_REWARD)) or MIN_RISK_REWARD)
# Fixed max loss distance + adaptive TP from structure/regime. Off = no min RR reject at open.
LIVE_RR_GUARD_ENABLED = os.getenv("LIVE_RR_GUARD_ENABLED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Volatile-regime RR floor at live commit (audit P1) — only when guard enabled.
VOLATILE_MIN_RR = float(os.getenv("VOLATILE_MIN_RR", str(MIN_RISK_REWARD)) or MIN_RISK_REWARD)
VOLATILE_ATR_PCT_THRESHOLD = float(os.getenv("VOLATILE_ATR_PCT_THRESHOLD", "0.025") or 0.025)

# ══════════════════════════════════════════════════════
# WEIGHTED SIGNAL SCORING SYSTEM
# ══════════════════════════════════════════════════════
# final_trade_score = weighted sum of component scores
# Trade allowed when final_trade_score >= MIN_SIGNAL_SCORE
MIN_SIGNAL_SCORE          = 0.52   # minimum weighted score to allow trade

# ══════════════════════════════════════════════════════
# ADAPTIVE RELAXATION SYSTEM
# ══════════════════════════════════════════════════════
# If no signal generated for SIGNAL_DROUGHT_RELAXATION_HOURS, thresholds
# gradually relax so the bot doesn't stay paralysed in valid markets.
ADAPTIVE_RELAXATION_ENABLED       = True
SIGNAL_DROUGHT_RELAXATION_HOURS   = 4.0    # hours of silence before relaxation
MAX_RELAXATION_FACTOR             = 0.85   # floor: never relax below 85% of threshold
RELAXATION_DECAY_RATE             = 0.01   # per hour of drought

# ══════════════════════════════════════════════════════
# REGIME STRENGTH SCORING
# ══════════════════════════════════════════════════════
REGIME_STRENGTH_ADX_SCALE = 40.0   # ADX at which regime_strength is fully scored

# ══════════════════════════════════════════════════════
# ML ENGINE
# ══════════════════════════════════════════════════════
ENABLE_ML_PROBABILITY_FILTER  = True
ML_MIN_PROBABILITY            = 0.52   # lowered — AI contributes weight, doesn't gate alone

ML_DATASET_PATH               = "data/ml_dataset.csv"



# Win/Lose lesson exclusion window (epoch seconds). Lessons whose ts falls in
# [START, END] are skipped from the win/lose playbooks — used to quarantine a
# known config-bug period (e.g. the 2026-06-16 tight-stop window) whose outcomes
# do not represent the strategy. 0/0 = disabled.
LESSON_EXCLUDE_TS_START       = float(os.getenv("LESSON_EXCLUDE_TS_START", "0") or 0)
LESSON_EXCLUDE_TS_END         = float(os.getenv("LESSON_EXCLUDE_TS_END", "0") or 0)

# Adaptive weight bounds for ML confidence influence
ML_WEIGHT_MIN                 = 0.05   # minimum ML weight (always has some influence)
ML_WEIGHT_MAX                 = 0.25   # maximum ML weight cap
ML_LEARNING_RATE              = 0.05   # how fast weights adapt per outcome

# ── Jarvis FreqAI v1 (LightGBM adaptive model) ───────────────────────────
ENABLE_ADAPTIVE_ML_MODEL = os.getenv("ENABLE_ADAPTIVE_ML_MODEL", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
ADAPTIVE_ML_MODEL_PATH = os.getenv(
    "ADAPTIVE_ML_MODEL_PATH", os.path.join("data", "ml", "adaptive_model_bundle.joblib")
)
ADAPTIVE_ML_BLEND_WEIGHT = float(os.getenv("ADAPTIVE_ML_BLEND_WEIGHT", "0.65") or 0.65)
ADAPTIVE_ML_DI_THRESHOLD = float(os.getenv("ADAPTIVE_ML_DI_THRESHOLD", "4.5") or 4.5)
ADAPTIVE_ML_MIN_SAMPLES = int(os.getenv("ADAPTIVE_ML_MIN_SAMPLES", "80") or 80)
ADAPTIVE_ML_MAX_SHADOW_TRAIN_ROWS = int(
    os.getenv("ADAPTIVE_ML_MAX_SHADOW_TRAIN_ROWS", "15000") or 15000
)
ADAPTIVE_ML_TRAIN_ROUNDS = int(os.getenv("ADAPTIVE_ML_TRAIN_ROUNDS", "250") or 250)
ENABLE_ADAPTIVE_ML_AUTO_RETRAIN = os.getenv("ENABLE_ADAPTIVE_ML_AUTO_RETRAIN", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
ADAPTIVE_ML_RETRAIN_EVERY_N_TRADES = int(
    os.getenv("ADAPTIVE_ML_RETRAIN_EVERY_N_TRADES", "50") or 50
)

# ══════════════════════════════════════════════════════
# SWING TRADING MODE
# ══════════════════════════════════════════════════════
# PATCH 49B: baca ENV. Penulis bot sendiri menulis di baris ~1173
# bahwa konstanta ini adalah "old blunt ... fuse that cut winners".
SWING_MAX_HOLD_HOURS  = float(os.getenv("SWING_MAX_HOLD_HOURS", "168") or 168)


# Dynamic ATR swing invalidation + risk-based sizing (core/ml/swing_atr_bounds.py)
SWING_ATR_PERIOD = int(os.getenv("SWING_ATR_PERIOD", "14") or 14)
SWING_TIER1_ATR_MULT = float(os.getenv("SWING_TIER1_ATR_MULT", "1.5") or 1.5)
SWING_TIER1_SL_PCT_FLOOR = float(os.getenv("SWING_TIER1_SL_PCT_FLOOR", "5.0") or 5.0)
SWING_TIER2_ATR_MULT = float(os.getenv("SWING_TIER2_ATR_MULT", "2.0") or 2.0)
SWING_TIER2_SL_PCT_FLOOR = float(os.getenv("SWING_TIER2_SL_PCT_FLOOR", "5.0") or 5.0)
SWING_RISK_PCT_MIN = float(os.getenv("SWING_RISK_PCT_MIN", "1.0") or 1.0)
SWING_RISK_PCT_MAX = float(os.getenv("SWING_RISK_PCT_MAX", "2.0") or 2.0)
# Live entry: minimum distance to hard stop (fraction). Was 0.05 (5%) — the
# forced 5% width allowed very large losses.
# Lowered to 0.02; ATR cap below bounds the upper side.
LIVE_MIN_STOP_LOSS_PCT = float(os.getenv("LIVE_MIN_STOP_LOSS_PCT", "0.02") or 0.02)
# Audit P0-A: cap hard-stop width at SL_MAX_ATR_MULT × ATR so a stop can never
# sit catastrophically wide. Floored by SL_CAP_MIN_PCT
# so calm pairs (tiny ATR) aren't over-tightened into noise. Set MULT=0 to disable.
SL_MAX_ATR_MULT = float(os.getenv("SL_MAX_ATR_MULT", "2.5") or 2.5)
SL_CAP_MIN_PCT = float(os.getenv("SL_CAP_MIN_PCT", "0.015") or 0.015)
# Early SL ratchets (MFE lock, peak→breakeven) — disable for swing-style hold room.
LIVE_EARLY_SL_RATCHET_ENABLED = os.getenv("LIVE_EARLY_SL_RATCHET_ENABLED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
MFE_PROFIT_LOCK_ENABLED = os.getenv("MFE_PROFIT_LOCK_ENABLED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)

ML_SWING_MIN_PROBABILITY = 0.52    # aligned with ML_MIN_PROBABILITY

# ══════════════════════════════════════════════════════
# ORDERBOOK / EXECUTION QUALITY
# ══════════════════════════════════════════════════════
MAX_ACCEPTABLE_SPREAD_PCT      = 0.60   # relaxed

# ── Pre-buy orderbook-imbalance caution gate (config-gated, default OFF) ───
# imbalance_ratio = total_bid_volume / total_ask_volume (depth 10).
#   > 1  -> more bids (buy support)
#   < 1  -> more asks/offers (sell pressure) -> be cautious
# When the book is clearly offer-heavy (ratio < BLOCK_RATIO), skip the buy.
# Imbalance is already a SOFT input to the predictive score; this adds the
# explicit "don't buy into sell pressure" gate the user asked for.
# DEFAULT OFF — flip ORDERBOOK_IMBALANCE_GATE_ENABLED=1 in .env after validating.
ORDERBOOK_IMBALANCE_GATE_ENABLED = os.getenv(
    "ORDERBOOK_IMBALANCE_GATE_ENABLED", "0"
).strip().lower() in ("1", "true", "yes", "on")
# Block entry when bid/ask ratio falls below this (0.80 = asks >= 1.25x bids).
ORDERBOOK_IMBALANCE_BLOCK_RATIO = float(
    os.getenv("ORDERBOOK_IMBALANCE_BLOCK_RATIO", "0.80") or 0.80
)
# MIN_ORDERBOOK_BID_VOL — exchange-aware
# Bybit: 200 USDT bid side = cukup untuk entry kecil
# Indodax: 200.000 IDR bid side
MIN_ORDERBOOK_BID_VOL_QUOTE = 200
LOW_CONFIDENCE_SIZE_MULTIPLIER = 0.65   # slightly less aggressive on weak signals
HIGH_CONFIDENCE_SIZE_MULTIPLIER = 1.20

# ══════════════════════════════════════════════════════
# MISC TRADING FLAGS
# ══════════════════════════════════════════════════════
ENABLE_SIDEWAYS_TRADING       = True   # allow mean-reversion in sideways

SOFT_REBOUND_EXIT_WEIGHT      = 0.5

ENABLE_PROFIT_LOCK            = True
# PATCH 48C: baca ENV supaya bisa disetel dari .env (pola yang sama
# dengan CONSENSUS_PROFIT_LOCK_TRIGGER di bawah).
PROFIT_LOCK_TRIGGER           = float(os.getenv("PROFIT_LOCK_TRIGGER", "0.03") or 0.03)

# ── PATCH T-B (20 Sep 2026): LOCK PROFIT PROPORSIONAL TP (PERBAIKAN AL) ──
# MASALAH: lock profit NILAI TETAP, tidak menyesuaikan jarak TP pair.
#   Akibat: pair dengan TP jauh (16,65%) -> lock fixed terlalu rendah,
#   tidak pernah menyala dengan wajar. 6 dari 30 pair tak pernah bisa lock.
# RANCANGAN: lock = EXIT_LOCK_RATIO_OF_TP x TP_pair, dijepit [MIN, MAX].
#   TP 16,65% -> lock 10,82%   |   TP 8% -> 5,20%   |   TP 5% -> 3,25%
# DEFAULT MATI supaya perilaku SEKARANG tidak berubah.
# Nyalakan lewat .env: EXIT_THRESHOLD_RELATIVE_ENABLED=1
EXIT_THRESHOLD_RELATIVE_ENABLED = os.getenv(
    "EXIT_THRESHOLD_RELATIVE_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")
EXIT_LOCK_RATIO_OF_TP = float(os.getenv("EXIT_LOCK_RATIO_OF_TP", "0.65") or 0.65)
EXIT_LOCK_MIN_PCT = float(os.getenv("EXIT_LOCK_MIN_PCT", "0.02") or 0.02)
EXIT_LOCK_MAX_PCT = float(os.getenv("EXIT_LOCK_MAX_PCT", "0.12") or 0.12)


def hitung_profit_lock_relatif(tp_pct: float) -> float:
    """PATCH T-B: lock profit = rasio x TP, dijepit [MIN, MAX].

    Kalau fitur MATI -> kembalikan PROFIT_LOCK_TRIGGER (perilaku lama).
    Fail-safe: tp_pct tidak sah -> PROFIT_LOCK_TRIGGER.
    """
    try:
        tp = float(tp_pct or 0)
    except (TypeError, ValueError):
        tp = 0.0
    if not EXIT_THRESHOLD_RELATIVE_ENABLED or tp <= 0:
        return float(PROFIT_LOCK_TRIGGER)
    lock = tp * float(EXIT_LOCK_RATIO_OF_TP)
    lock = max(float(EXIT_LOCK_MIN_PCT), min(lock, float(EXIT_LOCK_MAX_PCT)))
    return lock

PROFIT_LOCK_RETRACE           = float(os.getenv("PROFIT_LOCK_RETRACE", "0.015") or 0.015)
# CONSENSUS_CONT exit capture — profit-lock band + peak SL raise (audit P0: reduce giveback).
CONSENSUS_EARLY_LOCK_ENABLED = os.getenv("CONSENSUS_EARLY_LOCK_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
CONSENSUS_EARLY_LOCK_TRIGGER = float(os.getenv("CONSENSUS_EARLY_LOCK_TRIGGER", "0.008") or 0.008)
CONSENSUS_EARLY_LOCK_RETRACE = float(os.getenv("CONSENSUS_EARLY_LOCK_RETRACE", "0.005") or 0.005)
CONSENSUS_PROFIT_LOCK_TRIGGER = float(os.getenv("CONSENSUS_PROFIT_LOCK_TRIGGER", "0.012") or 0.012)
CONSENSUS_PROFIT_LOCK_RETRACE = float(
    os.getenv("CONSENSUS_PROFIT_LOCK_RETRACE", str(PROFIT_LOCK_RETRACE)) or PROFIT_LOCK_RETRACE
)
# Minimum gross peak before any profit-lock exit (fee 0.2% + margin). Blocks micro BE churn.
PROFIT_LOCK_MIN_PEAK_PCT = float(os.getenv("PROFIT_LOCK_MIN_PEAK_PCT", "0.006") or 0.006)
# Micro band 0.3–0.8% peak — disabled by default (Jun-11: caused breakeven padat after fee).
CONSENSUS_MICRO_LOCK_ENABLED = os.getenv("CONSENSUS_MICRO_LOCK_ENABLED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
CONSENSUS_MICRO_LOCK_TRIGGER = float(os.getenv("CONSENSUS_MICRO_LOCK_TRIGGER", "0.006") or 0.006)
CONSENSUS_MICRO_LOCK_RETRACE = float(os.getenv("CONSENSUS_MICRO_LOCK_RETRACE", "0.003") or 0.003)
# Profit Watch — arm at +2.5%; adaptive retrace; min SL lock ≥ 1× ATR below peak.
PROFIT_WATCH_ENABLED = os.getenv("PROFIT_WATCH_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
PROFIT_WATCH_TRIGGER_PCT = float(os.getenv("PROFIT_WATCH_TRIGGER_PCT", "0.025") or 0.025)
PROFIT_WATCH_RETRACE_PCT = float(os.getenv("PROFIT_WATCH_RETRACE_PCT", "0.012") or 0.012)
PROFIT_WATCH_MIN_LOCK_PCT = float(os.getenv("PROFIT_WATCH_MIN_LOCK_PCT", "0.010") or 0.010)
# Never ratchet profit-watch stop tighter than this many ATR below peak (forensic P0).
PROFIT_WATCH_MIN_SL_ATR_MULT = float(os.getenv("PROFIT_WATCH_MIN_SL_ATR_MULT", "1.0") or 1.0)
# Adaptive profit lock: give-back distance scales with the pair's volatility
# (ATR%). Volatile pairs lock LOOSER (won't be cut by noise), calm pairs TIGHTER.
# giveback = clamp(ATR_GIVEBACK_MULT × atr_pct, MIN_GIVEBACK, MAX_GIVEBACK).
PROFIT_WATCH_ADAPTIVE_ENABLED = os.getenv("PROFIT_WATCH_ADAPTIVE_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
PROFIT_WATCH_ATR_GIVEBACK_MULT = float(os.getenv("PROFIT_WATCH_ATR_GIVEBACK_MULT", "0.6") or 0.6)
PROFIT_WATCH_MIN_GIVEBACK = float(os.getenv("PROFIT_WATCH_MIN_GIVEBACK", "0.004") or 0.004)
PROFIT_WATCH_MAX_GIVEBACK = float(os.getenv("PROFIT_WATCH_MAX_GIVEBACK", "0.012") or 0.012)
# Tighter giveback once peak crosses threshold (audit P2 — reduce MFE→loss givebacks).
PROFIT_WATCH_HIGH_MFE_TRIGGER = float(os.getenv("PROFIT_WATCH_HIGH_MFE_TRIGGER", "0.035") or 0.035)
PROFIT_WATCH_HIGH_MFE_RETRACE = float(os.getenv("PROFIT_WATCH_HIGH_MFE_RETRACE", "0.010") or 0.010)

# ── Breakeven-ratchet: optional SL floor below profit-watch trigger ───────────
# Default OFF when profit-watch arms at 0.5% (opsi B). When ON, raises SL to
# entry+LOCK once peak >= ARM — can cut winners on noise if trigger < profit-watch.
BREAKEVEN_RATCHET_ENABLED = os.getenv("BREAKEVEN_RATCHET_ENABLED", "0").strip().lower() in (
    "1", "true", "yes", "on",
)
# Arm once peak unrealized profit reaches this (default 0.3%, just above fees).
BREAKEVEN_RATCHET_ARM_PCT = float(os.getenv("BREAKEVEN_RATCHET_ARM_PCT", "0.003") or 0.003)
# Gross profit to lock in (stop = entry × (1+LOCK)); default = round-trip fee so
# the worst case is a flat/scratch exit instead of a full stop-loss.
BREAKEVEN_RATCHET_LOCK_PCT = float(
    os.getenv("BREAKEVEN_RATCHET_LOCK_PCT", str(FEE_ROUND_TRIP_TAKER)) or FEE_ROUND_TRIP_TAKER
)
PROFIT_WATCH_SL_LOCK_ENABLED = os.getenv("PROFIT_WATCH_SL_LOCK_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Spike giveback capture — pair naik tajam lalu balik arah: warning 3.5%, TP paksa 3.0%.
SPIKE_GIVEBACK_EXIT_ENABLED = os.getenv("SPIKE_GIVEBACK_EXIT_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SPIKE_GIVEBACK_ARM_PEAK_PCT = float(os.getenv("SPIKE_GIVEBACK_ARM_PEAK_PCT", "0.025") or 0.025)
SPIKE_GIVEBACK_LADDER_PEAK_PCT = float(
    os.getenv("SPIKE_GIVEBACK_LADDER_PEAK_PCT", "0.040") or 0.040
)
SPIKE_GIVEBACK_WARN_PROFIT_PCT = float(
    os.getenv("SPIKE_GIVEBACK_WARN_PROFIT_PCT", "0.035") or 0.035
)
SPIKE_GIVEBACK_EXIT_PROFIT_PCT = float(
    os.getenv("SPIKE_GIVEBACK_EXIT_PROFIT_PCT", "0.030") or 0.030
)
SPIKE_GIVEBACK_SL_LOCK_ON_WARN = os.getenv("SPIKE_GIVEBACK_SL_LOCK_ON_WARN", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Forensic 50-trade experiment — see core/ops/forensic_experiment.py + scripts/start_forensic_experiment.sh
FORENSIC_EXPERIMENT_ENABLED = os.getenv("FORENSIC_EXPERIMENT_ENABLED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
FORENSIC_EXPERIMENT_TRADE_TARGET = int(os.getenv("FORENSIC_EXPERIMENT_TRADE_TARGET", "50") or 50)
FORENSIC_EXPERIMENT_ARM_SPLIT = int(os.getenv("FORENSIC_EXPERIMENT_ARM_SPLIT", "25") or 25)
FORENSIC_MFE_AGGRESSIVE_LOCK_ENABLED = os.getenv(
    "FORENSIC_MFE_AGGRESSIVE_LOCK_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
FORENSIC_MFE_AGGRESSIVE_LOCK_TRIGGER = float(
    os.getenv("FORENSIC_MFE_AGGRESSIVE_LOCK_TRIGGER", "0.005") or 0.005
)
FORENSIC_MFE_AGGRESSIVE_LOCK_RETRACE = float(
    os.getenv("FORENSIC_MFE_AGGRESSIVE_LOCK_RETRACE", "0.0015") or 0.0015
)
# Jarvis Experiment Framework — shadow-mode strategy evolution (core/experiments/)
ENABLE_EXPERIMENT_ENGINE = os.getenv("ENABLE_EXPERIMENT_ENGINE", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
ENABLE_SHADOW = os.getenv("ENABLE_SHADOW", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
ENABLE_PROMOTION = os.getenv("ENABLE_PROMOTION", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
MIN_SHADOW_TRADES = int(os.getenv("MIN_SHADOW_TRADES", "500") or 500)
PROMOTION_PF_GAIN = float(os.getenv("PROMOTION_PF_GAIN", "0.15") or 0.15)
PROMOTION_EXPECTANCY_GAIN = float(os.getenv("PROMOTION_EXPECTANCY_GAIN", "0.0") or 0.0)
PROMOTION_MAX_OPPORTUNITY_COST = float(os.getenv("PROMOTION_MAX_OPPORTUNITY_COST", "500") or 500)
# Adaptive CONSENSUS pair ranking — boost good pairs, deprioritize weak (no entry block).
CONSENSUS_ADAPTIVE_GATE_ENABLED = os.getenv("CONSENSUS_ADAPTIVE_GATE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
CONSENSUS_ADAPTIVE_PAIR_WINDOW = int(os.getenv("CONSENSUS_ADAPTIVE_PAIR_WINDOW", "40") or 40)
CONSENSUS_ADAPTIVE_PAIR_MIN_TRADES = int(os.getenv("CONSENSUS_ADAPTIVE_PAIR_MIN_TRADES", "3") or 3)
CONSENSUS_ADAPTIVE_PAIR_GOOD_WR = float(os.getenv("CONSENSUS_ADAPTIVE_PAIR_GOOD_WR", "0.55") or 0.55)
CONSENSUS_ADAPTIVE_PAIR_BAD_WR = float(os.getenv("CONSENSUS_ADAPTIVE_PAIR_BAD_WR", "0.35") or 0.35)
# Adaptive per-pair entry — winners easier, losers stricter, neutral interpolated
ADAPTIVE_PAIR_ENTRY_ENABLED = os.getenv("ADAPTIVE_PAIR_ENTRY_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
ADAPTIVE_PAIR_WINNER_CONSENSUS_DELTA = float(
    os.getenv("ADAPTIVE_PAIR_WINNER_CONSENSUS_DELTA", "-10") or -10
)
ADAPTIVE_PAIR_LOSER_CONSENSUS_DELTA = float(
    os.getenv("ADAPTIVE_PAIR_LOSER_CONSENSUS_DELTA", "12") or 12
)
ADAPTIVE_PAIR_WINNER_LIVE_SCORE_DELTA = float(
    os.getenv("ADAPTIVE_PAIR_WINNER_LIVE_SCORE_DELTA", "-0.25") or -0.25
)
ADAPTIVE_PAIR_LOSER_LIVE_SCORE_DELTA = float(
    os.getenv("ADAPTIVE_PAIR_LOSER_LIVE_SCORE_DELTA", "0.40") or 0.40
)
ADAPTIVE_PAIR_WINNER_SECTOR_EARLY_DELTA = float(
    os.getenv("ADAPTIVE_PAIR_WINNER_SECTOR_EARLY_DELTA", "-8") or -8
)
ADAPTIVE_PAIR_LOSER_SECTOR_EARLY_DELTA = float(
    os.getenv("ADAPTIVE_PAIR_LOSER_SECTOR_EARLY_DELTA", "5") or 5
)
ADAPTIVE_PAIR_WINNER_SECTOR_VETO_DELTA = float(
    os.getenv("ADAPTIVE_PAIR_WINNER_SECTOR_VETO_DELTA", "-5") or -5
)
ADAPTIVE_PAIR_LOSER_SECTOR_VETO_DELTA = float(
    os.getenv("ADAPTIVE_PAIR_LOSER_SECTOR_VETO_DELTA", "5") or 5
)
ADAPTIVE_PAIR_WINNER_EXCEPTIONAL_QUALITY = float(
    os.getenv("ADAPTIVE_PAIR_WINNER_EXCEPTIONAL_QUALITY", "82") or 82
)
ADAPTIVE_PAIR_LOSER_EXCEPTIONAL_QUALITY = float(
    os.getenv("ADAPTIVE_PAIR_LOSER_EXCEPTIONAL_QUALITY", "95") or 95
)
ADAPTIVE_PAIR_EXPLORE_CONSENSUS_DELTA = float(
    os.getenv("ADAPTIVE_PAIR_EXPLORE_CONSENSUS_DELTA", "-2") or -2
)
ADAPTIVE_PAIR_EXPLORE_EXCEPTIONAL_QUALITY = float(
    os.getenv("ADAPTIVE_PAIR_EXPLORE_EXCEPTIONAL_QUALITY", "88") or 88
)
ADAPTIVE_PAIR_WINNER_RANK_EXTRA = float(os.getenv("ADAPTIVE_PAIR_WINNER_RANK_EXTRA", "3") or 3)
ADAPTIVE_PAIR_LOSER_RANK_EXTRA = float(os.getenv("ADAPTIVE_PAIR_LOSER_RANK_EXTRA", "-4") or -4)
# Proven winners get relief at execution gates (negative = easier pass); losers stay strict.
ADAPTIVE_PAIR_WINNER_EXEC_CONF_DELTA = float(
    os.getenv("ADAPTIVE_PAIR_WINNER_EXEC_CONF_DELTA", "-0.06") or -0.06
)
ADAPTIVE_PAIR_LOSER_EXEC_CONF_DELTA = float(
    os.getenv("ADAPTIVE_PAIR_LOSER_EXEC_CONF_DELTA", "0.05") or 0.05
)
ADAPTIVE_PAIR_WINNER_EXEC_Q_DELTA = float(
    os.getenv("ADAPTIVE_PAIR_WINNER_EXEC_Q_DELTA", "-0.08") or -0.08
)
ADAPTIVE_PAIR_LOSER_EXEC_Q_DELTA = float(
    os.getenv("ADAPTIVE_PAIR_LOSER_EXEC_Q_DELTA", "0.06") or 0.06
)
ADAPTIVE_PAIR_WINNER_MICRO_EXEC_DELTA = float(
    os.getenv("ADAPTIVE_PAIR_WINNER_MICRO_EXEC_DELTA", "-0.05") or -0.05
)
ADAPTIVE_PAIR_LOSER_MICRO_EXEC_DELTA = float(
    os.getenv("ADAPTIVE_PAIR_LOSER_MICRO_EXEC_DELTA", "0.04") or 0.04
)
ADAPTIVE_PAIR_EXPLORE_EXEC_CONF_DELTA = float(
    os.getenv("ADAPTIVE_PAIR_EXPLORE_EXEC_CONF_DELTA", "-0.02") or -0.02
)
ADAPTIVE_PAIR_EXPLORE_EXEC_Q_DELTA = float(
    os.getenv("ADAPTIVE_PAIR_EXPLORE_EXEC_Q_DELTA", "-0.03") or -0.03
)
CONSENSUS_ADAPTIVE_BOOST_MAX = float(os.getenv("CONSENSUS_ADAPTIVE_BOOST_MAX", "6.0") or 6.0)
CONSENSUS_ADAPTIVE_PENALTY_MAX = float(os.getenv("CONSENSUS_ADAPTIVE_PENALTY_MAX", "10.0") or 10.0)
CONSENSUS_ADAPTIVE_EXPLORE_BOOST = float(os.getenv("CONSENSUS_ADAPTIVE_EXPLORE_BOOST", "0.5") or 0.5)
CONSENSUS_ADAPTIVE_WR_EXPLORE_FLOOR = float(
    os.getenv("CONSENSUS_ADAPTIVE_WR_EXPLORE_FLOOR", "0.40") or 0.40
)
CONSENSUS_ADAPTIVE_WR_EXPLORE_STRESSED = float(
    os.getenv("CONSENSUS_ADAPTIVE_WR_EXPLORE_STRESSED", "0.5") or 0.5
)
CONSENSUS_ADAPTIVE_CELAH_RANK_ENABLED = os.getenv(
    "CONSENSUS_ADAPTIVE_CELAH_RANK_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
CONSENSUS_ADAPTIVE_CELAH_BOOST_STRONG = float(
    os.getenv("CONSENSUS_ADAPTIVE_CELAH_BOOST_STRONG", "4.0") or 4.0
)
CONSENSUS_ADAPTIVE_CELAH_BOOST_MODERATE = float(
    os.getenv("CONSENSUS_ADAPTIVE_CELAH_BOOST_MODERATE", "2.0") or 2.0
)
CONSENSUS_ADAPTIVE_WR_WINDOW = int(os.getenv("CONSENSUS_ADAPTIVE_WR_WINDOW", "25") or 25)
# Strategy stress governance — throttle CONSENSUS_CONT when rolling WR collapses.
CONSENSUS_STRESS_GOVERNANCE_ENABLED = os.getenv(
    "CONSENSUS_STRESS_GOVERNANCE_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
CONSENSUS_STRESS_MIN_SAMPLE = int(os.getenv("CONSENSUS_STRESS_MIN_SAMPLE", "15") or 15)
CONSENSUS_STRESS_WR_ELEVATED = float(os.getenv("CONSENSUS_STRESS_WR_ELEVATED", "0.40") or 0.40)
CONSENSUS_STRESS_WR_SEVERE = float(os.getenv("CONSENSUS_STRESS_WR_SEVERE", "0.32") or 0.32)
CONSENSUS_STRESS_MIN_SCORE_BOOST_ELEVATED = float(
    os.getenv("CONSENSUS_STRESS_MIN_SCORE_BOOST_ELEVATED", "5.0") or 5.0
)
CONSENSUS_STRESS_MIN_SCORE_BOOST_SEVERE = float(
    os.getenv("CONSENSUS_STRESS_MIN_SCORE_BOOST_SEVERE", "12.0") or 12.0
)
CONSENSUS_STRESS_TOP_N_REDUCE_ELEVATED = int(
    os.getenv("CONSENSUS_STRESS_TOP_N_REDUCE_ELEVATED", "1") or 1
)
CONSENSUS_STRESS_TOP_N_REDUCE_SEVERE = int(
    os.getenv("CONSENSUS_STRESS_TOP_N_REDUCE_SEVERE", "2") or 2
)
CONSENSUS_STRESS_BLOCK_FALLBACK_SEVERE = os.getenv(
    "CONSENSUS_STRESS_BLOCK_FALLBACK_SEVERE", "1"
).strip().lower() in ("1", "true", "yes", "on")
CONSENSUS_STRESS_FALLBACK_MIN_SCORE_BOOST_ELEVATED = float(
    os.getenv("CONSENSUS_STRESS_FALLBACK_MIN_SCORE_BOOST_ELEVATED", "6.0") or 6.0
)
CONSENSUS_STRESS_FALLBACK_MIN_SCORE_BOOST_SEVERE = float(
    os.getenv("CONSENSUS_STRESS_FALLBACK_MIN_SCORE_BOOST_SEVERE", "12.0") or 12.0
)
# Live rotation — exit weakest position when book full + strong candidate waiting
LIVE_ROTATION_ENABLED = os.getenv("LIVE_ROTATION_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
LIVE_ROTATION_MIN_INCOMING_SCORE = float(
    os.getenv("LIVE_ROTATION_MIN_INCOMING_SCORE", "58.0") or 58.0
)
LIVE_ROTATION_MIN_SCORE_DELTA = float(
    os.getenv("LIVE_ROTATION_MIN_SCORE_DELTA", "12.0") or 12.0
)
LIVE_ROTATION_MAX_PQS_VICTIM = float(
    os.getenv("LIVE_ROTATION_MAX_PQS_VICTIM", "0.35") or 0.35
)
LIVE_ROTATION_MIN_HOLD_S = float(os.getenv("LIVE_ROTATION_MIN_HOLD_S", "900") or 900)
LIVE_ROTATION_STRESS_DELTA_MULT = float(
    os.getenv("LIVE_ROTATION_STRESS_DELTA_MULT", "0.85") or 0.85
)
# After peak >= this fraction, ratchet stop_loss to entry + round-trip fees (profit→SL guard).
PEAK_SL_RAISE_MIN_PCT = float(os.getenv("PEAK_SL_RAISE_MIN_PCT", "0.003") or 0.003)
CONSENSUS_TRAIL_ACTIVATION_BUFFER = float(
    os.getenv("CONSENSUS_TRAIL_ACTIVATION_BUFFER", "0.002") or 0.002
)
# Exit-engine failures (peak profit → loss) must not inflate loss streak / scare entries.
EXIT_INFRA_EXCLUDE_FROM_STREAK = os.getenv(
    "EXIT_INFRA_EXCLUDE_FROM_STREAK", "1"
).strip().lower() in ("1", "true", "yes", "on")
EXIT_INFRA_PEAK_MIN_PCT = float(
    os.getenv("EXIT_INFRA_PEAK_MIN_PCT", str(PROFIT_LOCK_TRIGGER)) or PROFIT_LOCK_TRIGGER
)
EXIT_INFRA_PEAK_GIVEBACK_AS_FAILURE = os.getenv(
    "EXIT_INFRA_PEAK_GIVEBACK_AS_FAILURE", "0"
).strip().lower() in ("1", "true", "yes", "on")
# Long hold + PQS/quality exit at loss → stale monitor.
EXIT_INFRA_STALE_HOLD_MINUTES = float(
    os.getenv("EXIT_INFRA_STALE_HOLD_MINUTES", "1440") or 1440
)
# Historical trade ids forced to system_failure book (backfill + runtime).
KNOWN_SYSTEM_FAILURE_TRADE_IDS = frozenset()
# Known peak % when MFE was not persisted (trade_id → pct).
KNOWN_TRADE_PEAK_PCT = {}


# Phase runtime
ENABLE_ORPHAN_RECOVERY        = True

# Logging caps to suppress spam

# ══════════════════════════════════════════════════════
# ARCHITECTURE STABILIZATION  (.env overrides during cleanup)
# ══════════════════════════════════════════════════════
# When true: ApiHealthMonitor.is_healthy() always True — trading loop never pauses
# on circuit breaker alone (still logs errors). Use only while fixing bookkeeping.
STABILIZATION_BYPASS_API_HEALTH_CB = (
    os.getenv("STABILIZATION_BYPASS_API_HEALTH_CB", "").strip().lower() in ("1", "true", "yes")
)
# Skip run_recovery() at boot (positions file vs exchange sync) — faster start;
# may leave stale live_positions.json; use only if recovery causes bad state.
STABILIZATION_SKIP_BOOT_RECOVERY = (
    os.getenv("STABILIZATION_SKIP_BOOT_RECOVERY", "").strip().lower() in ("1", "true", "yes")
)
# Post-restart grace: suppress trailing / soft exits on recovered positions (hard SL still active).
RECOVERY_GRACE_SECONDS = float(os.getenv("RECOVERY_GRACE_SECONDS", "120") or 120)
# Clear safe_mode on recovered positions once market revalidation passes.
RECOVERY_CLEAR_SAFE_MODE_ON_REVALIDATE = os.getenv(
    "RECOVERY_CLEAR_SAFE_MODE_ON_REVALIDATE", "1"
).strip().lower() in ("1", "true", "yes", "on")
RECOVERY_MIN_MARKET_UPDATES = int(os.getenv("RECOVERY_MIN_MARKET_UPDATES", "2") or 2)
RECOVERY_TICKER_MAX_AGE_S = float(os.getenv("RECOVERY_TICKER_MAX_AGE_S", "45") or 45)
RECOVERY_MAX_SPREAD_PCT = float(os.getenv("RECOVERY_MAX_SPREAD_PCT", "2.5") or 2.5)
RECOVERY_ALLOW_HARD_SL_ONLY = os.getenv("RECOVERY_ALLOW_HARD_SL_ONLY", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
MAX_RECOVERY_LOCK_SECONDS = float(os.getenv("MAX_RECOVERY_LOCK_SECONDS", "180") or 180)

# ── Overnight safe mode (unattended live testing) ─────────────────────
# Crypto is global 24/7 — disable WIB/local-night tightening (US/EU sessions active at IDN night).
CRYPTO_MARKET_24_7 = os.getenv("CRYPTO_MARKET_24_7", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Default OFF — set OVERNIGHT_SAFE_MODE_ENABLED=1 to re-enable 22:00–07:00 WIB tightening
OVERNIGHT_SAFE_MODE_ENABLED = os.getenv(
    "OVERNIGHT_SAFE_MODE_ENABLED", "0"
).strip().lower() in ("1", "true", "yes", "on")
OVERNIGHT_SAFE_MODE_FORCE = os.getenv("OVERNIGHT_SAFE_MODE_FORCE", "auto").strip().lower()
OVERNIGHT_TIMEZONE = os.getenv("OVERNIGHT_TIMEZONE", "Asia/Jakarta")
OVERNIGHT_LOCAL_START_HOUR = int(os.getenv("OVERNIGHT_LOCAL_START_HOUR", "22") or 22)
OVERNIGHT_LOCAL_END_HOUR = int(os.getenv("OVERNIGHT_LOCAL_END_HOUR", "7") or 7)
OVERNIGHT_SPREAD_MULT = float(os.getenv("OVERNIGHT_SPREAD_MULT", "0.88") or 0.88)
OVERNIGHT_TRAP_VETO_DELTA = float(os.getenv("OVERNIGHT_TRAP_VETO_DELTA", "0.03") or 0.03)
OVERNIGHT_MAX_OPEN_POSITIONS = int(os.getenv("OVERNIGHT_MAX_OPEN_POSITIONS", "10") or 10)
# Majors (SOL/BTC/ETH/BNB/ADA by default): small spread relax + no overnight trap-threshold tightening
OVERNIGHT_MAJORS_HIGH_QUALITY_EXCEPTION = os.getenv(
    "OVERNIGHT_MAJORS_HIGH_QUALITY_EXCEPTION", "1"
).strip().lower() in ("1", "true", "yes", "on")
OVERNIGHT_HIGH_QUALITY_MAJOR_BASES = os.getenv(
    "OVERNIGHT_HIGH_QUALITY_MAJOR_BASES", "BTC,ETH,SOL,BNB,ADA"
)
OVERNIGHT_MAJOR_SPREAD_RELAX = float(os.getenv("OVERNIGHT_MAJOR_SPREAD_RELAX", "0.08") or 0.08)

# ── WIB session clock (crypto liquidity by time-of-day) ─────────────────────
# Maps Asia/Jakarta hours to entry threshold deltas + scanner breadth.
# Negative delta = easier entries (aggressive); positive = stricter (conservative).
WIB_SESSION_CLOCK_ENABLED = os.getenv("WIB_SESSION_CLOCK_ENABLED", "0").strip().lower() in (
    "1", "true", "yes", "on",
)
WIB_SESSION_TIMEZONE = os.getenv("WIB_SESSION_TIMEZONE", "Asia/Jakarta")
WIB_SESSION_AGGRESSIVE_HOURS = os.getenv("WIB_SESSION_AGGRESSIVE_HOURS", "19-1")
WIB_SESSION_NORMAL_HOURS = os.getenv("WIB_SESSION_NORMAL_HOURS", "6-10")
WIB_SESSION_CONSERVATIVE_HOURS = os.getenv("WIB_SESSION_CONSERVATIVE_HOURS", "3-6")
WIB_SESSION_DANGEROUS_ENABLED = os.getenv("WIB_SESSION_DANGEROUS_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
WIB_SESSION_DANGEROUS_START = os.getenv("WIB_SESSION_DANGEROUS_START", "19:30")
WIB_SESSION_DANGEROUS_END = os.getenv("WIB_SESSION_DANGEROUS_END", "22:30")
WIB_SESSION_BUSY_WEEKDAYS = os.getenv("WIB_SESSION_BUSY_WEEKDAYS", "1,2,3")  # Tue-Thu
WIB_SESSION_AGGRESSIVE_SCORE_DELTA = float(
    os.getenv("WIB_SESSION_AGGRESSIVE_SCORE_DELTA", "-0.20") or -0.20
)
WIB_SESSION_NORMAL_SCORE_DELTA = float(os.getenv("WIB_SESSION_NORMAL_SCORE_DELTA", "0") or 0)
WIB_SESSION_CONSERVATIVE_SCORE_DELTA = float(
    os.getenv("WIB_SESSION_CONSERVATIVE_SCORE_DELTA", "0.30") or 0.30
)
WIB_SESSION_NEUTRAL_SCORE_DELTA = float(os.getenv("WIB_SESSION_NEUTRAL_SCORE_DELTA", "0") or 0)
WIB_SESSION_DANGEROUS_SCORE_DELTA = float(
    os.getenv("WIB_SESSION_DANGEROUS_SCORE_DELTA", "0.25") or 0.25
)
WIB_SESSION_WEEKEND_TIGHTEN = os.getenv("WIB_SESSION_WEEKEND_TIGHTEN", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
WIB_SESSION_WEEKEND_SCORE_DELTA = float(os.getenv("WIB_SESSION_WEEKEND_SCORE_DELTA", "0.15") or 0.15)
WIB_SESSION_AGGRESSIVE_DISCOVERY_MULT = float(
    os.getenv("WIB_SESSION_AGGRESSIVE_DISCOVERY_MULT", "1.20") or 1.20
)
WIB_SESSION_SCORE_THRESHOLD_FLOOR = float(
    os.getenv("WIB_SESSION_SCORE_THRESHOLD_FLOOR", "3.20") or 3.20
)
# During prime/aggressive hours, skip fake-breakout tighten (US-open liquidity is the target).
WIB_SESSION_DANGEROUS_OVERRIDE_IN_AGGRESSIVE = os.getenv(
    "WIB_SESSION_DANGEROUS_OVERRIDE_IN_AGGRESSIVE", "1"
).strip().lower() in ("1", "true", "yes", "on")
# Busy-session execution readiness — relax exec gates + extra Top-N slots when liquid.
WIB_SESSION_BUSY_EXEC_CONF_DELTA = float(
    os.getenv("WIB_SESSION_BUSY_EXEC_CONF_DELTA", "-0.04") or -0.04
)
WIB_SESSION_BUSY_EXEC_Q_DELTA = float(
    os.getenv("WIB_SESSION_BUSY_EXEC_Q_DELTA", "-0.05") or -0.05
)
WIB_SESSION_BUSY_TOP_N_BOOST = int(os.getenv("WIB_SESSION_BUSY_TOP_N_BOOST", "1") or 1)
WIB_SESSION_BUSY_EXEC_CONF_FLOOR = float(
    os.getenv("WIB_SESSION_BUSY_EXEC_CONF_FLOOR", "0.40") or 0.40
)
WIB_SESSION_BUSY_EXEC_Q_FLOOR = float(
    os.getenv("WIB_SESSION_BUSY_EXEC_Q_FLOOR", "0.35") or 0.35
)

# ── Fed / FOMC macro calendar (recurring schedule — data/fed_macro_schedule.json) ─
FED_MACRO_CALENDAR_ENABLED = os.getenv("FED_MACRO_CALENDAR_ENABLED", "0").strip().lower() in (
    "1", "true", "yes", "on",
)
FED_MACRO_SCHEDULE_PATH = os.getenv("FED_MACRO_SCHEDULE_PATH", "data/fed_macro_schedule.json")
FED_MACRO_PRE_WINDOW_MIN = int(os.getenv("FED_MACRO_PRE_WINDOW_MIN", "45") or 45)
FED_MACRO_POST_WINDOW_MIN = int(os.getenv("FED_MACRO_POST_WINDOW_MIN", "90") or 90)
FED_MACRO_WARN_BEFORE_MIN = int(os.getenv("FED_MACRO_WARN_BEFORE_MIN", "180") or 180)
FED_MACRO_SCORE_DELTA = float(os.getenv("FED_MACRO_SCORE_DELTA", "0.35") or 0.35)
FED_MACRO_BLOCK_NEW_ENTRIES = os.getenv("FED_MACRO_BLOCK_NEW_ENTRIES", "0").strip().lower() in (
    "1", "true", "yes", "on",
)
FED_MACRO_LOG_ACTIVE = os.getenv("FED_MACRO_LOG_ACTIVE", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
FED_MACRO_OUTCOMES_PATH = os.getenv("FED_MACRO_OUTCOMES_PATH", "data/fed_macro_outcomes.json")
FED_MACRO_OUTCOME_BIAS_ENABLED = os.getenv("FED_MACRO_OUTCOME_BIAS_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
FED_MACRO_REACTION_HOURS = float(os.getenv("FED_MACRO_REACTION_HOURS", "48") or 48)
FED_MACRO_CUT_SCORE_DELTA = float(os.getenv("FED_MACRO_CUT_SCORE_DELTA", "-0.20") or -0.20)
FED_MACRO_HIKE_SCORE_DELTA = float(os.getenv("FED_MACRO_HIKE_SCORE_DELTA", "0.30") or 0.30)
FED_MACRO_HOLD_DOVISH_DELTA = float(os.getenv("FED_MACRO_HOLD_DOVISH_DELTA", "-0.10") or -0.10)
FED_MACRO_HOLD_HAWKISH_DELTA = float(os.getenv("FED_MACRO_HOLD_HAWKISH_DELTA", "0.15") or 0.15)
FED_MACRO_BULLISH_SCORE_DELTA = float(os.getenv("FED_MACRO_BULLISH_SCORE_DELTA", "-0.20") or -0.20)
FED_MACRO_BEARISH_SCORE_DELTA = float(os.getenv("FED_MACRO_BEARISH_SCORE_DELTA", "0.25") or 0.25)
FED_MACRO_AUTO_FETCH_ENABLED = os.getenv("FED_MACRO_AUTO_FETCH_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
FED_MACRO_FED_RSS_URL = os.getenv(
    "FED_MACRO_FED_RSS_URL", "https://www.federalreserve.gov/feeds/press_all.xml"
)
FED_MACRO_NEWS_RSS_URL = os.getenv("FED_MACRO_NEWS_RSS_URL", "")
FED_MACRO_FETCH_MIN_INTERVAL_S = float(os.getenv("FED_MACRO_FETCH_MIN_INTERVAL_S", "900") or 900)

# Entry conviction / soft-penalty calibration (see core/analysis/entry_conviction.py)
CONVICTION_TRAP_SOFT_MAX = float(os.getenv("CONVICTION_TRAP_SOFT_MAX", "0.48") or 0.48)
CONVICTION_EXEC_Q_MIN = float(os.getenv("CONVICTION_EXEC_Q_MIN", "0.68") or 0.68)
CONVICTION_ADX_MIN = float(os.getenv("CONVICTION_ADX_MIN", "28") or 28)
CONVICTION_MAX_SPREAD_PCT = float(os.getenv("CONVICTION_MAX_SPREAD_PCT", "0.45") or 0.45)
CONVICTION_SPREAD_REF_PCT = float(os.getenv("CONVICTION_SPREAD_REF_PCT", "0.6") or 0.6)
CONVICTION_A_PLUS_THRESHOLD = float(os.getenv("CONVICTION_A_PLUS_THRESHOLD", "0.82") or 0.82)
CONVICTION_A_PLUS_EXTRA_BONUS = float(os.getenv("CONVICTION_A_PLUS_EXTRA_BONUS", "0.018") or 0.018)
CONVICTION_SCORE_BOOST_COEF = float(os.getenv("CONVICTION_SCORE_BOOST_COEF", "0.065") or 0.065)
CONVICTION_THRESHOLD_RELAX = float(os.getenv("CONVICTION_THRESHOLD_RELAX", "0.018") or 0.018)
CONVICTION_DIRECTION_DAMP_THRESHOLD = float(
    os.getenv("CONVICTION_DIRECTION_DAMP_THRESHOLD", "0.78") or 0.78
)
CONVICTION_DIRECTION_DAMP_STRENGTH = float(
    os.getenv("CONVICTION_DIRECTION_DAMP_STRENGTH", "0.45") or 0.45
)
CONVICTION_OVERRIDE_TRAP_GUARD = float(os.getenv("CONVICTION_OVERRIDE_TRAP_GUARD", "0.50") or 0.50)
SOFT_PENALTY_CAP = float(os.getenv("SOFT_PENALTY_CAP", "0.16") or 0.16)
HEALTHY_CONT_SCORE_BONUS = float(os.getenv("HEALTHY_CONT_SCORE_BONUS", "0.022") or 0.022)
HEALTHY_CONT_MIN_CONT_Q = float(os.getenv("HEALTHY_CONT_MIN_CONT_Q", "0.28") or 0.28)
HEALTHY_CONT_MAX_CONT_Q = float(os.getenv("HEALTHY_CONT_MAX_CONT_Q", "0.80") or 0.80)
HEALTHY_CONT_MAX_EXPANSION = float(os.getenv("HEALTHY_CONT_MAX_EXPANSION", "1.65") or 1.65)
HEALTHY_CONT_MIN_ADX = float(os.getenv("HEALTHY_CONT_MIN_ADX", "18") or 18)
HEALTHY_CONT_MIN_IMBALANCE = float(os.getenv("HEALTHY_CONT_MIN_IMBALANCE", "0.92") or 0.92)
HEALTHY_CONT_VOLATILE_MIN_ADX = float(
    os.getenv("HEALTHY_CONT_VOLATILE_MIN_ADX", "16") or 16
)
HIGH_CONVICTION_BADGE_THRESHOLD = float(
    os.getenv("HIGH_CONVICTION_BADGE_THRESHOLD", "0.76") or 0.76
)
BTC_OVERSOLD_RSI1H_MAX = float(os.getenv("BTC_OVERSOLD_RSI1H_MAX", "32") or 32)
ABSOLUTE_MIN_SIGNAL_SCORE_FLOOR = float(
    os.getenv("ABSOLUTE_MIN_SIGNAL_SCORE_FLOOR", "0.468") or 0.468
)
TRADE_MEMORY_CALM_PULLBACK_BONUS = float(
    os.getenv("TRADE_MEMORY_CALM_PULLBACK_BONUS", "0.02") or 0.02
)
TRADE_MEMORY_EUPHORIC_CHASE_PENALTY = float(
    os.getenv("TRADE_MEMORY_EUPHORIC_CHASE_PENALTY", "0.03") or 0.03
)
TRADE_MEMORY_BEAR_CALM_CONT_BONUS = float(
    os.getenv("TRADE_MEMORY_BEAR_CALM_CONT_BONUS", "0.01") or 0.01
)
CIRCUIT_ERROR_WINDOW_S = float(os.getenv("CIRCUIT_ERROR_WINDOW_S", "600") or 600)
CIRCUIT_ERROR_THRESHOLD = int(os.getenv("CIRCUIT_ERROR_THRESHOLD", "5") or 5)
CIRCUIT_ENTRY_PAUSE_S = float(os.getenv("CIRCUIT_ENTRY_PAUSE_S", "900") or 900)
SIGNAL_STARVATION_CYCLES = int(os.getenv("SIGNAL_STARVATION_CYCLES", "8") or 8)
API_DEGRADED_REMAINING_THRESHOLD = int(os.getenv("API_DEGRADED_REMAINING_THRESHOLD", "25") or 25)
POSITION_HEALTH_ALERT_BELOW = float(os.getenv("POSITION_HEALTH_ALERT_BELOW", "0.42") or 0.42)
POSITION_HEALTH_SPREAD_WARN = float(os.getenv("POSITION_HEALTH_SPREAD_WARN", "0.015") or 0.015)

# ── Behavioral intelligence / learning telemetry (additive; default conservative) ──
BEHAVIOR_INTELLIGENCE_ENABLED = os.getenv(
    "BEHAVIOR_INTELLIGENCE_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
BEHAVIOR_MEMORY_CYCLES_PER_PAIR = int(os.getenv("BEHAVIOR_MEMORY_CYCLES_PER_PAIR", "20") or 20)
BEHAVIOR_MEMORY_DISK_PERSIST_ENABLED = os.getenv(
    "BEHAVIOR_MEMORY_DISK_PERSIST_ENABLED", "0"
).strip().lower() in ("1", "true", "yes", "on")
BEHAVIOR_MEMORY_FLUSH_INTERVAL_S = float(os.getenv("BEHAVIOR_MEMORY_FLUSH_INTERVAL_S", "120") or 120)
MISSED_OPPORTUNITY_TRACKING_ENABLED = os.getenv(
    "MISSED_OPPORTUNITY_TRACKING_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
MISSED_OPP_TP_PCT = float(os.getenv("MISSED_OPP_TP_PCT", "1.25") or 1.25)
MISSED_OPP_SL_PCT = float(os.getenv("MISSED_OPP_SL_PCT", "0.9") or 0.9)
ADAPTIVE_ORDERBOOK_LIQUIDITY_ENABLED = os.getenv(
    "ADAPTIVE_ORDERBOOK_LIQUIDITY_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
ADAPTIVE_LIQ_SPREAD_REF_PCT = float(os.getenv("ADAPTIVE_LIQ_SPREAD_REF_PCT", "0.35") or 0.35)
ADAPTIVE_LIQ_MEME_STRICT_MULT = float(os.getenv("ADAPTIVE_LIQ_MEME_STRICT_MULT", "1.22") or 1.22)
ADAPTIVE_LIQ_MAJOR_RELAX_MULT = float(os.getenv("ADAPTIVE_LIQ_MAJOR_RELAX_MULT", "0.88") or 0.88)
ADAPTIVE_LIQ_TRAP_MULT = float(os.getenv("ADAPTIVE_LIQ_TRAP_MULT", "0.85") or 0.85)
# Adaptive liquidity thresholds — exchange-aware
# Bybit: all values in USDT (÷16,300 from IDR equivalents)
# Indodax: all values in IDR
OB_MIN_BID_VOL_QUOTE           = _env_float("OB_MIN_BID_VOL_QUOTE", "OB_MIN_BID_VOL_IDR", "20")      # 20 USDT
ADAPTIVE_LIQ_EQUITY_REF_QUOTE  = _env_float("ADAPTIVE_LIQ_EQUITY_REF_QUOTE", "ADAPTIVE_LIQ_EQUITY_REF_IDR", "500")    # 500 USDT
ADAPTIVE_LIQ_FLOOR_QUOTE       = _env_float("ADAPTIVE_LIQ_FLOOR_QUOTE", "ADAPTIVE_LIQ_FLOOR_IDR", "8")        # 8 USDT
ADAPTIVE_LIQ_CEILING_QUOTE     = _env_float("ADAPTIVE_LIQ_CEILING_QUOTE", "ADAPTIVE_LIQ_CEILING_IDR", "60")      # 60 USDT
ADAPTIVE_LIQ_PERSONALITY_MAJOR_MULT = float(
    os.getenv("ADAPTIVE_LIQ_PERSONALITY_MAJOR_MULT", "0.92") or 0.92
)
ADAPTIVE_LIQ_PERSONALITY_MEME_MULT = float(
    os.getenv("ADAPTIVE_LIQ_PERSONALITY_MEME_MULT", "1.18") or 1.18
)
# P-6 PATCH: enable online learning by default ("0" → "1").
# Previously 1 768 shadow closes produced zero real-time adjustments because
# this flag was off.  Caps are also raised so the feedback signal has
# meaningful amplitude:  trap_soft_cap 0.012→0.025, cont range 0.93-1.06→0.88-1.10.
ONLINE_LEARNING_APPLY_ADJUSTMENTS = os.getenv(
    "ONLINE_LEARNING_APPLY_ADJUSTMENTS", "1"
).strip().lower() in ("1", "true", "yes", "on")
ONLINE_LEARNING_TRAP_SOFT_CAP = float(os.getenv("ONLINE_LEARNING_TRAP_SOFT_CAP", "0.025") or 0.025)
ONLINE_LEARNING_CONT_PEN_MULT_MIN = float(
    os.getenv("ONLINE_LEARNING_CONT_PEN_MULT_MIN", "0.88") or 0.88
)
ONLINE_LEARNING_CONT_PEN_MULT_MAX = float(
    os.getenv("ONLINE_LEARNING_CONT_PEN_MULT_MAX", "1.10") or 1.10
)
ONLINE_LEARNING_CONT_MULT_STEP = float(os.getenv("ONLINE_LEARNING_CONT_MULT_STEP", "0.015") or 0.015)
ONLINE_LEARNING_TRAP_SOFT_STEP = float(os.getenv("ONLINE_LEARNING_TRAP_SOFT_STEP", "0.004") or 0.004)

# ══════════════════════════════════════════════════════
# SHADOW ML  (paper learning / observation — NEVER executes orders)
# SHADOW_ML_ENABLED unset → ON in live mode, OFF in paper (set SHADOW_ML_ENABLED=false to force off).
_SHM_RAW = os.getenv("SHADOW_ML_ENABLED", "").strip().lower()
if _SHM_RAW in ("0", "false", "no", "off"):
    SHADOW_ML_ENABLED = False
elif _SHM_RAW in ("1", "true", "yes", "on"):
    SHADOW_ML_ENABLED = True
else:
    SHADOW_ML_ENABLED = TRADING_MODE == "live" or (
        TRADING_MODE == "paper" and PAPER_SIMULATE_LIVE
    )
SHADOW_ML_BUDGET_S = float(os.getenv("SHADOW_ML_BUDGET_S", "0.04") or 0.04)
SHADOW_ML_MAX_CYCLE_MS = float(os.getenv("SHADOW_ML_MAX_CYCLE_MS", "50") or 50)
SHADOW_ML_PERSIST_EVERY_N_CYCLES = int(os.getenv("SHADOW_ML_PERSIST_EVERY_N_CYCLES", "5") or 5)
SHADOW_ML_MAX_DISK_ROWS_PER_CYCLE = int(os.getenv("SHADOW_ML_MAX_DISK_ROWS_PER_CYCLE", "8") or 8)
SHADOW_ML_FETCH_OHLCV = os.getenv("SHADOW_ML_FETCH_OHLCV", "").strip().lower() in ("1", "true", "yes")

# Shadow Lab — isolated multi-policy virtual trading (never executes live orders)
SHADOW_LAB_ENABLED = os.getenv("SHADOW_LAB_ENABLED", "1").strip().lower() in ("1", "true", "yes", "on")
SHADOW_LAB_BUDGET_S = float(
    os.getenv("SHADOW_LAB_BUDGET_S", "0.10" if _LIVE_PRIORITY_SHADOW else "0.90")
    or (0.10 if _LIVE_PRIORITY_SHADOW else 0.90)
)
# Minimum wall time reserved for dequeue/commit after lifecycle/setup (see shadow_lab.py).
SHADOW_LAB_DEQUEUE_RESERVE_S = float(
    os.getenv("SHADOW_LAB_DEQUEUE_RESERVE_S", "0.05" if _LIVE_PRIORITY_SHADOW else "0.36")
    or (0.05 if _LIVE_PRIORITY_SHADOW else 0.36)
)
SHADOW_LAB_QUEUE_CAP = int(os.getenv("SHADOW_LAB_QUEUE_CAP", "64") or 64)
# Dequeue-first: defer heavy lifecycle when queue backlog is high (shadow_lab.py).
SHADOW_LAB_DEQUEUE_FIRST = os.getenv("SHADOW_LAB_DEQUEUE_FIRST", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_LAB_LIFECYCLE_EVERY_N = int(
    os.getenv("SHADOW_LAB_LIFECYCLE_EVERY_N", "4" if _LIVE_PRIORITY_SHADOW else "2")
    or (4 if _LIVE_PRIORITY_SHADOW else 2)
)
SHADOW_LAB_LIFECYCLE_DEFER_QUEUE = int(os.getenv("SHADOW_LAB_LIFECYCLE_DEFER_QUEUE", "3") or 3)
# Defer heavy lifecycle when book is full but queue still has candidates (throughput).
SHADOW_LAB_LIFECYCLE_DEFER_CAP_FULL = os.getenv("SHADOW_LAB_LIFECYCLE_DEFER_CAP_FULL", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_LAB_ADAPTIVE_BUDGET_ENABLED = os.getenv(
    "SHADOW_LAB_ADAPTIVE_BUDGET_ENABLED",
    "0" if _LIVE_PRIORITY_SHADOW else "1",
).strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_LAB_BUDGET_QUEUE_BOOST_MAX = float(os.getenv("SHADOW_LAB_BUDGET_QUEUE_BOOST_MAX", "0.50") or 0.50)
SHADOW_LAB_BUDGET_PER_QUEUE_S = float(os.getenv("SHADOW_LAB_BUDGET_PER_QUEUE_S", "0.012") or 0.012)
SHADOW_BUDGET_BOOST_QUEUE3_S = float(os.getenv("SHADOW_BUDGET_BOOST_QUEUE3_S", "0.04") or 0.04)
SHADOW_BUDGET_BOOST_QUEUE5_S = float(os.getenv("SHADOW_BUDGET_BOOST_QUEUE5_S", "0.08") or 0.08)
# Skip shadow enqueue for pairs with proven live edge (audit P2 — CPU for exploration only).
SHADOW_SKIP_LIVE_PROVEN_PAIRS = os.getenv("SHADOW_SKIP_LIVE_PROVEN_PAIRS", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_LIVE_PROVEN_MIN_TRADES = int(os.getenv("SHADOW_LIVE_PROVEN_MIN_TRADES", "3") or 3)
SHADOW_LIVE_PROVEN_MIN_TOTAL_PNL = float(
    os.getenv("SHADOW_LIVE_PROVEN_MIN_TOTAL_PNL", "0.05") or 0.05
)
SHADOW_LIVE_PROVEN_MIN_WIN_RATE = float(
    os.getenv("SHADOW_LIVE_PROVEN_MIN_WIN_RATE", "0.65") or 0.65
)
SHADOW_LIVE_PROVEN_CACHE_S = float(os.getenv("SHADOW_LIVE_PROVEN_CACHE_S", "300") or 300)
# Dequeue reserve — minimum fraction of lab tick wall time protected for queue consumption (V2).
SHADOW_DEQUEUE_RESERVED_FRACTION = float(os.getenv("SHADOW_DEQUEUE_RESERVED_FRACTION", "0.30") or 0.30)
SHADOW_DEQUEUE_RESERVED_FRACTION_Q3 = float(os.getenv("SHADOW_DEQUEUE_RESERVED_FRACTION_Q3", "0.35") or 0.35)
SHADOW_DEQUEUE_RESERVED_FRACTION_Q5 = float(os.getenv("SHADOW_DEQUEUE_RESERVED_FRACTION_Q5", "0.40") or 0.40)
SHADOW_MIN_SHADOW_CONSUMPTION = int(os.getenv("SHADOW_MIN_SHADOW_CONSUMPTION", "1") or 1)
# STARVATION_RECOVERY_MODE — drain queue when zero_entry_cycles high (shadow_feed_gate + shadow_lab).
SHADOW_STARVATION_RECOVERY_ENABLED = os.getenv("SHADOW_STARVATION_RECOVERY_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_STARVATION_RECOVERY_ZEC = int(os.getenv("SHADOW_STARVATION_RECOVERY_ZEC", "10") or 10)
SHADOW_STARVATION_RECOVERY_MIN_QUEUE = int(os.getenv("SHADOW_STARVATION_RECOVERY_MIN_QUEUE", "1") or 1)
SHADOW_STARVATION_RECOVERY_DEQUEUE_FRACTION = float(
    os.getenv("SHADOW_STARVATION_RECOVERY_DEQUEUE_FRACTION", "0.50") or 0.50
)
SHADOW_STARVATION_RECOVERY_MAX_ENTRIES = int(
    os.getenv("SHADOW_STARVATION_RECOVERY_MAX_ENTRIES", "10") or 10
)
SHADOW_MAX_ENTRIES_QUEUE3 = int(os.getenv("SHADOW_MAX_ENTRIES_QUEUE3", "9") or 9)
SHADOW_MAX_ENTRIES_QUEUE5 = int(os.getenv("SHADOW_MAX_ENTRIES_QUEUE5", "10") or 10)
SHADOW_MAX_ENTRIES_CAP = int(os.getenv("SHADOW_MAX_ENTRIES_CAP", "12") or 12)
# Tier-2 feed gate — pause orchestration feeds when cap full + backlog (shadow_orchestration.py).
SHADOW_FEED_GATE_ENABLED = os.getenv("SHADOW_FEED_GATE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_FEED_GATE_PAUSE_QUEUE = int(os.getenv("SHADOW_FEED_GATE_PAUSE_QUEUE", "12") or 12)
SHADOW_FEED_GATE_RANKED_QUEUE = int(os.getenv("SHADOW_FEED_GATE_RANKED_QUEUE", "6") or 6)
SHADOW_FEED_GATE_REDUCE_CAP = int(os.getenv("SHADOW_FEED_GATE_REDUCE_CAP", "5") or 5)
SHADOW_FEED_GATE_WATCHLIST_QUEUE = int(os.getenv("SHADOW_FEED_GATE_WATCHLIST_QUEUE", "8") or 8)
SHADOW_QUEUE_DEDUP_ENABLED = os.getenv("SHADOW_QUEUE_DEDUP_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_PAIR_LOCK_TTL_S = float(os.getenv("SHADOW_PAIR_LOCK_TTL_S", "120") or 120)
SHADOW_RUNTIME_RESTORE_ENABLED = os.getenv("SHADOW_RUNTIME_RESTORE_ENABLED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_ORCH_PERSIST_ENABLED = os.getenv("SHADOW_ORCH_PERSIST_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Performance / runtime integrity — exchange-aware
# Bybit: response lebih cepat, timeout bisa lebih ketat, budget lebih besar
PAIR_ANALYSIS_TIMEOUT_S = float(
    os.getenv(
        "PAIR_ANALYSIS_TIMEOUT_S",
        "25.0" if _EXCHANGE_MODE == "binance" else "2.5",
    )
    or (25.0 if _EXCHANGE_MODE == "binance" else 2.5)
)
# Parallel live watchlist screening — monitor + screen many pairs in one cycle wall-clock.
# Binance: keep workers low (3) — 8 workers caused 429/418 IP bans at ~72 pairs/cycle.
PAIR_SCREEN_PARALLEL_ENABLED = os.getenv("PAIR_SCREEN_PARALLEL_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
import os as _os

_CPU_N = max(4, int(_os.cpu_count() or 10))
_SCREEN_AUTO = str(max(4, min(12, _CPU_N - 2)))
_PAIR_SCREEN_WORKERS_DEFAULT = _SCREEN_AUTO if _EXCHANGE_MODE == "binance" else "6"
_PAIR_SCREEN_WORKERS_MAX = _SCREEN_AUTO if _EXCHANGE_MODE == "binance" else "10"
PAIR_SCREEN_PARALLEL_WORKERS = int(
    os.getenv(
        "PAIR_SCREEN_PARALLEL_WORKERS",
        _PAIR_SCREEN_WORKERS_DEFAULT,
    )
    or _PAIR_SCREEN_WORKERS_DEFAULT
)
PAIR_SCREEN_PARALLEL_MAX_WORKERS = int(
    os.getenv(
        "PAIR_SCREEN_PARALLEL_MAX_WORKERS",
        _PAIR_SCREEN_WORKERS_MAX,
    )
    or _PAIR_SCREEN_WORKERS_MAX
)
PAIR_SCREEN_PARALLEL_STAGGER_MS = float(
    os.getenv(
        "PAIR_SCREEN_PARALLEL_STAGGER_MS",
        "80" if _EXCHANGE_MODE == "binance" else "0",
    )
    or ("80" if _EXCHANGE_MODE == "binance" else "0")
)
PAIR_SCREEN_PARALLEL_MAX_WALL_S = float(
    os.getenv(
        "PAIR_SCREEN_PARALLEL_MAX_WALL_S",
        "130" if _EXCHANGE_MODE == "binance" else "30",
    )
    or ("130" if _EXCHANGE_MODE == "binance" else "30")
)
# Cap live consensus screening per cycle (Binance REST budget + timeout wall).
LIVE_CONSENSUS_SCREEN_MAX_PAIRS = int(
    os.getenv(
        "LIVE_CONSENSUS_SCREEN_MAX_PAIRS",
        "48" if _EXCHANGE_MODE == "binance" else "48",
    )
    or ("48" if _EXCHANGE_MODE == "binance" else "48")
)
LIVE_CONSENSUS_SCREEN_ROTATE = os.getenv(
    "LIVE_CONSENSUS_SCREEN_ROTATE", "1"
).strip().lower() in ("1", "true", "yes", "on")
# Stop pair batch once this many ranking candidates qualify (0=disabled).
SCREEN_EARLY_ABORT_QUALIFIED = int(os.getenv("SCREEN_EARLY_ABORT_QUALIFIED", "12") or 12)
SCANNER_STAGE_MAX_S       = float(os.getenv("SCANNER_STAGE_MAX_S",       "60")  or 60)   # (was 90)
SCANNER_STAGE2_DEADLINE_S = float(
    os.getenv(
        "SCANNER_STAGE2_DEADLINE_S",
        "14" if _LIVE_PRIORITY_SHADOW else "20",
    ) or (14 if _LIVE_PRIORITY_SHADOW else 20)
)
CYCLE_MAX_DURATION_S      = float(os.getenv("CYCLE_MAX_DURATION_S",      "150")  or 150)   # Binance screening wall

# PERBAIKAN-Y2: jumlah worker fetch OHLCV paralel di stage2 scanner.
# Diukur pada Mac Mini (41 pair, 2 TF): serial 10,78 s vs paralel-4 4,04 s
# (2,67x). workers 6 -> 3,02 s dan 8 -> 3,39 s LEBIH LAMBAT (GIL).
# Hanya FETCH yang paralel; logika keputusan tetap serial.
SCANNER_STAGE2_FETCH_WORKERS = int(
    os.getenv("SCANNER_STAGE2_FETCH_WORKERS", "4") or 4
)

# PERBAIKAN-AB2: worker fetch ticker+orderbook paralel di loop_rank stage2.
# Terukur (41 pair): fetch_ticker serial 8,40 s vs paralel-6 0,76 s (11x).
# get_orderbook_metrics serial 18,45 s -> ikut terparalelkan.
SCANNER_LOOPRANK_FETCH_WORKERS = int(
    os.getenv("SCANNER_LOOPRANK_FETCH_WORKERS", "6") or 6
)


# Screening performance audit + hierarchical pre-filter (zero REST stage-1)
SCREENING_PERF_ENABLED = os.getenv("SCREENING_PERF_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
SCREENING_PERF_LOG_EVERY_PAIR = os.getenv("SCREENING_PERF_LOG_EVERY_PAIR", "0").strip().lower() in (
    "1", "true", "yes", "on",
)
SCREENING_PERF_SLOW_PAIR_MS = float(os.getenv("SCREENING_PERF_SLOW_PAIR_MS", "3000") or 3000)
SCREENING_PERF_SUMMARY_EVERY_N = int(os.getenv("SCREENING_PERF_SUMMARY_EVERY_N", "5") or 5)
HIERARCHICAL_SCREEN_ENABLED = os.getenv("HIERARCHICAL_SCREEN_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
SCREENING_OHLCV_PREWARM = os.getenv("SCREENING_OHLCV_PREWARM", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
HIER_MIN_ABS_CHANGE_PCT = float(os.getenv("HIER_MIN_ABS_CHANGE_PCT", "0.20") or 0.20)
HIER_MAX_ABS_CHANGE_PCT = float(os.getenv("HIER_MAX_ABS_CHANGE_PCT", "25") or 25)
RUNTIME_PERSIST_DEBOUNCE_S = float(os.getenv("RUNTIME_PERSIST_DEBOUNCE_S", "8") or 8)
RUNTIME_PERSIST_FORCE_EVERY_S = float(os.getenv("RUNTIME_PERSIST_FORCE_EVERY_S", "90") or 90)
# Single-runtime authority — one live bot process owns locks and writes
DEV_SAFE_MODE = os.getenv("DEV_SAFE_MODE", "0").strip().lower() in ("1", "true", "yes", "on")
RUNTIME_LOCK_STALE_SECONDS = float(os.getenv("RUNTIME_LOCK_STALE_SECONDS", "7200") or 7200)
RUNTIME_AUTHORITY_ENFORCE = os.getenv("RUNTIME_AUTHORITY_ENFORCE", "1").strip().lower() not in (
    "0",
    "false",
    "no",
    "off",
)
SHADOW_MTM_STALE_MARK_S = float(os.getenv("SHADOW_MTM_STALE_MARK_S", "90") or 90)
SHADOW_MTM_MAX_FETCHES = int(
    os.getenv("SHADOW_MTM_MAX_FETCHES", "12" if _LIVE_PRIORITY_SHADOW else "24")
    or (12 if _LIVE_PRIORITY_SHADOW else 24)
)
# 0 = disabled (default); was accidentally running synthetic every cycle when 0
SHADOW_ORCH_SYNTHETIC_EVERY_N = int(os.getenv("SHADOW_ORCH_SYNTHETIC_EVERY_N", "0") or 0)
# Synthetic isolation (0 = disabled in production; diagnostics use synthetic_runtime.json only)
SYNTHETIC_MIN_VALID_PRICE_QUOTE = _env_float("SYNTHETIC_MIN_VALID_PRICE_QUOTE", "SYNTHETIC_MIN_VALID_PRICE_IDR", "1000")
SYNTHETIC_RUNTIME_MAX_ENTRIES = int(os.getenv("SYNTHETIC_RUNTIME_MAX_ENTRIES", "64") or 64)
# Adaptive learning phases: A=expectancy persist, B=+ranking/confidence, C=full adaptive
ADAPTIVE_LEARNING_PHASE = str(os.getenv("ADAPTIVE_LEARNING_PHASE", "A") or "A").upper()
MAX_EXPECTANCY_DELTA_PER_TRADE = float(os.getenv("MAX_EXPECTANCY_DELTA_PER_TRADE", "0.15") or 0.15)
SHADOW_MAX_RETURN_PCT_SANITY = float(os.getenv("SHADOW_MAX_RETURN_PCT_SANITY", "50.0") or 50.0)
# Historical memory sanitizer — quarantine corrupted learning on startup/restore
HISTORICAL_MEMORY_SANITIZER_ENABLED = os.getenv(
    "HISTORICAL_MEMORY_SANITIZER_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
HISTORICAL_MEMORY_SANITIZER_ON_LOAD = os.getenv(
    "HISTORICAL_MEMORY_SANITIZER_ON_LOAD", "0"
).strip().lower() in ("1", "true", "yes", "on")
# Skip heavy sanitizer during startup restore — run deferred after cycle 5 instead
HISTORICAL_MEMORY_SANITIZER_DEFER_ON_STARTUP = os.getenv(
    "HISTORICAL_MEMORY_SANITIZER_DEFER_ON_STARTUP", "1"
).strip().lower() in ("1", "true", "yes", "on")
HISTORICAL_MEMORY_SANITIZER_DEFER_CYCLE = int(
    os.getenv("HISTORICAL_MEMORY_SANITIZER_DEFER_CYCLE", "5") or 5
)
HISTORICAL_MAX_MFE_MAE_PCT = float(os.getenv("HISTORICAL_MAX_MFE_MAE_PCT", "100") or 100)
# Governance dedup — one flow log per pair/cycle/stage
GOVERNANCE_DEDUP_ENABLED = os.getenv("GOVERNANCE_DEDUP_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Throttle runtime persistence (survives restart)
SHADOW_THROTTLE_PERSIST_ENABLED = os.getenv(
    "SHADOW_THROTTLE_PERSIST_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_ORCH_BUDGET_S = float(
    os.getenv("SHADOW_ORCH_BUDGET_S", "0.50" if _LIVE_PRIORITY_SHADOW else "4.5")
    or (0.50 if _LIVE_PRIORITY_SHADOW else 4.5)
)
SHADOW_ORCH_LEARNING_RESERVE_S = float(
    os.getenv(
        "SHADOW_ORCH_LEARNING_RESERVE_S",
        "0.4" if _LIVE_PRIORITY_SHADOW else "1.5",
    )
    or (0.4 if _LIVE_PRIORITY_SHADOW else 1.5)
)
SHADOW_ORCH_RANKED_MAX_S = float(os.getenv("SHADOW_ORCH_RANKED_MAX_S", "1.6") or 1.6)
SHADOW_ORCH_RANKED_EVERY_N = int(
    os.getenv("SHADOW_ORCH_RANKED_EVERY_N", "4" if _LIVE_PRIORITY_SHADOW else "2")
    or (4 if _LIVE_PRIORITY_SHADOW else 2)
)
SHADOW_FEED_GATE_KEEP_LEARNING_ON_STARVATION = os.getenv(
    "SHADOW_FEED_GATE_KEEP_LEARNING_ON_STARVATION", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_ORCH_SKIP_PERSIST_EVERY_CYCLE = os.getenv(
    "SHADOW_ORCH_SKIP_PERSIST_EVERY_CYCLE", "0"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_EXPLORATION_EXCLUDE_TOP_RECYCLED = os.getenv(
    "SHADOW_EXPLORATION_EXCLUDE_TOP_RECYCLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_EXPLORATION_BOOST_TOP_GAINERS = os.getenv(
    "SHADOW_EXPLORATION_BOOST_TOP_GAINERS", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_LAB_PERSIST_EVERY = int(os.getenv("SHADOW_LAB_PERSIST_EVERY", "3") or 3)
# SHADOW_INITIAL_CAPITAL — exchange-aware
# Bybit: 10.000 USDT virtual capital
# Indodax: 100.000.000 IDR virtual capital
SHADOW_INITIAL_CAPITAL_QUOTE = _env_float("SHADOW_INITIAL_CAPITAL_QUOTE", "SHADOW_INITIAL_CAPITAL_IDR", "10000")   # USDT
# Forensic accounting — freeze learning updates while validating capital math
ACCOUNTING_FORENSIC_MODE = os.getenv("ACCOUNTING_FORENSIC_MODE", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# PATCH C (2026-06-02): Auto-repair corrupted cash_quote on every store load.
# Enabled by default to repair existing portfolios drained by stall_recovery bug.
# Set to "0" via env var once cash balances are confirmed stable (after ~48h).
SHADOW_CASH_REPAIR_ON_LOAD = os.getenv("SHADOW_CASH_REPAIR_ON_LOAD", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_ACCOUNTING_CORRUPTION_EQUITY_MULT = float(
    os.getenv("SHADOW_ACCOUNTING_CORRUPTION_EQUITY_MULT", "5.0") or 5.0
)
SHADOW_ACCOUNTING_CORRUPTION_MAX_TRADES = int(
    os.getenv("SHADOW_ACCOUNTING_CORRUPTION_MAX_TRADES", "20") or 20
)
SHADOW_ACCOUNTING_MAX_PROFIT_FACTOR = float(
    os.getenv("SHADOW_ACCOUNTING_MAX_PROFIT_FACTOR", "20.0") or 20.0
)
SHADOW_ACCOUNTING_MAX_EXPECTANCY_FRAC = float(
    os.getenv("SHADOW_ACCOUNTING_MAX_EXPECTANCY_FRAC", "0.5") or 0.5
)
SHADOW_ACCOUNTING_MAX_NOTIONAL_QUOTE = _env_float("SHADOW_ACCOUNTING_MAX_NOTIONAL_QUOTE", "SHADOW_ACCOUNTING_MAX_NOTIONAL_IDR", "0")  # 0 = derive from initial × SHADOW_MAX_NOTIONAL_PCT_PER_TRADE × 2
SHADOW_ACCOUNTING_MAX_EXIT_CREDIT_QUOTE = _env_float("SHADOW_ACCOUNTING_MAX_EXIT_CREDIT_QUOTE", "SHADOW_ACCOUNTING_MAX_EXIT_CREDIT_IDR", "0")  # 0 = initial × 2
SHADOW_ACCOUNTING_MAX_CASH_MULT = float(
    os.getenv("SHADOW_ACCOUNTING_MAX_CASH_MULT", "3.0") or 3.0
)
# Shadow virtual book — independent of live MAX_OPEN_POSITIONS / compression caps
SHADOW_MAX_TOTAL_POSITIONS = int(os.getenv("SHADOW_MAX_TOTAL_POSITIONS", "65") or 65)
SHADOW_MAX_POSITIONS_PER_POLICY = int(os.getenv("SHADOW_MAX_POSITIONS_PER_POLICY", "10") or 10)
# Per-policy slot override. Sum = 65 = SHADOW_MAX_TOTAL_POSITIONS.
SHADOW_POLICY_MAX_POSITIONS = {
    "ADAPTIVE_ML":      16,
    "BALANCED":         16,
    "CONSERVATIVE":      9,
    "MEAN_REVERSION":    8,
    "BREAKOUT_HUNTER":   9,
    "MOMENTUM_HUNTER":   7,
}
# ── Parking tower: production caps + basement exploration layer ──
SHADOW_BASEMENT_ENABLED = os.getenv("SHADOW_BASEMENT_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_BASEMENT_MAX_POSITIONS = int(os.getenv("SHADOW_BASEMENT_MAX_POSITIONS", "20") or 20)
SHADOW_BASEMENT_SIZE_MULT = float(os.getenv("SHADOW_BASEMENT_SIZE_MULT", "0.25") or 0.25)
# V2 research layer: all policies unless SHADOW_BASEMENT_ALLOWED_POLICIES is narrowed
SHADOW_BASEMENT_ALL_POLICIES = os.getenv("SHADOW_BASEMENT_ALL_POLICIES", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_BASEMENT_SIZE_MULT_POSITIVE = float(
    os.getenv("SHADOW_BASEMENT_SIZE_MULT_POSITIVE", "0.25") or 0.25
)
SHADOW_BASEMENT_SIZE_MULT_NEGATIVE = float(
    os.getenv("SHADOW_BASEMENT_SIZE_MULT_NEGATIVE", "0.10") or 0.10
)
SHADOW_BASEMENT_RESEARCH_V2 = os.getenv("SHADOW_BASEMENT_RESEARCH_V2", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_BASEMENT_MIN_EXPECTANCY = float(
    os.getenv("SHADOW_BASEMENT_MIN_EXPECTANCY", "-999") or -999
)
_basement_pol_raw = os.getenv(
    "SHADOW_BASEMENT_ALLOWED_POLICIES",
    "",
).strip()
SHADOW_BASEMENT_ALLOWED_POLICIES = tuple(
    p.strip() for p in _basement_pol_raw.split(",") if p.strip()
)
SHADOW_BASEMENT_MIN_SAMPLES = int(os.getenv("SHADOW_BASEMENT_MIN_SAMPLES", "20") or 20)
SHADOW_PROMOTION_MIN_SAMPLES = int(os.getenv("SHADOW_PROMOTION_MIN_SAMPLES", "20") or 20)
SHADOW_PROMOTION_EXPECTANCY = float(os.getenv("SHADOW_PROMOTION_EXPECTANCY", "0") or 0)
SHADOW_PROMOTION_PF = float(os.getenv("SHADOW_PROMOTION_PF", "1.05") or 1.05)
SHADOW_DEMOTION_MIN_SAMPLES = int(os.getenv("SHADOW_DEMOTION_MIN_SAMPLES", "50") or 50)
SHADOW_DEMOTION_EXPECTANCY = float(os.getenv("SHADOW_DEMOTION_EXPECTANCY", "-0.02") or -0.02)
SHADOW_DEMOTION_PF = float(os.getenv("SHADOW_DEMOTION_PF", "0.90") or 0.90)
SHADOW_PARKING_FORENSIC_EVERY_N = int(
    os.getenv("SHADOW_PARKING_FORENSIC_EVERY_N", "100") or 100
)
# ── SHADOW LEARNING V3: dynamic parking tower + epoch memory ──
BASEMENT_BASE_CAP = int(os.getenv("BASEMENT_BASE_CAP", "20") or 20)
BASEMENT_STEP = int(os.getenv("BASEMENT_STEP", "10") or 10)
BASEMENT_MAX_CAP = int(os.getenv("BASEMENT_MAX_CAP", "60") or 60)
SHADOW_BASEMENT_DYNAMIC_ENABLED = os.getenv(
    "SHADOW_BASEMENT_DYNAMIC_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_BASEMENT_EXPAND_ZERO_ENTRY_CYCLES = int(
    os.getenv("SHADOW_BASEMENT_EXPAND_ZERO_ENTRY_CYCLES", "100") or 100
)
SHADOW_BASEMENT_EXPAND_NO_RESEARCH_CYCLES = int(
    os.getenv("SHADOW_BASEMENT_EXPAND_NO_RESEARCH_CYCLES", "200") or 200
)
SHADOW_BASEMENT_ROTATION_EVERY_N = int(
    os.getenv("SHADOW_BASEMENT_ROTATION_EVERY_N", "50") or 50
)
SHADOW_BASEMENT_RECYCLE_OCCUPANCY_PCT = float(
    os.getenv("SHADOW_BASEMENT_RECYCLE_OCCUPANCY_PCT", "0.90") or 0.90
)
SHADOW_BASEMENT_RECYCLE_MIN_SAMPLES = int(
    os.getenv("SHADOW_BASEMENT_RECYCLE_MIN_SAMPLES", "100") or 100
)
SHADOW_MODEL_EPOCH = int(os.getenv("SHADOW_MODEL_EPOCH", "2") or 2)
SHADOW_EPOCH_CURRENT_WEIGHT = float(os.getenv("SHADOW_EPOCH_CURRENT_WEIGHT", "1.0") or 1.0)
SHADOW_EPOCH_LEGACY_WEIGHT = float(os.getenv("SHADOW_EPOCH_LEGACY_WEIGHT", "0.10") or 0.10)
SHADOW_NEW_PAIR_PRIORITY_SAMPLES = int(
    os.getenv("SHADOW_NEW_PAIR_PRIORITY_SAMPLES", "20") or 20
)
SHADOW_NEW_PAIR_PRIORITY_BONUS = float(
    os.getenv("SHADOW_NEW_PAIR_PRIORITY_BONUS", "0.35") or 0.35
)
SHADOW_ACCOUNTING_AUTO_REPAIR_DELTA = float(
    os.getenv("SHADOW_ACCOUNTING_AUTO_REPAIR_DELTA", "0.50") or 0.50
)
SHADOW_ACCOUNTING_AUTO_REPAIR_ENABLED = os.getenv(
    "SHADOW_ACCOUNTING_AUTO_REPAIR_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
# ── SHADOW LEARNING V4.5 — Knowledge Quality Engine ──
SHADOW_KNOWLEDGE_QUALITY_ENABLED = os.getenv(
    "SHADOW_KNOWLEDGE_QUALITY_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_MIN_SAMPLES_PER_PAIR = int(os.getenv("SHADOW_MIN_SAMPLES_PER_PAIR", "50") or 50)
SHADOW_OVERSAMPLE_PAIR_THRESHOLD = int(
    os.getenv("SHADOW_OVERSAMPLE_PAIR_THRESHOLD", "200") or 200
)
SHADOW_OVERSAMPLE_PENALTY_SCALE = float(
    os.getenv("SHADOW_OVERSAMPLE_PENALTY_SCALE", "400") or 400
)
SHADOW_OVERSAMPLE_MAX_PENALTY = float(
    os.getenv("SHADOW_OVERSAMPLE_MAX_PENALTY", "0.45") or 0.45
)
SHADOW_DIVERSITY_PRIORITY_BONUS = float(
    os.getenv("SHADOW_DIVERSITY_PRIORITY_BONUS", "0.40") or 0.40
)
SHADOW_PRIORITY_ALPHA_WEIGHT = float(
    os.getenv("SHADOW_PRIORITY_ALPHA_WEIGHT", "0.6") or 0.6
)
SHADOW_PRIORITY_NOVELTY_WEIGHT = float(
    os.getenv("SHADOW_PRIORITY_NOVELTY_WEIGHT", "0.4") or 0.4
)
SHADOW_REGIME_MIN_SAMPLES = int(os.getenv("SHADOW_REGIME_MIN_SAMPLES", "5") or 5)
SHADOW_SATURATION_WINDOW = int(os.getenv("SHADOW_SATURATION_WINDOW", "100") or 100)
SHADOW_SATURATION_EXP_DRIFT = float(
    os.getenv("SHADOW_SATURATION_EXP_DRIFT", "0.002") or 0.002
)
SHADOW_SATURATION_PF_DRIFT = float(
    os.getenv("SHADOW_SATURATION_PF_DRIFT", "0.02") or 0.02
)
SHADOW_SATURATION_WR_DRIFT = float(
    os.getenv("SHADOW_SATURATION_WR_DRIFT", "0.01") or 0.01
)
SHADOW_SATURATION_PRIORITY_MULT = float(
    os.getenv("SHADOW_SATURATION_PRIORITY_MULT", "0.70") or 0.70
)
SHADOW_BASEMENT_QUOTA_ALPHA = float(
    os.getenv("SHADOW_BASEMENT_QUOTA_ALPHA", "0.40") or 0.40
)
SHADOW_BASEMENT_QUOTA_NOVEL = float(
    os.getenv("SHADOW_BASEMENT_QUOTA_NOVEL", "0.40") or 0.40
)
SHADOW_BASEMENT_QUOTA_REGIME = float(
    os.getenv("SHADOW_BASEMENT_QUOTA_REGIME", "0.20") or 0.20
)
SHADOW_LEARNING_EFFICIENCY_EVERY_N = int(
    os.getenv("SHADOW_LEARNING_EFFICIENCY_EVERY_N", "100") or 100
)
# ── V3.1 Critical reliability ──
SHADOW_STARTUP_RECONCILE_ENABLED = os.getenv(
    "SHADOW_STARTUP_RECONCILE_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_SLOT_RECOVERY_ENABLED = os.getenv(
    "SHADOW_SLOT_RECOVERY_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_SLOT_RECOVERY_ZERO_ENTRY_CYCLES = int(
    os.getenv("SHADOW_SLOT_RECOVERY_ZERO_ENTRY_CYCLES", "100") or 100
)
SHADOW_SLOT_RECOVERY_RESEARCH_FAIL_CYCLES = int(
    os.getenv("SHADOW_SLOT_RECOVERY_RESEARCH_FAIL_CYCLES", "100") or 100
)
SHADOW_STATE_HEALTH_EVERY_N = int(
    os.getenv("SHADOW_STATE_HEALTH_EVERY_N", "100") or 100
)
_SHADOW_NOTIONAL_PCT_DEFAULT = "0.05" if _EXCHANGE_MODE == "binance" else "0.025"
SHADOW_MAX_NOTIONAL_PCT_PER_TRADE = float(
    os.getenv("SHADOW_MAX_NOTIONAL_PCT_PER_TRADE", _SHADOW_NOTIONAL_PCT_DEFAULT)
    or _SHADOW_NOTIONAL_PCT_DEFAULT
)
SHADOW_MAX_DEPLOYED_PCT = float(os.getenv("SHADOW_MAX_DEPLOYED_PCT", "0.92") or 0.92)
# Shadow portfolio rotation — replace weak positions when book is full (never blocks live)
SHADOW_ROTATION_ENABLED = os.getenv("SHADOW_ROTATION_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# When book is full but queue has candidates, try one rotation from best queued snap
SHADOW_QUEUE_PRESSURE_ROTATION = os.getenv("SHADOW_QUEUE_PRESSURE_ROTATION", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Cap-pressure learning (shadow-only): relax rotation/enqueue when few slots remain
SHADOW_CAP_PRESSURE_THRESHOLD = int(os.getenv("SHADOW_CAP_PRESSURE_THRESHOLD", "5") or 5)
SHADOW_CAP_PRESSURE_MIN_INCOMING_SCORE = float(
    os.getenv("SHADOW_CAP_PRESSURE_MIN_INCOMING_SCORE", "1.20") or 1.20
)
# When cap_rem=0 — allow weaker incoming candidates to trigger rotation (balanced learning)
SHADOW_CAP_PRESSURE_MIN_INCOMING_SCORE_FULL = float(
    os.getenv("SHADOW_CAP_PRESSURE_MIN_INCOMING_SCORE_FULL", "1.05") or 1.05
)
SHADOW_CAP_PRESSURE_MIN_SCORE_DELTA = float(
    os.getenv("SHADOW_CAP_PRESSURE_MIN_SCORE_DELTA", "0.05") or 0.05
)
SHADOW_CAP_PRESSURE_MIN_HOLD_S = float(os.getenv("SHADOW_CAP_PRESSURE_MIN_HOLD_S", "60") or 60)
SHADOW_CAP_PRESSURE_ROTATE_ALL_VICTIMS = os.getenv(
    "SHADOW_CAP_PRESSURE_ROTATE_ALL_VICTIMS", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_CAP_PRESSURE_ALLOW_OPEN_PAIR_ENQUEUE = os.getenv(
    "SHADOW_CAP_PRESSURE_ALLOW_OPEN_PAIR_ENQUEUE", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_CAP_PRESSURE_RESOLVE_ON_DEQUEUE = os.getenv(
    "SHADOW_CAP_PRESSURE_RESOLVE_ON_DEQUEUE", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_CAP_PRESSURE_RELAX_REJECT_MEMORY = os.getenv(
    "SHADOW_CAP_PRESSURE_RELAX_REJECT_MEMORY", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_ROTATION_MIN_INCOMING_SCORE = float(
    os.getenv("SHADOW_ROTATION_MIN_INCOMING_SCORE", "2.80") or 2.80
)
SHADOW_ROTATION_MIN_SCORE_DELTA = float(
    os.getenv("SHADOW_ROTATION_MIN_SCORE_DELTA", "0.15") or 0.15
)
SHADOW_ROTATION_MAX_PER_CYCLE = int(os.getenv("SHADOW_ROTATION_MAX_PER_CYCLE", "4") or 4)
SHADOW_ROTATION_EXPLORATORY_VICTIMS_ONLY = os.getenv(
    "SHADOW_ROTATION_EXPLORATORY_VICTIMS_ONLY", "1"
).strip().lower() in ("1", "true", "yes", "on")
# Live execution must never be blocked by shadow portfolio caps (telemetry-only shadow cap check)
GOVERNANCE_SHADOW_PORTFOLIO_CAP_HARD = os.getenv(
    "GOVERNANCE_SHADOW_PORTFOLIO_CAP_HARD", "0"
).strip().lower() in ("1", "true", "yes", "on")
# Risk compression uses current drawdown, not stale historical peak DD
SHADOW_DD_USE_CURRENT_FOR_COMPRESSION = os.getenv(
    "SHADOW_DD_USE_CURRENT_FOR_COMPRESSION", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_DD_METRIC_CAP_PCT = float(os.getenv("SHADOW_DD_METRIC_CAP_PCT", "95.0") or 95.0)
# ── Trend follower simplification (high conviction only; default ON) ──
# Indicators are score modifiers only — no btc/mq/regime hard vetoes (catastrophic excepted)
INDICATORS_SOFT_ONLY = os.getenv("INDICATORS_SOFT_ONLY", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
EXECUTION_SOFT_SIZE_FLOOR = float(os.getenv("EXECUTION_SOFT_SIZE_FLOOR", "0.25") or 0.25)
STRATEGY_BTC_BULLISH_SCORE_BONUS = float(os.getenv("STRATEGY_BTC_BULLISH_SCORE_BONUS", "0.5") or 0.5)
# Reduced from -1.0 to -0.5: a -1.0 blanket penalty in TRENDING regime was
# causing the live score gate to starve (pairs scoring 3.7-3.9 still failed
# the 3.80 TRENDING threshold). -0.5 preserves meaningful caution while
# allowing genuinely good setups to pass under mild bearish BTC conditions.
STRATEGY_BTC_BEARISH_SCORE_PENALTY = float(os.getenv("STRATEGY_BTC_BEARISH_SCORE_PENALTY", "-0.5") or -0.5)
STRATEGY_BTC_BEARISH_SIZE_MULT = float(os.getenv("STRATEGY_BTC_BEARISH_SIZE_MULT", "0.5") or 0.5)
STRATEGY_TREND_FOLLOWER_MODE = os.getenv("STRATEGY_TREND_FOLLOWER_MODE", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# TREND strategy is skipped in TRENDING regimes;
# CONSENSUS + EARLY_MOMENTUM remain allowed via pipeline / affinity routing.
SKIP_TREND_STRATEGY_ENABLED = os.getenv("SKIP_TREND_STRATEGY_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SKIP_TREND_STRATEGY_REGIMES = os.getenv(
    "SKIP_TREND_STRATEGY_REGIMES", "TRENDING,TRENDING_VOLATILE"
).strip()
STRATEGY_ACTIVE_SHADOW_POLICIES = ("MOMENTUM_HUNTER", "BREAKOUT_HUNTER")
STRATEGY_STAGED_MULTI_POLICY = os.getenv("STRATEGY_STAGED_MULTI_POLICY", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
STRATEGY_STAGED_SHADOW_POLICIES = (
    "MOMENTUM_HUNTER",
    "BREAKOUT_HUNTER",
    "MEAN_REVERSION",
    "CONSERVATIVE",
    "BALANCED",
    "ADAPTIVE_ML",
)
SHADOW_MIN_EXPLORATION_BUDGET = int(
    os.getenv("SHADOW_MIN_EXPLORATION_BUDGET", "2") or 2
)
STRATEGY_DISABLE_MICRO_ENTRIES = os.getenv("STRATEGY_DISABLE_MICRO_ENTRIES", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
STRATEGY_MIN_CONFIDENCE = float(os.getenv("STRATEGY_MIN_CONFIDENCE", "0.72") or 0.72)
STRATEGY_MIN_MQ_SCORE = float(os.getenv("STRATEGY_MIN_MQ_SCORE", "0.72") or 0.72)
STRATEGY_MIN_CONTINUATION = float(os.getenv("STRATEGY_MIN_CONTINUATION", "0.60") or 0.60)
STRATEGY_MIN_LIQUIDITY = float(os.getenv("STRATEGY_MIN_LIQUIDITY", "0.65") or 0.65)
STRATEGY_MAX_SPREAD_PCT = float(os.getenv("STRATEGY_MAX_SPREAD_PCT", "0.85") or 0.85)
STRATEGY_MAX_TRAP = float(os.getenv("STRATEGY_MAX_TRAP", "0.48") or 0.48)
STRATEGY_ALLOW_NEUTRAL_BTC = os.getenv("STRATEGY_ALLOW_NEUTRAL_BTC", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
STRATEGY_ONE_POSITION_PER_PAIR = os.getenv("STRATEGY_ONE_POSITION_PER_PAIR", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Shadow multi-policy pair guard — default True (allow all 6 policies to trade same pair
# independently). The per-policy check inside the shadow lab loop already prevents
# duplicate positions within a single policy. Set False only if you want to enforce
# a hard single-policy-per-pair restriction in shadow exploration (not recommended).
SHADOW_MULTI_POLICY_PAIR_ALLOWED = os.getenv("SHADOW_MULTI_POLICY_PAIR_ALLOWED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
STRATEGY_CONVICTION_TRACE = os.getenv("STRATEGY_CONVICTION_TRACE", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
STRATEGY_ROTATION_USE_CONVICTION_SCORE = os.getenv(
    "STRATEGY_ROTATION_USE_CONVICTION_SCORE", "1"
).strip().lower() in ("1", "true", "yes", "on")
# Shadow dataset soft archive (rolling analytics — no full wipe)
SHADOW_DATASET_SOFT_ARCHIVE_ENABLED = os.getenv(
    "SHADOW_DATASET_SOFT_ARCHIVE_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_ANALYTICS_ROLLING_DAYS = float(os.getenv("SHADOW_ANALYTICS_ROLLING_DAYS", "14") or 14)
SHADOW_ARCHIVE_MIN_TRADES_TO_SPLIT = int(os.getenv("SHADOW_ARCHIVE_MIN_TRADES_TO_SPLIT", "5") or 5)
SHADOW_ARCHIVED_TRADES_MAX = int(os.getenv("SHADOW_ARCHIVED_TRADES_MAX", "600") or 600)
SHADOW_RANK_DD_PENALTY = float(os.getenv("SHADOW_RANK_DD_PENALTY", "4.0") or 4.0)
SHADOW_RANK_VOL_PENALTY = float(os.getenv("SHADOW_RANK_VOL_PENALTY", "0.35") or 0.35)
SHADOW_RANK_CONSISTENCY_WEIGHT = float(
    os.getenv("SHADOW_RANK_CONSISTENCY_WEIGHT", "0.25") or 0.25
)
SHADOW_RANK_EXPECTANCY_WEIGHT = float(os.getenv("SHADOW_RANK_EXPECTANCY_WEIGHT", "2.0") or 2.0)
SHADOW_RANK_DD_DISQUALIFY_PCT = float(os.getenv("SHADOW_RANK_DD_DISQUALIFY_PCT", "40.0") or 40.0)
SHADOW_EXPLORATION_MODE = os.getenv("SHADOW_EXPLORATION_MODE", "1").strip().lower() in ("1", "true", "yes", "on")
# Shadow MCE calibration — genesis observation (does NOT change live MCE_MIN_CONTINUATION_SCORE)
SHADOW_CONTINUATION_THRESHOLD = float(os.getenv("SHADOW_CONTINUATION_THRESHOLD", "0.42") or 0.42)
SHADOW_CONTINUATION_THRESHOLD_STRICT = float(
    os.getenv("SHADOW_CONTINUATION_THRESHOLD_STRICT", "0.50") or 0.50
)
SHADOW_EUPHORIA_PENALTY_RELAX = float(os.getenv("SHADOW_EUPHORIA_PENALTY_RELAX", "0.65") or 0.65)
SHADOW_EXPANSION_PENALTY_RELAX = float(os.getenv("SHADOW_EXPANSION_PENALTY_RELAX", "0.75") or 0.75)
SHADOW_PENALTY_RECOVERY_FRAC = float(os.getenv("SHADOW_PENALTY_RECOVERY_FRAC", "0.35") or 0.35)
SHADOW_MCE_MAX_EUPHORIA = float(os.getenv("SHADOW_MCE_MAX_EUPHORIA", "0.62") or 0.62)
SHADOW_MCE_MIN_EXPANSION_QUALITY = float(os.getenv("SHADOW_MCE_MIN_EXPANSION_QUALITY", "0.34") or 0.34)
SHADOW_MCE_MAX_TRAP = float(os.getenv("SHADOW_MCE_MAX_TRAP", "0.58") or 0.58)
SHADOW_MCE_RV_RELAX = float(os.getenv("SHADOW_MCE_RV_RELAX", "0.88") or 0.88)
# Exploratory position quotas (virtual book)
SHADOW_MAX_EXPLORATORY_POSITIONS = int(os.getenv("SHADOW_MAX_EXPLORATORY_POSITIONS", "10") or 10)
SHADOW_MAX_EXPLORATORY_PER_PAIR = int(os.getenv("SHADOW_MAX_EXPLORATORY_PER_PAIR", "1") or 1)
SHADOW_MAX_EXPLORATORY_PER_REGIME = int(os.getenv("SHADOW_MAX_EXPLORATORY_PER_REGIME", "8") or 8)
SHADOW_EXPLORATORY_COOLDOWN_S = float(os.getenv("SHADOW_EXPLORATORY_COOLDOWN_S", "600") or 600)
# Execution decision trace (explainability — no blind threshold cuts)
SHADOW_EXECUTION_TRACE_ENABLED = os.getenv("SHADOW_EXECUTION_TRACE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_TRACE_MODE = os.getenv("SHADOW_TRACE_MODE", "1").strip().lower() in ("1", "true", "yes", "on")

# Entry veto observability + adaptive threshold (core/ops/entry_veto_tracker.py)
SHADOW_ADAPTIVE_THRESHOLD = os.getenv("SHADOW_ADAPTIVE_THRESHOLD", "0").strip().lower() in ("1", "true", "yes", "on")
SHADOW_ADAPTIVE_THRESHOLD_MAX_REDUCTION = float(os.getenv("SHADOW_ADAPTIVE_THRESHOLD_MAX_REDUCTION", "0.4") or 0.4)
SHADOW_ADAPTIVE_THRESHOLD_FLOOR = float(os.getenv("SHADOW_ADAPTIVE_THRESHOLD_FLOOR", "3.0") or 3.0)
SHADOW_ADAPTIVE_LOW_ENTRY_CYCLES = int(os.getenv("SHADOW_ADAPTIVE_LOW_ENTRY_CYCLES", "5") or 5)
SHADOW_EXECUTION_TRACE_PERSIST = os.getenv("SHADOW_EXECUTION_TRACE_PERSIST", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_EXECUTION_TRACE_MAX_PER_CYCLE = int(
    os.getenv("SHADOW_EXECUTION_TRACE_MAX_PER_CYCLE", "48") or 48
)
SHADOW_EXPLORATION_EDGE_RELAX = float(os.getenv("SHADOW_EXPLORATION_EDGE_RELAX", "0.12") or 0.12)
SHADOW_MIN_EDGE_EXPLORATION = float(os.getenv("SHADOW_MIN_EDGE_EXPLORATION", "0.32") or 0.32)
SHADOW_EXPLORATION_MIN_EXEC_Q = float(os.getenv("SHADOW_EXPLORATION_MIN_EXEC_Q", "0.38") or 0.38)
SHADOW_EXPLORATION_MIN_PRED = float(os.getenv("SHADOW_EXPLORATION_MIN_PRED", "0.34") or 0.34)
SHADOW_IGNORE_BTC_DEFENSIVE_GATE = os.getenv("SHADOW_IGNORE_BTC_DEFENSIVE_GATE", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_FEED_ON_LIVE_BLOCK = os.getenv("SHADOW_FEED_ON_LIVE_BLOCK", "1").strip().lower() in ("1", "true", "yes", "on")
# Shadow enqueue — mandatory learning path (independent of live_allow)
SHADOW_ENQUEUE_ENABLED = os.getenv("SHADOW_ENQUEUE_ENABLED", "1").strip().lower() in ("1", "true", "yes", "on")
SHADOW_ALWAYS_FEED_SCANNER = os.getenv("SHADOW_ALWAYS_FEED_SCANNER", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_ENQUEUE_TRACE_ENABLED = os.getenv("SHADOW_ENQUEUE_TRACE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_MIN_EXEC_CONFIDENCE = float(os.getenv("SHADOW_MIN_EXEC_CONFIDENCE", "0.40") or 0.40)
SHADOW_MIN_LIQUIDITY_SCORE = float(os.getenv("SHADOW_MIN_LIQUIDITY_SCORE", "0.35") or 0.35)
SHADOW_MAX_TRAP_ENQUEUE = float(os.getenv("SHADOW_MAX_TRAP_ENQUEUE", "0.65") or 0.65)
SHADOW_QUEUE_STALL_CYCLES = int(os.getenv("SHADOW_QUEUE_STALL_CYCLES", "3") or 3)
SHADOW_FEED_MAX_PAIRS_PER_CYCLE = int(os.getenv("SHADOW_FEED_MAX_PAIRS_PER_CYCLE", "16") or 16)
SHADOW_FEED_BUDGET_S = float(
    os.getenv("SHADOW_FEED_BUDGET_S", "0.12" if _LIVE_PRIORITY_SHADOW else "0.25")
    or (0.12 if _LIVE_PRIORITY_SHADOW else 0.25)
)
SHADOW_FEED_ON_LIVE_VETO = os.getenv("SHADOW_FEED_ON_LIVE_VETO", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Greenlight shadow enqueue (dashboard-green / exploratory-valid MUST queue)
SHADOW_GREENLIGHT_MAX_TRAP = float(os.getenv("SHADOW_GREENLIGHT_MAX_TRAP", "0.45") or 0.45)
SHADOW_GREENLIGHT_MIN_EXEC_Q = float(os.getenv("SHADOW_GREENLIGHT_MIN_EXEC_Q", "0.48") or 0.48)
SHADOW_GREENLIGHT_MIN_LIQUIDITY = float(os.getenv("SHADOW_GREENLIGHT_MIN_LIQUIDITY", "0.52") or 0.52)
SHADOW_GREENLIGHT_MIN_PRED = float(os.getenv("SHADOW_GREENLIGHT_MIN_PRED", "0.44") or 0.44)
SHADOW_GREENLIGHT_TRAP_VETO = float(os.getenv("SHADOW_GREENLIGHT_TRAP_VETO", "0.70") or 0.70)
# Shadow exploration uses a more permissive trap veto than live — shadow exists to learn.
# Raised to 0.80 so pairs like ADA/IDR (trap~0.72) are not permanently stalled out of exploration.
SHADOW_EXPLORATION_TRAP_VETO = float(os.getenv("SHADOW_EXPLORATION_TRAP_VETO", "0.80") or 0.80)
SHADOW_GREENLIGHT_MAX_SPREAD_PCT = float(os.getenv("SHADOW_GREENLIGHT_MAX_SPREAD_PCT", "1.2") or 1.2)
SHADOW_HEATMAP_GREEN_SCORE = float(os.getenv("SHADOW_HEATMAP_GREEN_SCORE", "2.7") or 2.7)
SHADOW_CONTINUATION_REJECT_FLOOR = float(os.getenv("SHADOW_CONTINUATION_REJECT_FLOOR", "0.39") or 0.39)
SHADOW_CONTINUATION_STRONG = float(os.getenv("SHADOW_CONTINUATION_STRONG", "0.60") or 0.60)
SHADOW_CONTINUATION_NORMAL = float(os.getenv("SHADOW_CONTINUATION_NORMAL", "0.50") or 0.50)
SHADOW_SIZE_STRONG = float(os.getenv("SHADOW_SIZE_STRONG", "1.0") or 1.0)
SHADOW_SIZE_NORMAL = float(os.getenv("SHADOW_SIZE_NORMAL", "0.85") or 0.85)
SHADOW_SIZE_MICRO = float(os.getenv("SHADOW_SIZE_MICRO", "0.12") or 0.12)
SHADOW_GREENLIGHT_FLUSH_MAX = int(os.getenv("SHADOW_GREENLIGHT_FLUSH_MAX", "20") or 20)
# PATCH A (2026-06-02): Raised 10→20 to expose new alpha pairs below the top-10 cutoff.
# Forensic showed 8 eligible new pairs (FET, ETH, SUI, XRP, ADA, DOGE, PORTAL, USD1)
# ranked 12-20 were never enqueued because only top-10 reached the greenlight flush.
SHADOW_GREENLIGHT_SCANNER_TOP = int(os.getenv("SHADOW_GREENLIGHT_SCANNER_TOP", "20") or 20)
SHADOW_BYPASS_LIVE_COMPRESSION = os.getenv("SHADOW_BYPASS_LIVE_COMPRESSION", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_RISK_PCT_PER_TRADE = float(os.getenv("SHADOW_RISK_PCT_PER_TRADE", "0.012") or 0.012)
SHADOW_DEFAULT_TP_PCT = float(os.getenv("SHADOW_DEFAULT_TP_PCT", "0.020") or 0.020)
SHADOW_DEFAULT_SL_PCT = float(os.getenv("SHADOW_DEFAULT_SL_PCT", "0.022") or 0.022)
SHADOW_MAX_HOLD_S = float(os.getenv("SHADOW_MAX_HOLD_S", "3600") or 3600)
SHADOW_MIN_HOLD_S = float(os.getenv("SHADOW_MIN_HOLD_S", "600") or 600)  # 10 min — allows rotation after entry stabilizes
# Rotation victim selection — min hold before a position may be evicted (shadow-only)
SHADOW_ROTATION_MIN_HOLD_S = float(os.getenv("SHADOW_ROTATION_MIN_HOLD_S", "120") or 120)
# Stall recovery: force-expire oldest position when shadow queue stays empty too long.
# Triggers after SHADOW_STALL_RECOVERY_CYCLES consecutive empty cycles, then repeats
# every SHADOW_STALL_RECOVERY_EVERY_N cycles until exploration resumes.
SHADOW_STALL_RECOVERY_CYCLES = int(os.getenv("SHADOW_STALL_RECOVERY_CYCLES", "6") or 6)
SHADOW_STALL_RECOVERY_EVERY_N = int(os.getenv("SHADOW_STALL_RECOVERY_EVERY_N", "3") or 3)
# When queue stalls, force a learning-pool feed burst even if live-screen defer is on (audit P3).
SHADOW_STALL_FORCE_LEARNING_FEED = os.getenv("SHADOW_STALL_FORCE_LEARNING_FEED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_STALL_LEARNING_BURST_PAIRS = int(os.getenv("SHADOW_STALL_LEARNING_BURST_PAIRS", "12") or 12)
# Cap-full recovery: evict oldest when queue has work but book is full (balanced mode)
SHADOW_CAP_RECOVERY_ENABLED = os.getenv("SHADOW_CAP_RECOVERY_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
SHADOW_CAP_RECOVERY_CYCLES = int(os.getenv("SHADOW_CAP_RECOVERY_CYCLES", "4") or 4)
SHADOW_CAP_RECOVERY_QUEUE_MIN = int(os.getenv("SHADOW_CAP_RECOVERY_QUEUE_MIN", "1") or 1)
SHADOW_CAP_RECOVERY_EVERY_N = int(os.getenv("SHADOW_CAP_RECOVERY_EVERY_N", "3") or 3)
SHADOW_POSITION_STICKY_GRACE_S = float(os.getenv("SHADOW_POSITION_STICKY_GRACE_S", "20") or 20)
SHADOW_SLIPPAGE_BPS = float(os.getenv("SHADOW_SLIPPAGE_BPS", "8") or 8)
SHADOW_SPREAD_COST_MULT = float(os.getenv("SHADOW_SPREAD_COST_MULT", "1.0") or 1.0)
# SHADOW notional floors — exchange-aware
# Bybit: semua dalam USDT (jauh lebih kecil dari IDR)
# Indodax: dalam IDR
SHADOW_MIN_NOTIONAL_QUOTE          = _env_float("SHADOW_MIN_NOTIONAL_QUOTE", "SHADOW_MIN_NOTIONAL_IDR", "5")     # 5 USDT
SHADOW_SAFE_MIN_NOTIONAL_QUOTE     = _env_float("SHADOW_SAFE_MIN_NOTIONAL_QUOTE", "SHADOW_SAFE_MIN_NOTIONAL_IDR", "5")     # 5 USDT
SHADOW_ABSOLUTE_MIN_NOTIONAL_QUOTE = _env_float("SHADOW_ABSOLUTE_MIN_NOTIONAL_QUOTE", "SHADOW_ABSOLUTE_MIN_NOTIONAL_IDR", "5")     # 5 USDT floor
MIN_DUST_IGNORE_THRESHOLD        = float(os.getenv("MIN_DUST_IGNORE_THRESHOLD",          "1") or 1)     # 1 USDT
# Execution Commit Pipeline knobs (PG4, PG5, PG7)
SHADOW_AUTO_UPSIZE_TO_MIN = os.getenv("SHADOW_AUTO_UPSIZE_TO_MIN", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_QTY_PRECISION = int(os.getenv("SHADOW_QTY_PRECISION", "8") or 8)
SHADOW_MAX_CLOSED_TRADES = int(os.getenv("SHADOW_MAX_CLOSED_TRADES", "400") or 400)
SHADOW_MISSED_OPP_ENABLED = os.getenv("SHADOW_MISSED_OPP_ENABLED", "1").strip().lower() in ("1", "true", "yes", "on")
SHADOW_FEEDBACK_ENABLED = os.getenv("SHADOW_FEEDBACK_ENABLED", "1").strip().lower() in ("1", "true", "yes", "on")
SHADOW_FEEDBACK_MAX_DELTA = float(os.getenv("SHADOW_FEEDBACK_MAX_DELTA", "0.06") or 0.06)
SHADOW_PORTFOLIO_CACHE_S = float(os.getenv("SHADOW_PORTFOLIO_CACHE_S", "2.0") or 2.0)
SHADOW_EQUITY_CURVE_MAX = int(os.getenv("SHADOW_EQUITY_CURVE_MAX", "500") or 500)
SHADOW_TRAILING_PCT = float(os.getenv("SHADOW_TRAILING_PCT", "0") or 0)
SHADOW_TRAIL_ACTIVATION_PCT = float(os.getenv("SHADOW_TRAIL_ACTIVATION_PCT", "0.035") or 0.035)
SHADOW_LOG_UPDATES = os.getenv("SHADOW_LOG_UPDATES", "1").strip().lower() in ("1", "true", "yes", "on")
SHADOW_REGIME_INVALIDATION_EXIT = os.getenv("SHADOW_REGIME_INVALIDATION_EXIT", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_REGIME_EXIT_MIN_HOLD_S = float(os.getenv("SHADOW_REGIME_EXIT_MIN_HOLD_S", "600") or 600)
SHADOW_RANK_MIN_TRADES_CONFIDENCE = int(os.getenv("SHADOW_RANK_MIN_TRADES_CONFIDENCE", "20") or 20)

# Speculative execution (grade SPECULATIVE may execute live)
SPECULATIVE_EXECUTION_MIN_EDGE = float(os.getenv("SPECULATIVE_EXECUTION_MIN_EDGE", "0.39") or 0.39)
SPECULATIVE_REQUIRED_EDGE_BUFFER = float(os.getenv("SPECULATIVE_REQUIRED_EDGE_BUFFER", "0.02") or 0.02)
SPECULATIVE_MIN_EXEC_Q = float(os.getenv("SPECULATIVE_MIN_EXEC_Q", "0.48") or 0.48)
SPECULATIVE_MAX_TRAP = float(os.getenv("SPECULATIVE_MAX_TRAP", "0.58") or 0.58)
SPECULATIVE_SIZE_MULT_MIN = float(os.getenv("SPECULATIVE_SIZE_MULT_MIN", "0.25") or 0.25)
SPECULATIVE_SIZE_MULT_MAX = float(os.getenv("SPECULATIVE_SIZE_MULT_MAX", "0.40") or 0.40)
SPECULATIVE_TP_MULT = float(os.getenv("SPECULATIVE_TP_MULT", "0.85") or 0.85)
SPECULATIVE_SL_MULT = float(os.getenv("SPECULATIVE_SL_MULT", "0.90") or 0.90)
SPECULATIVE_MAX_HOLD_MULT = float(os.getenv("SPECULATIVE_MAX_HOLD_MULT", "0.70") or 0.70)
SPECULATIVE_MAX_OPEN_POSITIONS = int(os.getenv("SPECULATIVE_MAX_OPEN_POSITIONS", "12") or 12)
EDGE_REQUIRED_STRONG_PRED_DELTA = float(os.getenv("EDGE_REQUIRED_STRONG_PRED_DELTA", "-0.03") or -0.03)
# P-1 PATCH: raised from 0.06 → 0.12 so the double-cap no longer collapses the
# severity gradient.  pair_expectancy=-0.50 now delivers a meaningfully larger
# fusion penalty than pair_expectancy=-0.13.  Live execution thresholds are
# unchanged — this only affects the memory contribution component of raw_edge.
FUSION_MEMORY_ADJ_CAP = float(os.getenv("FUSION_MEMORY_ADJ_CAP", "0.12") or 0.12)
FUSION_STRUCTURE_PEN_MULT = float(os.getenv("FUSION_STRUCTURE_PEN_MULT", "0.08") or 0.08)
FUSION_STRONG_TREND_BOOST = float(os.getenv("FUSION_STRONG_TREND_BOOST", "0.04") or 0.04)
FUSION_HEALTHY_EXTENSION_BOOST = float(os.getenv("FUSION_HEALTHY_EXTENSION_BOOST", "0.03") or 0.03)
MEMORY_MAX_NEGATIVE_ADJ = float(os.getenv("MEMORY_MAX_NEGATIVE_ADJ", "0.06") or 0.06)
MEMORY_COLD_START_WEIGHT = float(os.getenv("MEMORY_COLD_START_WEIGHT", "0.22") or 0.22)
MEMORY_MAJOR_PENALTY_DAMP = float(os.getenv("MEMORY_MAJOR_PENALTY_DAMP", "0.42") or 0.42)
STRUCTURE_PENALTY_HEALTHY_EXT_MULT = float(os.getenv("STRUCTURE_PENALTY_HEALTHY_EXT_MULT", "0.30") or 0.30)
TREND_ADX_STRONG = float(os.getenv("TREND_ADX_STRONG", "45") or 45)
ADAPTIVE_LIQ_ROTATIONAL_RELAX_MULT = float(os.getenv("ADAPTIVE_LIQ_ROTATIONAL_RELAX_MULT", "0.72") or 0.72)
ADAPTIVE_LIQ_STRONG_CONT_RELAX_MULT = float(os.getenv("ADAPTIVE_LIQ_STRONG_CONT_RELAX_MULT", "0.68") or 0.68)

# ── P-2: calibration live/shadow weighting ─────────────────────────────────
# Each live trade counts as this many votes in the calibration bins.
# Without this, the many shadow trades outweigh live trades and suppress all scores.
CALIBRATION_LIVE_TRADE_WEIGHT = int(os.getenv("CALIBRATION_LIVE_TRADE_WEIGHT", "3") or 3)

# ── P-3: shadow expectancy confidence penalty ──────────────────────────────
# Pair_expectancy soft penalty applied inside compute_shadow_execution_confidence().
# Only fires when sample_n >= MIN_SAMPLES and pair_exp < threshold.
SHADOW_CONF_EXP_PENALTY_THRESHOLD = float(os.getenv("SHADOW_CONF_EXP_PENALTY_THRESHOLD", "-0.10") or -0.10)
SHADOW_CONF_EXP_PENALTY_MULT      = float(os.getenv("SHADOW_CONF_EXP_PENALTY_MULT", "0.30") or 0.30)
SHADOW_CONF_EXP_PENALTY_CAP       = float(os.getenv("SHADOW_CONF_EXP_PENALTY_CAP", "0.08") or 0.08)

# ── P-4: shadow feed score-sort ────────────────────────────────────────────
# Sort watchlist by market_score × (1 + max(0, pair_expectancy)) before
# processing so budget pressure drops low-quality pairs first.
SHADOW_FEED_SORT_BY_SCORE = os.getenv("SHADOW_FEED_SORT_BY_SCORE", "1").strip().lower() in ("1", "true", "yes")

# ── P-5: shadow regime diversity cap ──────────────────────────────────────
# Max open shadow positions per regime across all policies before new enqueues
# in that regime are deferred for the cycle.
SHADOW_REGIME_DIVERSITY_ENABLED        = os.getenv("SHADOW_REGIME_DIVERSITY_ENABLED", "1").strip().lower() in ("1", "true", "yes")
SHADOW_REGIME_DIVERSITY_MAX_PER_REGIME = int(os.getenv("SHADOW_REGIME_DIVERSITY_MAX_PER_REGIME", "12") or 12)
# How often to emit [REGIME_DIVERSITY] telemetry log lines (cycles)
SHADOW_REGIME_TELEMETRY_EVERY_N        = int(os.getenv("SHADOW_REGIME_TELEMETRY_EVERY_N", "100") or 100)

# ══════════════════════════════════════════════════════
# ENGINE VERSIONING & DEVELOPMENT MODE
# ══════════════════════════════════════════════════════
ENGINE_VERSION = os.getenv("ENGINE_VERSION", "2.0.0-dev").strip()
FEATURE_VERSION = os.getenv("FEATURE_VERSION", "2.0.0").strip()
RISK_VERSION = os.getenv("RISK_VERSION", "2.0.0").strip()
DATASET_EPOCH = int(os.getenv("DATASET_EPOCH", "0") or 0)

DEVELOPMENT_MODE = os.getenv("DEVELOPMENT_MODE", "0").strip().lower() in ("1", "true", "yes", "on")
DEVELOPMENT_WARMUP_MINUTES = float(os.getenv("DEVELOPMENT_WARMUP_MINUTES", "3") or 3)
DEVELOPMENT_CAPITAL_MULT = float(os.getenv("DEVELOPMENT_CAPITAL_MULT", "0.25") or 0.25)
DEVELOPMENT_VERBOSE_LOGGING = os.getenv("DEVELOPMENT_VERBOSE_LOGGING", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)

HEALTH_CHECK_CANDLE_GAP = os.getenv("HEALTH_CHECK_CANDLE_GAP", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)

# Foundation ops — snapshots, health, shadow throttle
SNAPSHOT_EVERY_N_CYCLES = int(os.getenv("SNAPSHOT_EVERY_N_CYCLES", "5") or 5)
SNAPSHOT_MAX_AGE_S = float(os.getenv("SNAPSHOT_MAX_AGE_S", "600") or 600)
LIVE_HISTORY_PAGE_SIZE = int(os.getenv("LIVE_HISTORY_PAGE_SIZE", "100") or 100)
DISPLAY_GRACE_SECONDS = float(os.getenv("DISPLAY_GRACE_SECONDS", "20") or 20)
HEALTH_WS_MAX_AGE_S = float(os.getenv("HEALTH_WS_MAX_AGE_S", "120") or 120)
HEALTH_WS_STALE_SAFE_THRESHOLD = int(os.getenv("HEALTH_WS_STALE_SAFE_THRESHOLD", "5") or 5)
HEALTH_MAX_CYCLE_DURATION_S = float(
    os.getenv(
        "HEALTH_MAX_CYCLE_DURATION_S",
        "200" if _EXCHANGE_MODE == "binance" else "75",
    )
    or (200 if _EXCHANGE_MODE == "binance" else 75)
)
HEALTH_SHADOW_MAX_AGE_S = float(os.getenv("HEALTH_SHADOW_MAX_AGE_S", "300") or 300)
HEALTH_LIVE_HEARTBEAT_MAX_AGE_S = float(
    os.getenv("HEALTH_LIVE_HEARTBEAT_MAX_AGE_S", "180") or 180
)
CYCLE_WARN_DURATION_S = float(os.getenv("CYCLE_WARN_DURATION_S", "12") or 12)
FEATURE_SCHEMA_VERSION = int(os.getenv("FEATURE_SCHEMA_VERSION", "1") or 1)
PATCH_NOTES = os.getenv("PATCH_NOTES", "foundation_ops_v1")
STRUCTURED_LOG_JSON = os.getenv("STRUCTURED_LOG_JSON", "0").strip().lower() in ("1", "true", "yes")
STRUCTURED_LOG_MAX_BYTES = int(os.getenv("STRUCTURED_LOG_MAX_BYTES", "5000000") or 5000000)
STRUCTURED_LOG_BACKUP_COUNT = int(os.getenv("STRUCTURED_LOG_BACKUP_COUNT", "5") or 5)
# Phase 5 — live monitoring / heartbeat
LIVE_MONITORING_ENABLED = os.getenv("LIVE_MONITORING_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
)
HEARTBEAT_LOG_EVERY_N_CYCLES = int(os.getenv("HEARTBEAT_LOG_EVERY_N_CYCLES", "10") or 10)
STATUS_SUMMARY_EVERY_N_CYCLES = int(os.getenv("STATUS_SUMMARY_EVERY_N_CYCLES", "5") or 5)
LIVE_MONITOR_RESET_EACH_CYCLE = os.getenv("LIVE_MONITOR_RESET_EACH_CYCLE", "0").strip().lower() in (
    "1",
    "true",
    "yes",
)
# Tripwire monitor — conditional entry pause (exits stay active)
TRIPWIRE_MONITOR_ENABLED = os.getenv("TRIPWIRE_MONITOR_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
)
TRIPWIRE_EQUITY_FLOOR = float(os.getenv("TRIPWIRE_EQUITY_FLOOR", "1030") or 1030)
TRIPWIRE_DD_PCT = float(os.getenv("TRIPWIRE_DD_PCT", "5.0") or 5.0)
TRIPWIRE_HARD_STOPS_DAY = int(os.getenv("TRIPWIRE_HARD_STOPS_DAY", "8") or 8)
TRIPWIRE_6H_DROP = float(os.getenv("TRIPWIRE_6H_DROP", "10.0") or 10.0)
TRIPWIRE_BAD_DAY_PNL = float(os.getenv("TRIPWIRE_BAD_DAY_PNL", "-10.0") or -10.0)
TRIPWIRE_CONSECUTIVE_BAD_DAYS = int(os.getenv("TRIPWIRE_CONSECUTIVE_BAD_DAYS", "2") or 2)
TRIPWIRE_RECOVERY_EQUITY = float(os.getenv("TRIPWIRE_RECOVERY_EQUITY", "1045.0") or 1045.0)
TRIPWIRE_RECOVERY_6H_GAIN = float(os.getenv("TRIPWIRE_RECOVERY_6H_GAIN", "5.0") or 5.0)
TRIPWIRE_RECOVERY_TODAY_PNL = float(os.getenv("TRIPWIRE_RECOVERY_TODAY_PNL", "0.0") or 0.0)
TRIPWIRE_EVAL_MIN_TRIGGERS = int(os.getenv("TRIPWIRE_EVAL_MIN_TRIGGERS", "3") or 3)
# Comma-separated trigger keys that pause NEW entries (others → monitor / deep-eval only)
TRIPWIRE_ENTRY_PAUSE_TRIGGERS = os.getenv(
    "TRIPWIRE_ENTRY_PAUSE_TRIGGERS", "equity_floor,drawdown_pct"
).strip()
# Hard-stop forensic engine — root-cause learning + auto defense
HARD_STOP_FORENSIC_ENABLED = os.getenv("HARD_STOP_FORENSIC_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
)
HARD_STOP_FORENSIC_DOMINANCE_PCT = float(os.getenv("HARD_STOP_FORENSIC_DOMINANCE_PCT", "25") or 25)
HARD_STOP_FORENSIC_DEFENSE_SCORE_BOOST = float(
    os.getenv("HARD_STOP_FORENSIC_DEFENSE_SCORE_BOOST", "5") or 5
)
HARD_STOP_FORENSIC_DEFENSE_COOLDOWN_MULT = float(
    os.getenv("HARD_STOP_FORENSIC_DEFENSE_COOLDOWN_MULT", "1.5") or 1.5
)
HARD_STOP_FORENSIC_DEFENSE_QUARANTINE_HOURS = float(
    os.getenv("HARD_STOP_FORENSIC_DEFENSE_QUARANTINE_HOURS", "12") or 12
)
# ── Telegram notifications & reports ─────────────────────────────────────
TELEGRAM_ENABLED = os.getenv("TELEGRAM_ENABLED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
TELEGRAM_NOTIFY_TRADE_ENTRY = os.getenv("TELEGRAM_NOTIFY_TRADE_ENTRY", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
TELEGRAM_NOTIFY_TRADE_EXIT = os.getenv("TELEGRAM_NOTIFY_TRADE_EXIT", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
TELEGRAM_NOTIFY_CRITICAL = os.getenv("TELEGRAM_NOTIFY_CRITICAL", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
TELEGRAM_DAILY_REPORT_ENABLED = os.getenv("TELEGRAM_DAILY_REPORT_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
TELEGRAM_STATUS_REPORT_ENABLED = os.getenv("TELEGRAM_STATUS_REPORT_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Periodic capital/util snapshot (0 = off). Default every 100 cycles (~50 min @ 30s/cycle).
TELEGRAM_STATUS_EVERY_N_CYCLES = int(os.getenv("TELEGRAM_STATUS_EVERY_N_CYCLES", "100") or 100)
TELEGRAM_MIN_INTERVAL_S = float(os.getenv("TELEGRAM_MIN_INTERVAL_S", "2.0") or 2.0)
TELEGRAM_DEDUP_WINDOW_S = float(os.getenv("TELEGRAM_DEDUP_WINDOW_S", "300") or 300)
TELEGRAM_HTTP_TIMEOUT_S = float(os.getenv("TELEGRAM_HTTP_TIMEOUT_S", "12") or 12)
TELEGRAM_COMMANDS_ENABLED = os.getenv("TELEGRAM_COMMANDS_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
TELEGRAM_COMMAND_POLL_EVERY_N_CYCLES = int(
    os.getenv("TELEGRAM_COMMAND_POLL_EVERY_N_CYCLES", "3") or 3
)
# ── Bybit API key expiry reminder (90-day rotation without IP whitelist) ───
BYBIT_API_KEY_REMINDER_ENABLED = os.getenv("BYBIT_API_KEY_REMINDER_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
BYBIT_API_KEY_LABEL = os.getenv("BYBIT_API_KEY_LABEL", "JarvisTradingbybit").strip()
BYBIT_API_KEY_CREATED_AT = os.getenv("BYBIT_API_KEY_CREATED_AT", "").strip()
BYBIT_API_KEY_EXPIRES_AT = os.getenv("BYBIT_API_KEY_EXPIRES_AT", "").strip()
BYBIT_API_KEY_EXPIRY_DAYS = int(os.getenv("BYBIT_API_KEY_EXPIRY_DAYS", "90") or 90)
BYBIT_API_KEY_REMINDER_DAYS = os.getenv("BYBIT_API_KEY_REMINDER_DAYS", "30,14,7,3,1").strip()
BYBIT_API_KEY_EXPIRY_ESTIMATED = os.getenv("BYBIT_API_KEY_EXPIRY_ESTIMATED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
ASCENDEX_API_KEY_REMINDER_ENABLED = os.getenv("ASCENDEX_API_KEY_REMINDER_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
ASCENDEX_API_KEY_LABEL = os.getenv("ASCENDEX_API_KEY_LABEL", "Jarvis Bot").strip()
ASCENDEX_API_KEY_CREATED_AT = os.getenv("ASCENDEX_API_KEY_CREATED_AT", "").strip()
ASCENDEX_API_KEY_EXPIRES_AT = os.getenv("ASCENDEX_API_KEY_EXPIRES_AT", "").strip()
ASCENDEX_API_KEY_EXPIRY_DAYS = int(os.getenv("ASCENDEX_API_KEY_EXPIRY_DAYS", "365") or 365)
ASCENDEX_API_KEY_REMINDER_DAYS = os.getenv("ASCENDEX_API_KEY_REMINDER_DAYS", "60,30,14,7,3,1").strip()
ASCENDEX_API_KEY_EXPIRY_ESTIMATED = os.getenv("ASCENDEX_API_KEY_EXPIRY_ESTIMATED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
BINANCE_API_KEY_REMINDER_ENABLED = os.getenv("BINANCE_API_KEY_REMINDER_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
BINANCE_API_KEY_LABEL = os.getenv("BINANCE_API_KEY_LABEL", "Jarvis Bot Trading").strip()
BINANCE_API_KEY_CREATED_AT = os.getenv("BINANCE_API_KEY_CREATED_AT", "").strip()
BINANCE_API_KEY_EXPIRES_AT = os.getenv("BINANCE_API_KEY_EXPIRES_AT", "").strip()
BINANCE_API_KEY_EXPIRY_DAYS = int(os.getenv("BINANCE_API_KEY_EXPIRY_DAYS", "90") or 90)
BINANCE_API_KEY_REMINDER_DAYS = os.getenv("BINANCE_API_KEY_REMINDER_DAYS", "30,14,7,3,1").strip()
# Binance UI shows no expiry; 90d is typical for unrestricted trading keys (estimated).
BINANCE_API_KEY_EXPIRY_ESTIMATED = os.getenv("BINANCE_API_KEY_EXPIRY_ESTIMATED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Exchange-native TP/SL on Bybit — survives power outage / bot crash
EXCHANGE_SLTP_ENABLED = os.getenv("EXCHANGE_SLTP_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
EXCHANGE_SLTP_ARM_ON_SHUTDOWN = os.getenv("EXCHANGE_SLTP_ARM_ON_SHUTDOWN", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
EXCHANGE_SLTP_ARM_ON_SUPERVISOR = os.getenv("EXCHANGE_SLTP_ARM_ON_SUPERVISOR", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
EXCHANGE_SLTP_DISARM_ON_STARTUP = os.getenv("EXCHANGE_SLTP_DISARM_ON_STARTUP", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
EXCHANGE_SLTP_SKIP_BOT_EXIT_WHEN_ARMED = os.getenv(
    "EXCHANGE_SLTP_SKIP_BOT_EXIT_WHEN_ARMED", "0"
).strip().lower() in ("1", "true", "yes", "on")
EXCHANGE_SLTP_MIN_DISTANCE_PCT = float(os.getenv("EXCHANGE_SLTP_MIN_DISTANCE_PCT", "0.003") or 0.003)
EXCHANGE_SLTP_STATE_PATH = os.getenv("EXCHANGE_SLTP_STATE_PATH", "").strip()
# UPS — auto-arm exchange SL/TP when Mac draws from battery (grid loss)
UPS_POWER_GUARD_ENABLED = os.getenv("UPS_POWER_GUARD_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
UPS_POWER_ARM_EXCHANGE_SLTP = os.getenv("UPS_POWER_ARM_EXCHANGE_SLTP", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
UPS_POWER_CHECK_EVERY_N_CYCLES = int(os.getenv("UPS_POWER_CHECK_EVERY_N_CYCLES", "1") or 1)
UPS_POWER_STATE_PATH = os.getenv("UPS_POWER_STATE_PATH", "").strip()
SHADOW_GHOST_MIN_OPEN = int(os.getenv("SHADOW_GHOST_MIN_OPEN", "24") or 24)
SHADOW_GHOST_REBUILD_COOLDOWN_S = float(os.getenv("SHADOW_GHOST_REBUILD_COOLDOWN_S", "3600") or 3600)
SHADOW_PAIR_COOLDOWN_S = float(os.getenv("SHADOW_PAIR_COOLDOWN_S", "900") or 900)
SHADOW_GLOBAL_ENTRY_COOLDOWN_S = float(os.getenv("SHADOW_GLOBAL_ENTRY_COOLDOWN_S", "30") or 30)
SHADOW_MAX_ENTRIES_PER_CYCLE = int(os.getenv("SHADOW_MAX_ENTRIES_PER_CYCLE", "8") or 8)
SHADOW_PAIR_COOLDOWN_MIN_S = float(os.getenv("SHADOW_PAIR_COOLDOWN_MIN_S", "120") or 120)
SHADOW_EXPLORATORY_COOLDOWN_MIN_S = float(os.getenv("SHADOW_EXPLORATORY_COOLDOWN_MIN_S", "90") or 90)
SHADOW_COOLDOWN_TRENDING_MULT = float(os.getenv("SHADOW_COOLDOWN_TRENDING_MULT", "0.65") or 0.65)
SHADOW_COOLDOWN_VOLATILITY_MULT = float(
    os.getenv("SHADOW_COOLDOWN_VOLATILITY_MULT", "1.20") or 1.20
)
SHADOW_COOLDOWN_A_TIER_MULT = float(os.getenv("SHADOW_COOLDOWN_A_TIER_MULT", "0.65") or 0.65)
SHADOW_COOLDOWN_SOFT_LIMIT_MULT = float(
    os.getenv("SHADOW_COOLDOWN_SOFT_LIMIT_MULT", "0.40") or 0.40
)
SHADOW_HIGH_CONF_SOFT_LIMIT_MIN = float(
    os.getenv("SHADOW_HIGH_CONF_SOFT_LIMIT_MIN", "0.72") or 0.72
)
SHADOW_PAIR_CAP_SOFT_SIZE_MULT = float(os.getenv("SHADOW_PAIR_CAP_SOFT_SIZE_MULT", "0.45") or 0.45)
SHADOW_PAIR_CAP_TRENDING_HARD_MAX = int(os.getenv("SHADOW_PAIR_CAP_TRENDING_HARD_MAX", "3") or 3)
SHADOW_PAIR_CAP_TRENDING_SOFT_AT = int(os.getenv("SHADOW_PAIR_CAP_TRENDING_SOFT_AT", "2") or 2)
SHADOW_PAIR_CAP_DEFAULT_HARD_MAX = int(os.getenv("SHADOW_PAIR_CAP_DEFAULT_HARD_MAX", "2") or 2)
SHADOW_PAIR_CAP_DEFAULT_SOFT_AT = int(os.getenv("SHADOW_PAIR_CAP_DEFAULT_SOFT_AT", "1") or 1)
SHADOW_PAIR_CAP_SOFT_REDUCE_MULT = float(os.getenv("SHADOW_PAIR_CAP_SOFT_REDUCE_MULT", "0.35") or 0.35)
SHADOW_SOFT_LIMIT_CONF_MIN_B = float(os.getenv("SHADOW_SOFT_LIMIT_CONF_MIN_B", "0.58") or 0.58)
SHADOW_PAIR_CAP_SOFT_ALLOW_A_TIER = os.getenv("SHADOW_PAIR_CAP_SOFT_ALLOW_A_TIER", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_THROTTLE_OVERRIDE_ENABLED = os.getenv("SHADOW_THROTTLE_OVERRIDE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Exploration Throttle Rebalance: tiny anti-stampede gap replaces the old global cooldown.
# Lowered 2.0 → 0.5 so that multi-pair entries can land in the same cycle while
# still protecting against same-tick double-fires. Per-pair cooldowns still apply.
SHADOW_GLOBAL_MIN_GAP_S = float(os.getenv("SHADOW_GLOBAL_MIN_GAP_S", "0.5") or 0.5)
# Anti-stampede soft penalty when another entry fired within the gap (NOT a hard block).
SHADOW_ANTI_STAMPEDE_SOFT_MULT = float(
    os.getenv("SHADOW_ANTI_STAMPEDE_SOFT_MULT", "0.85") or 0.85
)
# Exposure tier thresholds (open exploratory count → size factor)
SHADOW_EXPOSURE_REDUCED_AT = int(os.getenv("SHADOW_EXPOSURE_REDUCED_AT", "3") or 3)
SHADOW_EXPOSURE_MICRO_AT = int(os.getenv("SHADOW_EXPOSURE_MICRO_AT", "5") or 5)
SHADOW_SIZE_FULL = float(os.getenv("SHADOW_SIZE_FULL", "1.0") or 1.0)
SHADOW_SIZE_REDUCED = float(os.getenv("SHADOW_SIZE_REDUCED", "0.6") or 0.6)
# Per-regime soft cap → MICRO downgrade; hard cap kicks in beyond
SHADOW_MAX_EXPLORATORY_PER_REGIME_HARD = int(
    os.getenv("SHADOW_MAX_EXPLORATORY_PER_REGIME_HARD", "6") or 6
)
# Diversity bonus: pairs not explored recently get a shortened cooldown
SHADOW_FRESH_PAIR_AFTER_S = float(os.getenv("SHADOW_FRESH_PAIR_AFTER_S", "1800") or 1800)
SHADOW_FRESH_PAIR_DISCOUNT = float(os.getenv("SHADOW_FRESH_PAIR_DISCOUNT", "0.5") or 0.5)
# Trace verbosity for throttle decisions
SHADOW_THROTTLE_TRACE_ENABLED = os.getenv("SHADOW_THROTTLE_TRACE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Adaptive soft throttle — scale size instead of hard BLOCK for quota saturation.
SHADOW_SOFT_THROTTLE_MODE = os.getenv("SHADOW_SOFT_THROTTLE_MODE", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_ABSOLUTE_MAX_EXPLORATORY_POSITIONS = int(
    os.getenv("SHADOW_ABSOLUTE_MAX_EXPLORATORY_POSITIONS", "40") or 40
)  # harus selaras dengan SHADOW_MAX_TOTAL_POSITIONS=40
SHADOW_SOFT_TOTAL_CAP_MULT = float(os.getenv("SHADOW_SOFT_TOTAL_CAP_MULT", "0.08") or 0.08)
SHADOW_REGIME_SATURATION_FLOOR = float(os.getenv("SHADOW_REGIME_SATURATION_FLOOR", "0.35") or 0.35)
SHADOW_THROTTLE_CONF_FLOOR = float(os.getenv("SHADOW_THROTTLE_CONF_FLOOR", "0.55") or 0.55)
SHADOW_MIN_EFFECTIVE_SIZE_FACTOR = float(
    os.getenv("SHADOW_MIN_EFFECTIVE_SIZE_FACTOR", "0.25") or 0.25
)
SHADOW_RESET_THROTTLE_CACHE_ON_STARTUP = os.getenv(
    "SHADOW_RESET_THROTTLE_CACHE_ON_STARTUP", "0"
).strip().lower() in ("1", "true", "yes", "on")
# Simplified 4-layer governance (hard risk → market quality → scaling → rate control)
GOVERNANCE_SIMPLIFIED_ENABLED = os.getenv("GOVERNANCE_SIMPLIFIED_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
GOVERNANCE_FLOW_LOG = os.getenv("GOVERNANCE_FLOW_LOG", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
GOVERNANCE_CATASTROPHIC_TRAP = float(os.getenv("GOVERNANCE_CATASTROPHIC_TRAP", "0.85") or 0.85)
GOVERNANCE_CATASTROPHIC_SPREAD_PCT = float(
    os.getenv("GOVERNANCE_CATASTROPHIC_SPREAD_PCT", "1.5") or 1.5
)
GOVERNANCE_CATASTROPHIC_LIQ_MIN = float(os.getenv("GOVERNANCE_CATASTROPHIC_LIQ_MIN", "0.12") or 0.12)
GOVERNANCE_CATASTROPHIC_QUALITY_MIN = float(
    os.getenv("GOVERNANCE_CATASTROPHIC_QUALITY_MIN", "0.18") or 0.18
)
GOVERNANCE_EMERGENCY_OPEN_MULT = float(os.getenv("GOVERNANCE_EMERGENCY_OPEN_MULT", "1.75") or 1.75)
GOVERNANCE_SIZE_REDUCED = float(os.getenv("GOVERNANCE_SIZE_REDUCED", "0.75") or 0.75)
GOVERNANCE_SIZE_MICRO = float(os.getenv("GOVERNANCE_SIZE_MICRO", "0.50") or 0.50)
GOVERNANCE_SIZE_MEDIUM = float(os.getenv("GOVERNANCE_SIZE_MEDIUM", "0.75") or 0.75)
GOVERNANCE_SIZE_LOW = float(os.getenv("GOVERNANCE_SIZE_LOW", "0.50") or 0.50)
GOVERNANCE_RATE_TRENDING = float(os.getenv("GOVERNANCE_RATE_TRENDING", "0.90") or 0.90)
GOVERNANCE_RATE_VOLATILE = float(os.getenv("GOVERNANCE_RATE_VOLATILE", "0.65") or 0.65)
GOVERNANCE_RATE_DEFAULT = float(os.getenv("GOVERNANCE_RATE_DEFAULT", "0.80") or 0.80)
GOVERNANCE_RATE_CYCLE_CAP = float(os.getenv("GOVERNANCE_RATE_CYCLE_CAP", "0.35") or 0.35)
GOVERNANCE_BOOTSTRAP_BOOST = float(os.getenv("GOVERNANCE_BOOTSTRAP_BOOST", "1.05") or 1.05)
SHADOW_THROTTLE_DECISION_LOG = os.getenv("SHADOW_THROTTLE_DECISION_LOG", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_THROTTLE_SCALING_TRACE = os.getenv("SHADOW_THROTTLE_SCALING_TRACE", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Safe stats / expectancy guards
SHADOW_SAFE_MIN_TRADES_EXPECTANCY = int(
    os.getenv("SHADOW_SAFE_MIN_TRADES_EXPECTANCY", "3") or 3
)
SHADOW_POLICY_BOOTSTRAP_MIN_TRADES = int(os.getenv("SHADOW_POLICY_BOOTSTRAP_MIN_TRADES", "30") or 30)
SHADOW_POLICY_BOOTSTRAP_SCORE_BONUS = float(
    os.getenv("SHADOW_POLICY_BOOTSTRAP_SCORE_BONUS", "0.01") or 0.01
)  # FIX: reduced from 0.08 — 0-trade policies should NOT outrank policies with real data
SHADOW_POLICY_BOOTSTRAP_EXPECTANCY_PRIOR = float(
    os.getenv("SHADOW_POLICY_BOOTSTRAP_EXPECTANCY_PRIOR", "-500.0") or -500.0
)  # FIX: neutral-negative prior so new policies don't rank above experienced ones
SHADOW_SAFE_MAX_TRADE_PNL_MULT = float(os.getenv("SHADOW_SAFE_MAX_TRADE_PNL_MULT", "0.25") or 0.25)
SHADOW_SAFE_MAX_RETURN_FRAC = float(os.getenv("SHADOW_SAFE_MAX_RETURN_FRAC", "0.5") or 0.5)
SHADOW_SAFE_MAX_REGIME_PNL_MULT = float(os.getenv("SHADOW_SAFE_MAX_REGIME_PNL_MULT", "3.0") or 3.0)
SHADOW_SAFE_RAR_DD_FLOOR = float(os.getenv("SHADOW_SAFE_RAR_DD_FLOOR", "0.05") or 0.05)
SHADOW_REBUILD_REGIME_STATS_ON_CLOSE = os.getenv(
    "SHADOW_REBUILD_REGIME_STATS_ON_CLOSE", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_REBUILD_REGIME_STATS_ON_RECOMPUTE = os.getenv(
    "SHADOW_REBUILD_REGIME_STATS_ON_RECOMPUTE", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_SANITIZE_STORE_ON_LOAD = os.getenv("SHADOW_SANITIZE_STORE_ON_LOAD", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Shadow drawdown compression (target <35% DD via sizing, not entry starvation)
SHADOW_TARGET_MAX_DD_PCT = float(os.getenv("SHADOW_TARGET_MAX_DD_PCT", "35.0") or 35.0)
SHADOW_DD_COMPRESS_START = float(os.getenv("SHADOW_DD_COMPRESS_START", "0.15") or 0.15)
SHADOW_DD_COMPRESS_MID = float(os.getenv("SHADOW_DD_COMPRESS_MID", "0.35") or 0.35)
SHADOW_DD_COMPRESS_HIGH = float(os.getenv("SHADOW_DD_COMPRESS_HIGH", "0.55") or 0.55)
SHADOW_DD_MULT_MILD = float(os.getenv("SHADOW_DD_MULT_MILD", "0.88") or 0.88)
SHADOW_DD_MULT_MID = float(os.getenv("SHADOW_DD_MULT_MID", "0.72") or 0.72)
SHADOW_DD_MULT_HIGH = float(os.getenv("SHADOW_DD_MULT_HIGH", "0.55") or 0.55)
SHADOW_DD_MULT_FLOOR = float(os.getenv("SHADOW_DD_MULT_FLOOR", "0.35") or 0.35)
SHADOW_HEAT_SOFT = float(os.getenv("SHADOW_HEAT_SOFT", "0.55") or 0.55)
SHADOW_HEAT_HARD = float(os.getenv("SHADOW_HEAT_HARD", "0.85") or 0.85)
SHADOW_RISK_MULT_FLOOR = float(os.getenv("SHADOW_RISK_MULT_FLOOR", "0.25") or 0.25)
SHADOW_RISK_COMPRESSION_TRACE = os.getenv("SHADOW_RISK_COMPRESSION_TRACE", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Position lifecycle hardening
SHADOW_STALE_HOLD_S = float(os.getenv("SHADOW_STALE_HOLD_S", "3600") or 3600)
SHADOW_STALE_MAX_RET_PCT = float(os.getenv("SHADOW_STALE_MAX_RET_PCT", "0.8") or 0.8)
SHADOW_ZOMBIE_HOLD_S = float(os.getenv("SHADOW_ZOMBIE_HOLD_S", "5400") or 5400)
SHADOW_ZOMBIE_MAX_LOSS_PCT = float(os.getenv("SHADOW_ZOMBIE_MAX_LOSS_PCT", "-2.5") or -2.5)
SHADOW_WEAK_TREND_HOLD_S = float(os.getenv("SHADOW_WEAK_TREND_HOLD_S", "1800") or 1800)
WEAK_EXPECTANCY_GRACE_CYCLES = int(os.getenv("WEAK_EXPECTANCY_GRACE_CYCLES", "5") or 5)
SHADOW_FLOW_ZERO_ENTRY_ALERT_CYCLES = int(
    os.getenv("SHADOW_FLOW_ZERO_ENTRY_ALERT_CYCLES", "3") or 3
)

# Shadow Conversion Recovery V5 — learning flow only (no live/governance threshold changes)
SHADOW_CONVERSION_RECOVERY_V5_ENABLED = os.getenv(
    "SHADOW_CONVERSION_RECOVERY_V5_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_QUEUE_AGING_WINDOW_S = float(os.getenv("SHADOW_QUEUE_AGING_WINDOW_S", "3600") or 3600)
SHADOW_QUEUE_AGING_MAX_ATTEMPTS = int(os.getenv("SHADOW_QUEUE_AGING_MAX_ATTEMPTS", "20") or 20)
SHADOW_QUEUE_AGING_COOLDOWN_S = float(os.getenv("SHADOW_QUEUE_AGING_COOLDOWN_S", "3600") or 3600)
SHADOW_REJECT_MEMORY_STREAK = int(os.getenv("SHADOW_REJECT_MEMORY_STREAK", "30") or 30)
SHADOW_REJECT_MEMORY_BLOCK_S = float(os.getenv("SHADOW_REJECT_MEMORY_BLOCK_S", "1800") or 1800)
SHADOW_REJECT_MEMORY_SOFTEN_WHEN_QUEUE_EMPTY = os.getenv(
    "SHADOW_REJECT_MEMORY_SOFTEN_WHEN_QUEUE_EMPTY", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_EXPLORATION_SLOT_RESERVE_PCT = float(
    os.getenv("SHADOW_EXPLORATION_SLOT_RESERVE_PCT", "0.25") or 0.25
)
# V7 — shadow ranked / watchlist exploration reserve (learning funnel only)
SHADOW_UNIVERSE_EXPLORATION_V7_ENABLED = os.getenv(
    "SHADOW_UNIVERSE_EXPLORATION_V7_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_EXPLORATION_RESERVE_PCT = float(
    os.getenv("SHADOW_EXPLORATION_RESERVE_PCT", "0.25") or 0.25
)
# V7.2 — mandatory exploration slots in execution universe (layer3), not only candidate pool
SHADOW_EXECUTION_EXPLORATION_FORCE = os.getenv(
    "SHADOW_EXECUTION_EXPLORATION_FORCE", "1"
).strip().lower() in ("1", "true", "yes", "on")
_exec_expl_pct_raw = os.getenv("SHADOW_EXECUTION_EXPLORATION_RESERVE_PCT", "").strip()
SHADOW_EXECUTION_EXPLORATION_RESERVE_PCT = (
    float(_exec_expl_pct_raw)
    if _exec_expl_pct_raw
    else float(os.getenv("SHADOW_EXPLORATION_RESERVE_PCT", "0.25") or 0.25)
)
SHADOW_RECENT_TOP_EXCLUSION_HOURS = float(
    os.getenv("SHADOW_RECENT_TOP_EXCLUSION_HOURS", "6") or 6
)
SHADOW_RECENT_TOP_EXCLUSION_COUNT = int(
    os.getenv("SHADOW_RECENT_TOP_EXCLUSION_COUNT", "30") or 30
)
SHADOW_EXPLORATION_PENALTY = float(os.getenv("SHADOW_EXPLORATION_PENALTY", "0.15") or 0.15)
SHADOW_DIVERSITY_ALERT_CYCLES = int(os.getenv("SHADOW_DIVERSITY_ALERT_CYCLES", "100") or 100)
SHADOW_EXPLORATION_RESERVE_MIN_QUEUE = int(
    os.getenv("SHADOW_EXPLORATION_RESERVE_MIN_QUEUE", "8") or 8
)
SHADOW_MATURE_PAIR_SAMPLES = int(os.getenv("SHADOW_MATURE_PAIR_SAMPLES", "100") or 100)
SHADOW_EXPLORATION_SLOT_TRACE = os.getenv("SHADOW_EXPLORATION_SLOT_TRACE", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_STARVATION_WARN_CYCLES = int(os.getenv("SHADOW_STARVATION_WARN_CYCLES", "50") or 50)
SHADOW_STARVATION_BREAK_CYCLES = int(os.getenv("SHADOW_STARVATION_BREAK_CYCLES", "100") or 100)
SHADOW_STARVATION_MIN_CONF = float(os.getenv("SHADOW_STARVATION_MIN_CONF", "0.55") or 0.55)
SHADOW_STARVATION_BREAK_MIN_S = float(os.getenv("SHADOW_STARVATION_BREAK_MIN_S", "300") or 300)
SHADOW_DUPLICATE_QUEUE_ALERT = int(os.getenv("SHADOW_DUPLICATE_QUEUE_ALERT", "100") or 100)
SHADOW_FUNNEL_EMIT_EVERY_N = int(os.getenv("SHADOW_FUNNEL_EMIT_EVERY_N", "100") or 100)

# Shadow Universe Diversity V6 — learning coverage (shadow enqueue gating only)
SHADOW_UNIVERSE_V6_ENABLED = os.getenv("SHADOW_UNIVERSE_V6_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_UNIVERSE_LAYER1_MAX = int(os.getenv("SHADOW_UNIVERSE_LAYER1_MAX", "500") or 500)
# Coverage V7 funnel: observed → learning → shadow → execution
SHADOW_UNIVERSE_COVERAGE_V7_ENABLED = os.getenv(
    "SHADOW_UNIVERSE_COVERAGE_V7_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_UNIVERSE_LEARNING_N = int(os.getenv("SHADOW_UNIVERSE_LEARNING_N", "100") or 100)
SHADOW_UNIVERSE_CANDIDATE_N = int(os.getenv("SHADOW_UNIVERSE_CANDIDATE_N", "50") or 50)
SHADOW_UNIVERSE_SHADOW_FEED_N = int(os.getenv("SHADOW_UNIVERSE_SHADOW_FEED_N", "50") or 50)
SHADOW_UNIVERSE_EXECUTION_N = int(os.getenv("SHADOW_UNIVERSE_EXECUTION_N", "25") or 25)
# Learning pool feed — breadth enqueue from layer2 (not only execution universe ~15).
SHADOW_LEARNING_POOL_FEED_ENABLED = os.getenv(
    "SHADOW_LEARNING_POOL_FEED_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_LEARNING_POOL_FEED_PER_CYCLE = int(
    os.getenv(
        "SHADOW_LEARNING_POOL_FEED_PER_CYCLE",
        "6" if _LIVE_PRIORITY_SHADOW else "20",
    )
    or (6 if _LIVE_PRIORITY_SHADOW else 20)
)
SHADOW_LEARNING_POOL_FEED_BUDGET_S = float(
    os.getenv(
        "SHADOW_LEARNING_POOL_FEED_BUDGET_S",
        "1.0" if _LIVE_PRIORITY_SHADOW else "3.5",
    )
    or (1.0 if _LIVE_PRIORITY_SHADOW else 3.5)
)
SHADOW_LEARNING_POOL_LIGHTWEIGHT = os.getenv(
    "SHADOW_LEARNING_POOL_LIGHTWEIGHT", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_LEARNING_POOL_PREFER_UNEXPLORED = os.getenv(
    "SHADOW_LEARNING_POOL_PREFER_UNEXPLORED", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_LEARNING_POOL_FEED_EVERY_N = int(
    os.getenv("SHADOW_LEARNING_POOL_FEED_EVERY_N", "3" if _LIVE_PRIORITY_SHADOW else "1")
    or (3 if _LIVE_PRIORITY_SHADOW else 1)
)
SHADOW_LEARNING_POOL_SKIP_QUEUED = os.getenv(
    "SHADOW_LEARNING_POOL_SKIP_QUEUED", "1"
).strip().lower() in ("1", "true", "yes", "on")
SHADOW_LEARNING_POOL_MIN_CANDIDATES = int(
    os.getenv("SHADOW_LEARNING_POOL_MIN_CANDIDATES", "8") or 8
)
# Reuse universe layers when scan signature unchanged (cuts ~20s universe_refresh per cycle).
SHADOW_UNIVERSE_REFRESH_EVERY_N = int(
    os.getenv("SHADOW_UNIVERSE_REFRESH_EVERY_N", "4" if _LIVE_PRIORITY_SHADOW else "2")
    or (4 if _LIVE_PRIORITY_SHADOW else 2)
)
# Cap shadow-only ranked pool per refresh (avoids O(n) penalty work on 400+ scan rows).
SHADOW_UNIVERSE_PREPARE_MAX_POOL = int(os.getenv("SHADOW_UNIVERSE_PREPARE_MAX_POOL", "120") or 120)
# Max seconds for post-scan shadow universe work (live watchlist applied before this).
POST_SCAN_UNIVERSE_BUDGET_S = float(
    os.getenv("POST_SCAN_UNIVERSE_BUDGET_S", "4.0" if _LIVE_PRIORITY_SHADOW else "8.0")
    or (4.0 if _LIVE_PRIORITY_SHADOW else 8.0)
)
SHADOW_MAX_PAIR_SHARE_24H = float(os.getenv("SHADOW_MAX_PAIR_SHARE_24H", "0.10") or 0.10)
SHADOW_ROTATION_WINDOW_HOURS = float(os.getenv("SHADOW_ROTATION_WINDOW_HOURS", "6") or 6)
SHADOW_ROTATION_APPEARANCE_THRESHOLD = int(
    os.getenv("SHADOW_ROTATION_APPEARANCE_THRESHOLD", "30") or 30
)
MAX_SAME_SECTOR_IN_WATCHLIST = int(os.getenv("MAX_SAME_SECTOR_IN_WATCHLIST", "2") or 2)
SHADOW_UNIVERSE_ENTROPY_RED = float(os.getenv("SHADOW_UNIVERSE_ENTROPY_RED", "0.30") or 0.30)
SHADOW_UNIVERSE_ENTROPY_YELLOW = float(
    os.getenv("SHADOW_UNIVERSE_ENTROPY_YELLOW", "0.60") or 0.60
)
SHADOW_LEARNING_COLLAPSE_TOP5_SHARE = float(
    os.getenv("SHADOW_LEARNING_COLLAPSE_TOP5_SHARE", "0.50") or 0.50
)

# Shadow Diversity V7.1 — deprioritize / skip re-enqueue of already-open pairs
SHADOW_DIVERSITY_V71_ENABLED = os.getenv("SHADOW_DIVERSITY_V71_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_SKIP_ENQUEUE_IF_PAIR_OPEN = os.getenv("SHADOW_SKIP_ENQUEUE_IF_PAIR_OPEN", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_MIN_UNEXPLORED_BEFORE_OPEN_SKIP = int(
    os.getenv("SHADOW_MIN_UNEXPLORED_BEFORE_OPEN_SKIP", "50") or 50
)
SHADOW_LEARNING_TIER_LOW_SAMPLES = int(os.getenv("SHADOW_LEARNING_TIER_LOW_SAMPLES", "20") or 20)
SHADOW_LEARNING_TIER_MID_SAMPLES = int(os.getenv("SHADOW_LEARNING_TIER_MID_SAMPLES", "100") or 100)
SHADOW_UNIVERSE_VOL_NORM = float(os.getenv("SHADOW_UNIVERSE_VOL_NORM", "5000000") or 5000000)
SHADOW_DIVERSITY_COOLDOWN_THRESHOLD = int(os.getenv("SHADOW_DIVERSITY_COOLDOWN_THRESHOLD", "30") or 30)
SHADOW_DIVERSITY_PENALTY = float(os.getenv("SHADOW_DIVERSITY_PENALTY", "0.15") or 0.15)
SHADOW_EXPLORATION_BONUS = float(os.getenv("SHADOW_EXPLORATION_BONUS", "0.12") or 0.12)
SHADOW_SECTOR_MAX_SHARE = float(os.getenv("SHADOW_SECTOR_MAX_SHARE", "0.40") or 0.40)
SHADOW_RANK_NEGATIVE_EXPECTANCY_CLAMP = float(
    os.getenv("SHADOW_RANK_NEGATIVE_EXPECTANCY_CLAMP", "-5000.0") or -5000.0
)  # FIX: expectancy stored in IDR (~-1000 to -2000 range), old -25 clamped all policies identically
SHADOW_RANK_RECENCY_HALF_LIFE_TRADES = float(
    os.getenv("SHADOW_RANK_RECENCY_HALF_LIFE_TRADES", "60") or 60
)
SHADOW_RANK_RECENCY_BLEND = float(os.getenv("SHADOW_RANK_RECENCY_BLEND", "0.65") or 0.65)
MOMENTUM_MIN_PREDICTIVE_CONFIDENCE = float(
    os.getenv("MOMENTUM_MIN_PREDICTIVE_CONFIDENCE", "0.62") or 0.62
)
MOMENTUM_TRAP_PROBABILITY_VETO = float(
    os.getenv("MOMENTUM_TRAP_PROBABILITY_VETO", "0.45") or 0.45
)
MOMENTUM_COOLDOWN_AFTER_LOSS_MIN = int(os.getenv("MOMENTUM_COOLDOWN_AFTER_LOSS_MIN", "45") or 45)
# Shadow-only: shorter post-loss cooldown for MOMENTUM_HUNTER learning (live keeps 45 min).
SHADOW_MOMENTUM_COOLDOWN_AFTER_LOSS_MIN = int(
    os.getenv("SHADOW_MOMENTUM_COOLDOWN_AFTER_LOSS_MIN", "10") or 10
)
MOMENTUM_COOLDOWN_SCOPE = str(os.getenv("MOMENTUM_COOLDOWN_SCOPE", "pair_strategy") or "pair_strategy")
MOMENTUM_REQUIRED_LIQUIDITY_ACCELERATION = float(
    os.getenv("MOMENTUM_REQUIRED_LIQUIDITY_ACCELERATION", "0.55") or 0.55
)
TREND_DECAY_CONFIRMATION_CYCLES = int(
    os.getenv("TREND_DECAY_CONFIRMATION_CYCLES", "8") or 8
)
SHADOW_SWING_ATR_MULTIPLIER = float(os.getenv("SHADOW_SWING_ATR_MULTIPLIER", "3.2") or 3.2)
SHADOW_SWING_STRUCTURE_BUFFER_PCT = float(
    os.getenv("SHADOW_SWING_STRUCTURE_BUFFER_PCT", "0.02") or 0.02
)
SHADOW_SWING_MIN_VOL_BUFFER_PCT = float(
    os.getenv("SHADOW_SWING_MIN_VOL_BUFFER_PCT", "0.015") or 0.015
)
SHADOW_SOFT_CYCLE_CONF_MIN = float(os.getenv("SHADOW_SOFT_CYCLE_CONF_MIN", "0.75") or 0.75)
# Capital efficiency routing
SHADOW_CAPITAL_ROUTING_ENABLED = os.getenv("SHADOW_CAPITAL_ROUTING_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_CAPITAL_ROUTING_TRACE = os.getenv("SHADOW_CAPITAL_ROUTING_TRACE", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_CAPITAL_ROTATION_TRACE = os.getenv("SHADOW_CAPITAL_ROTATION_TRACE", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_ROUTING_MULT_FLOOR = float(os.getenv("SHADOW_ROUTING_MULT_FLOOR", "0.75") or 0.75)
SHADOW_ROUTING_MULT_CEILING = float(os.getenv("SHADOW_ROUTING_MULT_CEILING", "1.25") or 1.25)
SHADOW_CLUSTER_MULT_TWO = float(os.getenv("SHADOW_CLUSTER_MULT_TWO", "0.88") or 0.88)
SHADOW_CLUSTER_MULT_MANY = float(os.getenv("SHADOW_CLUSTER_MULT_MANY", "0.72") or 0.72)
SHADOW_PAIR_CLUSTER_AWARE = os.getenv("SHADOW_PAIR_CLUSTER_AWARE", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Live execution exploratory alignment: when shadow is starved, adaptive live
# may still issue micro-size entries on high-conf candidates.
# Live production entry score gate (shadow unaffected)
LIVE_SCORE_GATE_ENABLED = os.getenv("LIVE_SCORE_GATE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Log full score breakdown for every screened live pair (not only execution-gate passers).
LIVE_SCORE_AUDIT_ALL_PAIRS = os.getenv("LIVE_SCORE_AUDIT_ALL_PAIRS", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
LIVE_MIN_ENTRY_SCORE = float(os.getenv("LIVE_MIN_ENTRY_SCORE", "4.00") or 4.00)
LIVE_PNL_ARCHIVE_PATH = os.getenv(
    "LIVE_PNL_ARCHIVE_PATH",
    os.path.join("data", "archive", "trade_history_pre_bybit.json"),
).strip()
LIVE_PNL_AUTO_ARCHIVE_ON_BOOT = os.getenv("LIVE_PNL_AUTO_ARCHIVE_ON_BOOT", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
# Streak-aware threshold escalation — graduated regulator, not a kill switch.
# After MAX_CONSECUTIVE_LOSSES, threshold rises proportionally.
# Disabled by setting LIVE_SCORE_STREAK_GATE_ENABLED=0.
LIVE_SCORE_STREAK_GATE_ENABLED = os.getenv("LIVE_SCORE_STREAK_GATE_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
LIVE_SCORE_STREAK_DELTA_MODERATE = float(os.getenv("LIVE_SCORE_STREAK_DELTA_MODERATE", "0.30") or 0.30)
LIVE_SCORE_STREAK_DELTA_HIGH = float(os.getenv("LIVE_SCORE_STREAK_DELTA_HIGH", "0.55") or 0.55)
LIVE_SCORE_STREAK_DELTA_SEVERE = float(os.getenv("LIVE_SCORE_STREAK_DELTA_SEVERE", "0.80") or 0.80)
LIVE_SCORE_STREAK_THRESHOLD_MAX = float(os.getenv("LIVE_SCORE_STREAK_THRESHOLD_MAX", "5.50") or 5.50)
LIVE_ALLOWED_EXECUTION_TIERS = str(
    os.getenv("LIVE_ALLOWED_EXECUTION_TIERS", "A,B,C") or "A,B,C"
)
# LIVE sanity gates — exchange-aware
# Bybit: semua dalam USDT
# Indodax: semua dalam IDR
# Full Bybit book — trades closed before this local-time epoch are archived and
# excluded from realized PNL + loss-streak confidence (default: first USDT deposit).
LIVE_PNL_STATS_EPOCH_TS = float(
    os.getenv("LIVE_PNL_STATS_EPOCH_TS", "1780351852") or 1780351852
)  # 2026-06-02 05:10:52 — first Bybit TRANSFER_IN
LIVE_MIN_NOTIONAL_QUOTE  = _env_float("LIVE_MIN_NOTIONAL_QUOTE", "LIVE_MIN_NOTIONAL_IDR", "5")           # 5 USDT min order
LIVE_MIN_PRICE_QUOTE     = _env_float("LIVE_MIN_PRICE_QUOTE", "LIVE_MIN_PRICE_IDR", "0.000001")  # allow micro-price coins
LIVE_MAX_PRICE_QUOTE     = _env_float("LIVE_MAX_PRICE_QUOTE", "LIVE_MAX_PRICE_IDR", "200000")  # BTC ~100k USDT
LIVE_MAX_NOTIONAL_QUOTE  = _env_float("LIVE_MAX_NOTIONAL_QUOTE", "LIVE_MAX_NOTIONAL_IDR", "50000")   # 50k USDT max per trade
LIVE_MAX_TICK_AGE_S = float(os.getenv("LIVE_MAX_TICK_AGE_S", "120") or 120)
LIVE_MAX_EXPECTED_MOVE_PCT = float(os.getenv("LIVE_MAX_EXPECTED_MOVE_PCT", "25") or 25)
LIVE_BRIDGE_ENABLED = os.getenv("LIVE_BRIDGE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
LIVE_SCORE_ADAPTIVE_THRESHOLDS = os.getenv("LIVE_SCORE_ADAPTIVE_THRESHOLDS", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
LIVE_SCORE_THRESHOLD_TRENDING = float(os.getenv("LIVE_SCORE_THRESHOLD_TRENDING", "4.50") or 4.50)
LIVE_SCORE_THRESHOLD_TRENDING_VOLATILE = float(
    os.getenv("LIVE_SCORE_THRESHOLD_TRENDING_VOLATILE", "4.20") or 4.20
)
LIVE_SCORE_THRESHOLD_CHAOTIC = float(os.getenv("LIVE_SCORE_THRESHOLD_CHAOTIC", "4.50") or 4.50)
# Bullish + SIDEWAYS / TRENDING_VOLATILE: raise live score threshold.
BULLISH_CHOPPY_REGIME_GUARD_ENABLED = os.getenv(
    "BULLISH_CHOPPY_REGIME_GUARD_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
BULLISH_CHOPPY_SCORE_PENALTY = float(os.getenv("BULLISH_CHOPPY_SCORE_PENALTY", "1.5") or 1.5)
# Live-only weak-expectancy tightening (~11% on EDGE_REQUIRED_BASE 0.45).
LIVE_WEAK_EXPECTANCY_EDGE_BOOST = float(
    os.getenv("LIVE_WEAK_EXPECTANCY_EDGE_BOOST", "0.02") or 0.02
)
# Live pair expectancy hard veto — relaxed to avoid skipping recoverable pairs.
LIVE_PAIR_EXPECTANCY_VETO_THRESHOLD = float(
    os.getenv("LIVE_PAIR_EXPECTANCY_VETO_THRESHOLD", "-0.15") or -0.15
)
LIVE_PAIR_EXPECTANCY_VETO_MIN_SAMPLES = int(
    os.getenv("LIVE_PAIR_EXPECTANCY_VETO_MIN_SAMPLES", "3") or 3
)
LIVE_SCORE_W_MQ = float(os.getenv("LIVE_SCORE_W_MQ", "2.0") or 2.0)
LIVE_SCORE_W_CONF = float(os.getenv("LIVE_SCORE_W_CONF", "2.0") or 2.0)
LIVE_SCORE_W_CONT = float(os.getenv("LIVE_SCORE_W_CONT", "1.0") or 1.0)
LIVE_SCORE_W_POLICY = float(os.getenv("LIVE_SCORE_W_POLICY", "1.0") or 1.0)
LIVE_SCORE_W_BTC = float(os.getenv("LIVE_SCORE_W_BTC", "0.5") or 0.5)
LIVE_SCORE_W_LIQ = float(os.getenv("LIVE_SCORE_W_LIQ", "0.5") or 0.5)
LIVE_SCORE_W_REGIME = float(os.getenv("LIVE_SCORE_W_REGIME", "0.5") or 0.5)
LIVE_SCORE_W_VOL = float(os.getenv("LIVE_SCORE_W_VOL", "0.5") or 0.5)
LIVE_EXPLORATORY_ALIGN_ENABLED = os.getenv("LIVE_EXPLORATORY_ALIGN_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
LIVE_EXPLORATORY_PRED_CONF_MIN = float(
    os.getenv("LIVE_EXPLORATORY_PRED_CONF_MIN", "0.60") or 0.60
)
LIVE_EXPLORATORY_CONT_MIN = float(os.getenv("LIVE_EXPLORATORY_CONT_MIN", "0.58") or 0.58)
LIVE_EXPLORATORY_SIZE_FACTOR = float(
    os.getenv("LIVE_EXPLORATORY_SIZE_FACTOR", "0.30") or 0.30
)

# ── Phase 1 Baseline Validation ─────────────────────────────────────────────
# PHASE_1_BASELINE_VALIDATION: entry frozen, exit evolution allowed, 100 closed trades.
TRADING_VALIDATION_PHASE = os.getenv(
    "TRADING_VALIDATION_PHASE", "PHASE_1_BASELINE_VALIDATION"
).strip().upper()
PHASE_1_TARGET_CLOSED_TRADES = int(os.getenv("PHASE_1_TARGET_CLOSED_TRADES", "100") or 100)
# ML_MODE=ADVISORY_ONLY → predict/log only; decision_weight (blend) = 0.
ML_MODE = os.getenv("ML_MODE", "ADVISORY_ONLY").strip().upper()
# Exit hierarchy: HARD_STOP → PROFIT_WATCH → TRAILING → PROFIT_FLOOR (last only).
EXIT_LAYER_HIERARCHY_V2 = os.getenv(
    "EXIT_LAYER_HIERARCHY_V2",
    "1"
    if TRADING_VALIDATION_PHASE == "PHASE_1_BASELINE_VALIDATION"
    else "0",
).strip().lower() in ("1", "true", "yes", "on")
# Phase 1B — gate TRAILING + PROFIT_FLOOR until profit_watch_active (+1% trigger).
# Enable explicitly for exit hierarchy validation: TRAILING_ONLY_AFTER_PROFIT_WATCH_ARM=1
TRAILING_ONLY_AFTER_PROFIT_WATCH_ARM = os.getenv(
    "TRAILING_ONLY_AFTER_PROFIT_WATCH_ARM", "1"
).strip().lower() in ("1", "true", "yes", "on")
PHASE_1B_TARGET_CLOSED_TRADES = int(os.getenv("PHASE_1B_TARGET_CLOSED_TRADES", "50") or 50)
# Profit floor / breakeven ratchet only after meaningful peak (default +1%).
PROFIT_FLOOR_MIN_PEAK_PCT = float(os.getenv("PROFIT_FLOOR_MIN_PEAK_PCT", "0.01") or 0.01)
PROFIT_FLOOR_ACTIVATE_PCT = float(os.getenv("PROFIT_FLOOR_ACTIVATE_PCT", "0.5") or 0.5)  # minimum profit % to activate floor
# Exit tuning experiment — disable TRAILING_STOP for N closes (forensic-driven).
EXIT_TUNING_TRAILING_DISABLED = os.getenv("EXIT_TUNING_TRAILING_DISABLED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
EXIT_TUNING_EXPERIMENT_TARGET = int(os.getenv("EXIT_TUNING_EXPERIMENT_TARGET", "50") or 50)
# Microstructure hard gate — trap / exec_quality / spread (final_score audit Jun 2026).
MICROSTRUCTURE_ENTRY_GATE_ENABLED = os.getenv("MICROSTRUCTURE_ENTRY_GATE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
MICROSTRUCTURE_MIN_EXEC_QUALITY = float(
    os.getenv("MICROSTRUCTURE_MIN_EXEC_QUALITY", "0.35") or 0.35
)
MICROSTRUCTURE_MAX_TRAP = float(os.getenv("MICROSTRUCTURE_MAX_TRAP", "0.45") or 0.45)
MICROSTRUCTURE_MAX_SPREAD_PCT = float(
    os.getenv("MICROSTRUCTURE_MAX_SPREAD_PCT", "0.12") or 0.12
)
MICROSTRUCTURE_REQUIRE_POPULATED = os.getenv(
    "MICROSTRUCTURE_REQUIRE_POPULATED", "1"
).strip().lower() in ("1", "true", "yes", "on")
# Entry gate calibration — 50-trade window (COMPLETE Jun 2026; default OFF).
ENTRY_GATE_CALIBRATION_ENABLED = os.getenv("ENTRY_GATE_CALIBRATION_ENABLED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
ENTRY_GATE_CALIBRATION_TARGET = int(os.getenv("ENTRY_GATE_CALIBRATION_TARGET", "50") or 50)
# Post-patch validation — risk/sizing window after ER off + grade sizing + 12 slots.
POST_PATCH_VALIDATION_ENABLED = os.getenv("POST_PATCH_VALIDATION_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
POST_PATCH_VALIDATION_TARGET = int(os.getenv("POST_PATCH_VALIDATION_TARGET", "50") or 50)
# Full ML experiment — dedicated live slots (100% model entry, isolated learning).
FULL_ML_EXPERIMENT_ENABLED = os.getenv("FULL_ML_EXPERIMENT_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# When experiment is off, lane slots are zero — rule strategies use the full book (12).
_FULL_ML_SLOT_RAW = int(os.getenv("FULL_ML_SLOT_COUNT", "2") or 2)
FULL_ML_SLOT_COUNT = max(0, _FULL_ML_SLOT_RAW) if FULL_ML_EXPERIMENT_ENABLED else 0
# When 0 (default), FULL_ML does not withhold slots from rule-based entry ceiling.
FULL_ML_RESERVE_SLOTS_FROM_BOOK = os.getenv("FULL_ML_RESERVE_SLOTS_FROM_BOOK", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
FULL_ML_MIN_PROBABILITY = float(os.getenv("FULL_ML_MIN_PROBABILITY", "0.52") or 0.52)
FULL_ML_DI_THRESHOLD = float(os.getenv("FULL_ML_DI_THRESHOLD", "4.5") or 4.5)
FULL_ML_MODEL_PATH = os.getenv(
    "FULL_ML_MODEL_PATH", os.path.join("data", "ml", "full_ml_model_bundle.joblib")
)
FULL_ML_MIN_SAMPLES = int(os.getenv("FULL_ML_MIN_SAMPLES", "20") or 20)
FULL_ML_AUTO_RETRAIN_ENABLED = os.getenv("FULL_ML_AUTO_RETRAIN_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
FULL_ML_RETRAIN_EVERY_N_CLOSES = int(os.getenv("FULL_ML_RETRAIN_EVERY_N_CLOSES", "10") or 10)
# Probe Full ML when fusion/memory rejects (before execution gate); still max N slots + risk/hard-stop.
_FULL_ML_PROBE_DEFAULT = "1" if FULL_ML_EXPERIMENT_ENABLED else "0"
FULL_ML_UNRESTRICTED_PROBE = os.getenv("FULL_ML_UNRESTRICTED_PROBE", _FULL_ML_PROBE_DEFAULT).strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
FULL_ML_UNRESTRICTED_SIZE_MULT = float(os.getenv("FULL_ML_UNRESTRICTED_SIZE_MULT", "0.35") or 0.35)
# Full ML exit — LightGBM exit urgency for FULL_ML positions only.
FULL_ML_EXIT_ENABLED = os.getenv("FULL_ML_EXIT_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
FULL_ML_EXIT_RULES_ONLY = os.getenv("FULL_ML_EXIT_RULES_ONLY", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
FULL_ML_EXIT_MIN_PROBABILITY = float(os.getenv("FULL_ML_EXIT_MIN_PROBABILITY", "0.55") or 0.55)
FULL_ML_EXIT_LOSS_CUT_PROB = float(os.getenv("FULL_ML_EXIT_LOSS_CUT_PROB", "0.48") or 0.48)
FULL_ML_EXIT_GIVEBACK_PROB = float(os.getenv("FULL_ML_EXIT_GIVEBACK_PROB", "0.50") or 0.50)
FULL_ML_EXIT_MIN_HOLD_MINUTES = float(os.getenv("FULL_ML_EXIT_MIN_HOLD_MINUTES", "3.0") or 3.0)
FULL_ML_EXIT_MODEL_PATH = os.getenv(
    "FULL_ML_EXIT_MODEL_PATH", os.path.join("data", "ml", "full_ml_exit_model_bundle.joblib")
)
FULL_ML_EXIT_MIN_SAMPLES = int(os.getenv("FULL_ML_EXIT_MIN_SAMPLES", "40") or 40)
FULL_ML_EXIT_AUTO_RETRAIN_ENABLED = os.getenv("FULL_ML_EXIT_AUTO_RETRAIN_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
FULL_ML_EXIT_RETRAIN_EVERY_N_CLOSES = int(os.getenv("FULL_ML_EXIT_RETRAIN_EVERY_N_CLOSES", "15") or 15)
# Live POST_EXIT_RUNNER audit (30m / 2h after close).
POST_EXIT_RUNNER_ENABLED = os.getenv("POST_EXIT_RUNNER_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
POST_EXIT_RUNNER_MAX_FETCH_PER_CYCLE = int(
    os.getenv("POST_EXIT_RUNNER_MAX_FETCH_PER_CYCLE", "4") or 4
)

# ── Shadow Lab → Live recommendations (safe bridge) ─────────────────────────
# SHADOW_LIVE_INFLUENCE_MULT scales advisory boosts (1.0=legacy, 1.5=moderate, 2.0=strong).
# Phase 1 default 0 — shadow observational only until re-validation (PF>1, WR>45%, n≥300).
_shadow_influence_default = (
    "0" if TRADING_VALIDATION_PHASE == "PHASE_1_BASELINE_VALIDATION" else "1.5"
)
SHADOW_LIVE_INFLUENCE_MULT = float(
    os.getenv("SHADOW_LIVE_INFLUENCE_MULT", _shadow_influence_default)
    or _shadow_influence_default
)
SHADOW_LIVE_REC_ENABLED = os.getenv("SHADOW_LIVE_REC_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_LIVE_REC_MAX_CANDIDATES = int(os.getenv("SHADOW_LIVE_REC_MAX_CANDIDATES", "16") or 16)
SHADOW_LIVE_REC_MAX_BOOST = int(os.getenv("SHADOW_LIVE_REC_MAX_BOOST", "8") or 8)
SHADOW_LIVE_REC_MIN_TRADES = int(os.getenv("SHADOW_LIVE_REC_MIN_TRADES", "6") or 6)
SHADOW_LIVE_REC_MIN_WINRATE = float(os.getenv("SHADOW_LIVE_REC_MIN_WINRATE", "0.33") or 0.33)
SHADOW_LIVE_REC_MIN_EXPECTANCY = float(os.getenv("SHADOW_LIVE_REC_MIN_EXPECTANCY", "0.02") or 0.02)
SHADOW_LIVE_REC_EDGE_BOOST = float(os.getenv("SHADOW_LIVE_REC_EDGE_BOOST", "0.04") or 0.04)
# Bonus on unified live entry score (~0–7 scale) from shadow pair experience.
SHADOW_LIVE_SCORE_BONUS_MAX = float(os.getenv("SHADOW_LIVE_SCORE_BONUS_MAX", "0.30") or 0.30)
SHADOW_LIVE_SCORE_PROBE_ENABLED = os.getenv("SHADOW_LIVE_SCORE_PROBE_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_LIVE_SCORE_PROBE_BONUS_MAX = float(
    os.getenv("SHADOW_LIVE_SCORE_PROBE_BONUS_MAX", "0.10") or 0.10
)
SHADOW_LIVE_SCORE_MIN_TRADES = int(os.getenv("SHADOW_LIVE_SCORE_MIN_TRADES", "3") or 3)
SHADOW_LIVE_REC_WATCHLIST_PRIORITY = os.getenv("SHADOW_LIVE_REC_WATCHLIST_PRIORITY", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_LIVE_HINTS_ENABLED = os.getenv("SHADOW_LIVE_HINTS_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_LIVE_HINTS_MAX_EDGE_DELTA = float(os.getenv("SHADOW_LIVE_HINTS_MAX_EDGE_DELTA", "0.04") or 0.04)
SHADOW_DISAGREE_ALERT_ENABLED = os.getenv("SHADOW_DISAGREE_ALERT_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_DISAGREE_TRAIL_TIGHTEN = os.getenv("SHADOW_DISAGREE_TRAIL_TIGHTEN", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHADOW_DISAGREE_TRAIL_MULT = float(os.getenv("SHADOW_DISAGREE_TRAIL_MULT", "0.82") or 0.82)

# ── Celah pasar — opportunity under stress (selective aggressive, not fearful) ─
STRESS_CELAH_ENABLED = os.getenv("STRESS_CELAH_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
STRESS_RS_LOOKBACK_BARS = int(os.getenv("STRESS_RS_LOOKBACK_BARS", "6") or 6)
STRESS_RS_SPREAD_MIN = float(os.getenv("STRESS_RS_SPREAD_MIN", "0.004") or 0.004)
STRESS_VOLUME_DECOUPLE_MIN = float(os.getenv("STRESS_VOLUME_DECOUPLE_MIN", "0.25") or 0.25)
STRESS_CELAH_STRONG_MIN = float(os.getenv("STRESS_CELAH_STRONG_MIN", "0.62") or 0.62)
STRESS_CELAH_MODERATE_MIN = float(os.getenv("STRESS_CELAH_MODERATE_MIN", "0.48") or 0.48)
STRESS_CELAH_MARKET_BOOST_STRONG = float(os.getenv("STRESS_CELAH_MARKET_BOOST_STRONG", "1.10") or 1.10)
STRESS_CELAH_MARKET_BOOST_MODERATE = float(os.getenv("STRESS_CELAH_MARKET_BOOST_MODERATE", "1.04") or 1.04)
STRESS_CELAH_EDGE_BOOST_STRONG = float(os.getenv("STRESS_CELAH_EDGE_BOOST_STRONG", "0.035") or 0.035)
STRESS_CELAH_EDGE_BOOST_MODERATE = float(os.getenv("STRESS_CELAH_EDGE_BOOST_MODERATE", "0.018") or 0.018)
STRESS_CELAH_SIZE_MULT_STRONG = float(os.getenv("STRESS_CELAH_SIZE_MULT_STRONG", "0.45") or 0.45)
STRESS_CELAH_SIZE_MULT_MODERATE = float(os.getenv("STRESS_CELAH_SIZE_MULT_MODERATE", "0.32") or 0.32)
STRESS_EXTREME_FEAR_SCORE_MAX = float(os.getenv("STRESS_EXTREME_FEAR_SCORE_MAX", "35.0") or 35.0)
STRESS_FEAR_SCORE_MAX = float(os.getenv("STRESS_FEAR_SCORE_MAX", "45.0") or 45.0)
STRESS_NO_CELAH_EDGE_PENALTY = float(os.getenv("STRESS_NO_CELAH_EDGE_PENALTY", "0.04") or 0.04)
STRESS_STRONG_CELAH_EDGE_DELTA = float(os.getenv("STRESS_STRONG_CELAH_EDGE_DELTA", "-0.025") or -0.025)
STRESS_MODERATE_CELAH_EDGE_DELTA = float(os.getenv("STRESS_MODERATE_CELAH_EDGE_DELTA", "-0.01") or -0.01)
STRESS_EXTREME_FEAR_TIER_C_DELTA = float(os.getenv("STRESS_EXTREME_FEAR_TIER_C_DELTA", "0.07") or 0.07)
STRESS_CELAH_DASHBOARD_N = int(os.getenv("STRESS_CELAH_DASHBOARD_N", "12") or 12)
STRESS_CELAH_WATCHLIST_INJECT = int(os.getenv("STRESS_CELAH_WATCHLIST_INJECT", "4") or 4)

# Swing learning exports (append-only JSONL in SHARED_LEARNING_DIR)
CROSS_BOT_LEARNING_ENABLED = os.getenv("CROSS_BOT_LEARNING_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SHARED_LEARNING_DIR = os.getenv(
    "SHARED_LEARNING_DIR",
    os.path.join(os.path.dirname(__file__), "data", "shared_learning"),
)
os.environ.setdefault("SHARED_LEARNING_DIR", SHARED_LEARNING_DIR)
# ══════════════════════════════════════════════════════
# PORTFOLIO INTELLIGENCE LAYER (PIL) — observe first, enforce only after proof
# ══════════════════════════════════════════════════════
PIL_OBSERVER_ENABLED = os.getenv("PIL_OBSERVER_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
PIL_SHADOW_RECOMMENDATIONS_ENABLED = os.getenv("PIL_SHADOW_RECOMMENDATIONS_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Must stay OFF until forensic audit + operator sign-off (Phase 6 GO).
PIL_ENFORCEMENT_ENABLED = os.getenv("PIL_ENFORCEMENT_ENABLED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
PIL_CORR_TIMEFRAME = os.getenv("PIL_CORR_TIMEFRAME", "1h").strip() or "1h"
PIL_SNAPSHOT_PATH = os.getenv(
    "PIL_SNAPSHOT_PATH",
    os.path.join(os.path.dirname(__file__), "data", "ops", "portfolio_intelligence.json"),
)
PIL_DECISION_LOG_PATH = os.getenv(
    "PIL_DECISION_LOG_PATH",
    os.path.join(os.path.dirname(__file__), "data", "ops", "portfolio_decision.jsonl"),
)

# ══════════════════════════════════════════════════════
# SECTOR ROTATION INTELLIGENCE — observe first, enforce only after proof
# ══════════════════════════════════════════════════════
SECTOR_ROTATION_ENABLED = os.getenv("SECTOR_ROTATION_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SECTOR_ROTATION_ENFORCEMENT = os.getenv("SECTOR_ROTATION_ENFORCEMENT", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SECTOR_ROTATION_SHADOW_ENABLED = os.getenv("SECTOR_ROTATION_SHADOW_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SECTOR_ROTATION_TOP_N = int(os.getenv("SECTOR_ROTATION_TOP_N", "3") or 3)
SECTOR_ROTATION_MIN_TRADES_FOR_PROOF = int(os.getenv("SECTOR_ROTATION_MIN_TRADES_FOR_PROOF", "50") or 50)
MAX_POSITIONS_PER_SECTOR = int(os.getenv("MAX_POSITIONS_PER_SECTOR", "2") or 2)
SECTOR_ENTRY_CONFIDENCE_BONUS = float(os.getenv("SECTOR_ENTRY_CONFIDENCE_BONUS", "0.10") or 0.10)
SECTOR_ENTRY_CONFIDENCE_PENALTY = float(os.getenv("SECTOR_ENTRY_CONFIDENCE_PENALTY", "0.10") or 0.10)
SECTOR_ALLOC_WEIGHT_RANK1 = float(os.getenv("SECTOR_ALLOC_WEIGHT_RANK1", "1.40") or 1.40)
SECTOR_ALLOC_WEIGHT_RANK2 = float(os.getenv("SECTOR_ALLOC_WEIGHT_RANK2", "1.15") or 1.15)
SECTOR_ALLOC_WEIGHT_RANK3 = float(os.getenv("SECTOR_ALLOC_WEIGHT_RANK3", "1.00") or 1.00)
SECTOR_ALLOC_WEIGHT_MID = float(os.getenv("SECTOR_ALLOC_WEIGHT_MID", "0.95") or 0.95)
SECTOR_ALLOC_WEIGHT_TAIL = float(os.getenv("SECTOR_ALLOC_WEIGHT_TAIL", "0.70") or 0.70)
SECTOR_STRENGTH_FALLBACK = float(os.getenv("SECTOR_STRENGTH_FALLBACK", "0.5") or 0.5)
SECTOR_ROTATION_SNAPSHOT_PATH = os.getenv(
    "SECTOR_ROTATION_SNAPSHOT_PATH",
    os.path.join(os.path.dirname(__file__), "data", "ops", "sector_rotation.json"),
)
SECTOR_STRENGTH_SNAPSHOT_PATH = os.getenv(
    "SECTOR_STRENGTH_SNAPSHOT_PATH",
    os.path.join(os.path.dirname(__file__), "data", "ops", "sector_strength_snapshot.jsonl"),
)
SECTOR_ROTATION_DECISION_LOG_PATH = os.getenv(
    "SECTOR_ROTATION_DECISION_LOG_PATH",
    os.path.join(os.path.dirname(__file__), "data", "ops", "sector_rotation_decision.jsonl"),
)
# Sector Commander V1 — sector-first selection
SECTOR_COMMANDER_ENABLED = os.getenv("SECTOR_COMMANDER_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
SECTOR_COMMANDER_TICK_INTERVAL_S = float(os.getenv("SECTOR_COMMANDER_TICK_INTERVAL_S", "120") or 120)
SECTOR_COMMANDER_VETO_SCORE = float(os.getenv("SECTOR_COMMANDER_VETO_SCORE", "30") or 30)
SECTOR_COMMANDER_WEAK_SCORE = float(os.getenv("SECTOR_COMMANDER_WEAK_SCORE", "40") or 40)
SECTOR_COMMANDER_EXCEPTIONAL_QUALITY = float(
    os.getenv("SECTOR_COMMANDER_EXCEPTIONAL_QUALITY", "90") or 90
)
SECTOR_COMMANDER_EARLY_FILTER_ENABLED = os.getenv(
    "SECTOR_COMMANDER_EARLY_FILTER_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
SECTOR_COMMANDER_EARLY_FILTER_SCORE = float(
    os.getenv("SECTOR_COMMANDER_EARLY_FILTER_SCORE", "35") or 35
)
SECTOR_COMMANDER_ALLOC_ELITE = float(os.getenv("SECTOR_COMMANDER_ALLOC_ELITE", "1.35") or 1.35)
SECTOR_COMMANDER_ALLOC_STRONG = float(os.getenv("SECTOR_COMMANDER_ALLOC_STRONG", "1.15") or 1.15)
SECTOR_COMMANDER_ALLOC_WEAK = float(os.getenv("SECTOR_COMMANDER_ALLOC_WEAK", "0.75") or 0.75)
SECTOR_COMMANDER_ALLOC_CRITICAL = float(os.getenv("SECTOR_COMMANDER_ALLOC_CRITICAL", "0.50") or 0.50)

# ── Cross-Sectional Alpha Engine (RS + sector breadth + leader-follower overlay) ─
CROSS_SECTIONAL_ALPHA_ENABLED = os.getenv("CROSS_SECTIONAL_ALPHA_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
CROSS_SECTIONAL_ALPHA_TICK_INTERVAL_S = float(
    os.getenv("CROSS_SECTIONAL_ALPHA_TICK_INTERVAL_S", "120") or 120
)
CROSS_SECTIONAL_SECTOR_BLOCK_BREADTH_PCT = float(
    os.getenv("CROSS_SECTIONAL_SECTOR_BLOCK_BREADTH_PCT", "25") or 25
)
CROSS_SECTIONAL_EXCEPTIONAL_QUALITY = float(
    os.getenv("CROSS_SECTIONAL_EXCEPTIONAL_QUALITY", "88") or 88
)
CROSS_SECTIONAL_ALPHA_WEAK_CONVICTION_MIN = float(
    os.getenv("CROSS_SECTIONAL_ALPHA_WEAK_CONVICTION_MIN", "55") or 55
)

# ── Market Conviction Engine ───────────────────────────────────────────────────
MARKET_CONVICTION_ENABLED = os.getenv("MARKET_CONVICTION_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
MARKET_CONVICTION_DEFENSIVE_CONSENSUS_BOOST = float(
    os.getenv("MARKET_CONVICTION_DEFENSIVE_CONSENSUS_BOOST", "20") or 20
)
MARKET_CONVICTION_LOG_EVERY_N = int(os.getenv("MARKET_CONVICTION_LOG_EVERY_N", "5") or 5)
MARKET_CONVICTION_WEIGHT_BREADTH = float(os.getenv("MARKET_CONVICTION_WEIGHT_BREADTH", "1") or 1)
MARKET_CONVICTION_WEIGHT_SECTOR_HEALTH = float(
    os.getenv("MARKET_CONVICTION_WEIGHT_SECTOR_HEALTH", "1") or 1
)
MARKET_CONVICTION_WEIGHT_BTC_TREND = float(os.getenv("MARKET_CONVICTION_WEIGHT_BTC_TREND", "1") or 1)
MARKET_CONVICTION_WEIGHT_BTC_MOMENTUM = float(
    os.getenv("MARKET_CONVICTION_WEIGHT_BTC_MOMENTUM", "1") or 1
)
MARKET_CONVICTION_WEIGHT_MARKET_PARTICIPATION = float(
    os.getenv("MARKET_CONVICTION_WEIGHT_MARKET_PARTICIPATION", "1") or 1
)
MARKET_CONVICTION_WEIGHT_VOLUME_PARTICIPATION = float(
    os.getenv("MARKET_CONVICTION_WEIGHT_VOLUME_PARTICIPATION", "1") or 1
)
MARKET_CONVICTION_WEIGHT_RISK_ENVIRONMENT = float(
    os.getenv("MARKET_CONVICTION_WEIGHT_RISK_ENVIRONMENT", "1") or 1
)
MARKET_CONVICTION_WEIGHT_HARD_STOP_ENVIRONMENT = float(
    os.getenv("MARKET_CONVICTION_WEIGHT_HARD_STOP_ENVIRONMENT", "1") or 1
)

# ── Entry Quality Commander ────────────────────────────────────────────────────
ENTRY_QUALITY_COMMANDER_ENABLED = os.getenv("ENTRY_QUALITY_COMMANDER_ENABLED", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)

os.environ.setdefault(
    "CROSS_BOT_LEARNING_ENABLED",
    "1" if CROSS_BOT_LEARNING_ENABLED else "0",
)


# ══════════════════════════════════════════════════════════════════════
#  PAKET HERMES 2026-09-16 — hanya bagian yang lolos review
#  (AI_ENABLED / gate veto AI sengaja TIDAK diambil — lihat AUDIT_FORENSIC)
# ══════════════════════════════════════════════════════════════════════

# ── AUDIT: simpan skor keputusan ke trade history (RUSAK-1, diterima) ──
# Sebelumnya final_edge_score / calibrated_confidence / trap_probability
# dihitung tapi tidak disimpan, jadi mustahil menguji apakah skor tinggi
# menghasilkan trade bagus. Sekarang tersimpan Signal -> Position ->
# TradeRecord. Knob ini hanya untuk debugging; normalnya selalu aktif.
AUDIT_SNAPSHOT_ENABLED = os.getenv("AUDIT_SNAPSHOT_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)

# ── RISK-BASED SIZING (RUSAK-4) — modul ADA tapi BELUM DISAMBUNGKAN ────
# apply_risk_cap() tidak dipanggil dari mana pun; nilai di bawah inert.
# Sengaja: pada notional sekarang plafon 1% tidak akan pernah mengikat
# (1.250 dgn stop 2,5% = risiko 0,31% equity), dan arah kerja kita justru
# menaikkan utilisasi modal. Jangan sambungkan tanpa mengukur ulang.
RISK_SIZING_ENABLED = os.getenv("RISK_SIZING_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)
RISK_SIZING_MODE = os.getenv("RISK_SIZING_MODE", "cap").strip().lower()
RISK_PER_TRADE_PCT = float(os.getenv("RISK_PER_TRADE_PCT", "1.0") or 1.0)
RISK_SIZING_MIN_PCT = float(os.getenv("RISK_SIZING_MIN_PCT", "0.25") or 0.25)
RISK_SIZING_MAX_PCT = float(os.getenv("RISK_SIZING_MAX_PCT", "2.0") or 2.0)
RISK_SIZING_MAX_POSITION_PCT = float(
    os.getenv("RISK_SIZING_MAX_POSITION_PCT", "0") or 0
)

# ══════════════════════════════════════════════════════════════════════
#  JALUR LLM — eksperimen terisolasi (2026-09-17)
#  core/experiments/llm_lane.py — pola sama dengan short_lane:
#  modal sendiri, buku sendiri, NOL sentuhan ke jalur utama.
# ── BUKU HERMES (opsi B, 2026-09-17) ─────────────────────────────────
#  Buku simulasi tempat Hermes (agen VPS) mengambil keputusan, memakai
#  konteks yang lebih luas dari rule engine (berita, aliran institusi,
#  stres makro). Terisolasi persis seperti short_lane: modal sendiri,
#  tidak menyentuh ekuitas engine, tidak ada order. Default MATI.
HERMES_BRAIN_ENABLED = os.getenv("HERMES_BRAIN_ENABLED", "0").strip().lower() in (
    "1", "true", "yes", "on",
)
HERMES_BRAIN_CAPITAL = float(os.getenv("HERMES_BRAIN_CAPITAL", "10000") or 10000)
HERMES_BRAIN_MAX_POSITIONS = int(os.getenv("HERMES_BRAIN_MAX_POSITIONS", "5") or 5)
HERMES_BRAIN_POSITION_PCT = float(os.getenv("HERMES_BRAIN_POSITION_PCT", "0.18") or 0.18)
HERMES_BRAIN_FEE_RT = float(os.getenv("HERMES_BRAIN_FEE_RT", "0.0015") or 0.0015)
HERMES_BRAIN_MAX_DECISIONS_DAY = int(
    os.getenv("HERMES_BRAIN_MAX_DECISIONS_DAY", "40") or 40
)
HERMES_BRAIN_MAX_DECISION_AGE_S = float(
    os.getenv("HERMES_BRAIN_MAX_DECISION_AGE_S", "900") or 900
)


#  Semua default MATI. Menyalakan butuh LLM_LANE_ENABLED=1 di .env.
# ══════════════════════════════════════════════════════════════════════
LLM_LANE_ENABLED = os.getenv("LLM_LANE_ENABLED", "0").strip().lower() in (
    "1", "true", "yes", "on",
)
LLM_LANE_CAPITAL = float(os.getenv("LLM_LANE_CAPITAL", "10000") or 10000)
LLM_LANE_MAX_POSITIONS = int(os.getenv("LLM_LANE_MAX_POSITIONS", "5") or 5)
LLM_LANE_POSITION_PCT = float(os.getenv("LLM_LANE_POSITION_PCT", "0.18") or 0.18)
# Pagar biaya: batas panggilan LLM per hari. Pada ~40/hari dengan Haiku
# biayanya di bawah $4/bulan. 0 = tanpa batas (tidak disarankan).
LLM_LANE_MAX_DECISIONS_DAY = int(os.getenv("LLM_LANE_MAX_DECISIONS_DAY", "40") or 40)

# ── PATCH-23: universe quality tiers (18 Sep 2026) ─────────────────────
# Disesuaikan prinsip modal pemilik (4 slot x 25% per posisi):
#   likuiditas $2jt -> order $7.500 = 0,375% volume harian (slippage kecil)
#   ATR 2%          -> biaya 0,2% relatif kecil terhadap rentang
# Refresh tiap 3 hari (pair baru masuk, pair mati keluar).
UNIVERSE_MIN_TURNOVER_QUOTE = float(
    os.getenv("UNIVERSE_MIN_TURNOVER_QUOTE", "2000000") or 2000000
)
UNIVERSE_MIN_ATR_PCT = float(os.getenv("UNIVERSE_MIN_ATR_PCT", "2.0") or 2.0)
UNIVERSE_TIER_TTL_DAYS = float(os.getenv("UNIVERSE_TIER_TTL_DAYS", "3") or 3)
UNIVERSE_TIER_ENABLED = os.getenv("UNIVERSE_TIER_ENABLED", "1").strip().lower() in (
    "1", "true", "yes", "on",
)

LANGKAH_SL_FIX_PCT = float(os.getenv("LANGKAH_SL_FIX_PCT", "0.08") or 0.08)

TP_CEILING_PCT = float(os.getenv("TP_CEILING_PCT", "0.24") or 0.24)

# ── LANGKAH 3/4 (18 Sep 2026): waktu = masukan, bukan pemutus ─────
# Pemilik: "Time hold tidak menjadi pemutus posisi apakah bertahan
# atau tidak, mungkin hanya pemberi masukan."
# MAX_HOLD_MINUTES=0 = nonaktif. Posisi keluar HANYA via SL/TP/trail.
WAKTU_HANYA_MASUKAN = os.getenv("WAKTU_HANYA_MASUKAN", "1").strip().lower() in (
    "1", "true", "yes", "on",
)

# ── PATCH 46 (18 Sep 2026): gate sector_commander harus tetap dicatat ──
# Gate dimatikan karena ambang 32 > nilai maks nyata 30 (menolak 100%
# kandidat). Tapi nasib harga WAJIB tetap dicatat supaya bisa divonis.
SECTOR_COMMANDER_LOG_ALWAYS = os.getenv(
    "SECTOR_COMMANDER_LOG_ALWAYS", "1"
).strip().lower() in ("1", "true", "yes", "on")

# ── PERBAIKAN-B (18 Sep 2026): HOLD MINIMUM untuk posisi PROFIT ────
# Pemilik: "kalau posisi profit >=2% dan belum kena SL, JANGAN keluar
# sebelum 4 jam."
# HANYA menahan exit profit parsial; SL/TP/risiko tetap bekerja.
PROFIT_HOLD_MIN_ENABLED = os.getenv(
    "PROFIT_HOLD_MIN_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")
PROFIT_HOLD_MIN_HOURS = float(os.getenv("PROFIT_HOLD_MIN_HOURS", "4") or 4.0)
PROFIT_HOLD_MIN_TRIGGER_PCT = float(
    os.getenv("PROFIT_HOLD_MIN_TRIGGER_PCT", "0.02") or 0.02
)

# ── SL/TP ADAPTIF dari RENTANG HARIAN (18 Sep 2026) ─────────────
# Pemilik: "candle hype dalam 1 hari lebar sekali. kita harus
# sesuaikan ini. sedangkan target kita besar."
# Bukti candle 1D: HYPE rentang 5-7%, WIF 7,9%, ARB 5,9%, BTC 2,5%.
# SL FIX 8% salah: BTC 3,22x rentang (lebar), UNI 1,12x (tipis).
# Modul: core/analysis/adaptive_sltp_by_range.py
#   SL = 1,5x rentang harian median (clamp 3%-25%)
#   TP = 3,0x rentang harian median (RR 2,0)
#   cache 24 jam di data/analysis/adaptive_sltp_cache.json
ADAPTIVE_SLTP_ENABLED = os.getenv(
    "ADAPTIVE_SLTP_ENABLED", "1"
).strip().lower() in ("1", "true", "yes", "on")

# PATCH X3 (23 Sep 2026): batas jumlah pair Bybit untuk cache SL/TP adaptif.
# Sebelumnya _universe_bybit(120) memotong 391 pair Bybit -> HYPE/USDT (idx 332)
# tidak pernah masuk cache dan selalu dapat SL fallback 8,33%.
ADAPTIVE_SLTP_BYBIT_LIMIT = int(os.getenv(
    "ADAPTIVE_SLTP_BYBIT_LIMIT", "400"
))

# ── PERBAIKAN-S2 (19 Sep 2026): konstanta gate stoch di config ──────────
# Sebelumnya main.py:3833 membaca getattr(config, "STOCH_GATE_TIMEFRAME", "1d")
# padahal konstanta ini TIDAK ADA di config -> selalu pakai default keras.
# Modul core/experiments/stoch_entry_gate.py membaca .env sendiri, jadi .env
# tetap berpengaruh di sana; tapi main.py tidak. Sekarang disatukan.
# ── GATE VOLATILITAS PASAR (Y3, 20 Sep 2026) ────────────────────────
# Dasar: volatilitas pasar yang ekstrem menurunkan kualitas sinyal.
# FAIL-OPEN: kalau data kurang -> jangan blokir.
MARKET_VOLATILITY_GATE_ENABLED = (os.getenv("MARKET_VOLATILITY_GATE_ENABLED", "0") == "1")
MARKET_VOLATILITY_P75 = float(os.getenv("MARKET_VOLATILITY_P75", "0.75") or 0.75)
MARKET_VOLATILITY_WINDOW_DAYS = int(os.getenv("MARKET_VOLATILITY_WINDOW_DAYS", "250") or 250)

STOCH_GATE_TIMEFRAME = os.getenv("STOCH_GATE_TIMEFRAME", "1d")   # HARIAN (pemilik)
STOCH_GATE_ENABLED = os.getenv("STOCH_GATE_ENABLED", "0").strip().lower() in (
    "1", "true", "yes", "on"
)
STOCH_GATE_RSI_MAX = float(os.getenv("STOCH_GATE_RSI_MAX", "40"))

STOCH_BYPASS_MAX_TF = os.getenv("STOCH_BYPASS_MAX_TF", "1h").strip().lower()
STOCH_BYPASS_BLOCK_BEAR = os.getenv(
    "STOCH_BYPASS_BLOCK_BEAR", "1").strip().lower() in ("1", "true", "yes", "on")


# ── PERBAIKAN-U2 (19 Sep 2026): MAJOR_MAX_TP_PCT belum terdaftar ────────
# asset_classifier.py:205 membaca getattr(config, "MAJOR_MAX_TP_PCT", 0.055)
# tapi konstanta ini TIDAK ADA di config -> selalu default 0,055.
# Akibat TERUKUR: TP adaptif 16,65% dipotong jadi 5,50%, sementara SL
# tetap 6,00% -> RR akhir 0,92 (< 1,0) -> bertentangan dgn MIN_RISK_REWARD=2,0.
# Strategi pemilik: TP = 3,0x rentang harian (major 15-21%).
MAJOR_MAX_TP_PCT = float(os.getenv("MAJOR_MAX_TP_PCT", "0.20") or 0.20)
# MAJOR_MAX_SL_PCT sudah ada di baris 1339 (0,05). Dinaikkan agar tidak
# memotong SL adaptif (3-11%). Nilai 0,20 = pengaman atas saja.
FEAR_BOUNCE_GATE_ENABLED = bool(int(os.getenv("FEAR_BOUNCE_GATE_ENABLED", "0")))  # H36


# ══════════════════════════════════════════════════════════════════════
#  OTAK KEPUTUSAN — wewenang & pagar  (25 Sep 2026)
#
#  Pemilik memutuskan Hermes menjadi otak utama: entry, exit, dan ukuran
#  posisi. Blok ini adalah satu-satunya tempat wewenang itu disetel.
#
#  BRAIN_AUTHORITY:
#     "rule"   -> rule engine memutuskan (perilaku lama)
#     "hermes" -> Hermes memutuskan; rule engine hanya mencatat bayangan
#     "off"    -> tidak ada yang membuka posisi (pemeliharaan)
#
#  Default "rule" DISENGAJA. Perpindahan wewenang harus tindakan sadar
#  di .env, bukan sesuatu yang aktif sendiri karena kode ter-deploy.
# ══════════════════════════════════════════════════════════════════════
BRAIN_AUTHORITY = str(os.getenv("BRAIN_AUTHORITY", "rule") or "rule").strip().lower()

# ── Pagar. Hermes MENGUSULKAN, angka di bawah MEMUTUSKAN. ────────────
#
#  Dasar angkanya, dari buku hermes_brain yang sudah berjalan:
#    - 10 posisi x 9% = 90% eksposur; 5 x 18% sebelumnya juga 90%.
#      Menaikkan jumlah tanpa mengecilkan ukuran menembus 100% dan
#      membuat kas negatif — "death spiral" yang diperangi H14.
#    - Satu posisi per pair: kebanyakan keputusan Hermes adalah pengulangan
#      pair yang sama. Tanpa aturan ini buku menumpuk
#      di satu pair dan hasilnya mengukur pair, bukan strategi.
#
#  core/brain/guardrails.py punya langit-langit MUTLAK yang tidak bisa
#  dilewati nilai di sini — supaya satu typo (0.9 alih-alih 0.09) tidak
#  berubah jadi posisi 90% ekuitas.
BRAIN_MAX_SIZE_PCT = float(os.getenv("BRAIN_MAX_SIZE_PCT", "0.09") or 0.09)
BRAIN_MAX_EXPOSURE = float(os.getenv("BRAIN_MAX_EXPOSURE", "0.90") or 0.90)
BRAIN_MAX_POSITIONS = int(os.getenv("BRAIN_MAX_POSITIONS", "10") or 10)
BRAIN_MAX_DAILY_LOSS_PCT = float(os.getenv("BRAIN_MAX_DAILY_LOSS_PCT", "0.05") or 0.05)
BRAIN_ONE_POSITION_PER_PAIR = os.getenv(
    "BRAIN_ONE_POSITION_PER_PAIR", "1"
).strip().lower() in ("1", "true", "yes", "on")

BRAIN_MAX_STOP_PCT = float(os.getenv("BRAIN_MAX_STOP_PCT", "0.08") or 0.08)
BRAIN_MIN_RR = float(os.getenv("BRAIN_MIN_RR", "1.5") or 1.5)

# ── Buku simulasi hermes_brain saat wewenang berpindah ───────────────
#  Default MATI saat BRAIN_AUTHORITY="hermes": keputusan yang sama sudah
#  dieksekusi di jalur utama, jadi menjalankan buku simulasi berarti satu
#  keputusan dipakai dua kali (pseudo-replikasi di `hasil_saya`).
#  Set 1 hanya untuk perbandingan yang disengaja.
HERMES_BRAIN_FORCE = os.getenv("HERMES_BRAIN_FORCE", "0").strip().lower() in (
    "1", "true", "yes", "on",
)

# ── Masa berlaku keputusan Hermes (25 Sep 2026) ──────────────────────
#  HARUS LEBIH LAMA dari periode kirim Hermes, atau bot kelaparan.
#
#  Ditemukan beberapa jam setelah wewenang berpindah: Hermes menulis
#  tiap 15 menit dan TTL juga 15 menit, sehingga tiap keputusan
#  kedaluwarsa tepat saat batch berikutnya tiba. 297 dari 300 keputusan
#  ditolak "basi"; hanya 1 yang pernah jadi posisi.
#
#  1200 detik = 20 menit -> 5 menit tumpang tindih atas kadens 15 menit.
#  KALAU KADENS HERMES BERUBAH, ANGKA INI HARUS IKUT.
BRAIN_DECISION_TTL_S = float(os.getenv("BRAIN_DECISION_TTL_S", "1200") or 1200)

BOT_ENTRY_DISABLED = bool(int(os.getenv("BOT_ENTRY_DISABLED", "0")))

LLM_LOCAL_TIMEOUT = int(os.getenv("LLM_LOCAL_TIMEOUT", "5") or 5)
