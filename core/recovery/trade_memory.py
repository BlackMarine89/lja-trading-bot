from __future__ import annotations

"""
trade_memory.py — Adaptive Intelligence Storage  (PATCHED: Swing AI)
─────────────────────────────────────────────────────────────────────
New capabilities:
  • Feature snapshots stored per trade (BTC bias, continuation, ML conf, etc.)
  • Setup cluster analysis: winning/losing setup combinations tracked
  • Adaptive confidence calibration: score_weight() now considers setup context
  • BTC-neutral effectiveness tracking
  • Pullback effectiveness tracking
  • Trade quality analytics: hold quality, premature stopouts, late entries

All existing public API preserved:
  record_trade(), score_weight(), log_learning_summary(),
  compute_stats(), write_daily_summary(), write_live_positions(),
  print_terminal_summary(), append_equity_point()

Trade history files live under <repo>/data/ (path relative to this module, not cwd).
On disk failure, record_trade raises TradePersistenceError after logging.
"""


import csv
import hashlib
import json
import logging
import os
import shutil
import time
import datetime
from dataclasses import dataclass, field, asdict, fields
from collections import defaultdict
from typing import TYPE_CHECKING, Optional

import config

if TYPE_CHECKING:
    from execution import Position

log = logging.getLogger("trade_memory")


class TradePersistenceError(RuntimeError):
    """Raised when a closed trade cannot be written to disk (JSONL/CSV)."""


# Paths anchored to this package so cwd does not break persistence (systemd, cron).
_THIS_DIR   = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT  = os.path.abspath(os.path.join(_THIS_DIR, "..", ".."))
_DATA_DIR   = os.path.join(_REPO_ROOT, "data")
_TRADES_FILE = os.path.join(_DATA_DIR, "trades.jsonl")
_CSV_FILE    = os.path.join(_DATA_DIR, "trade_history.csv")
_DAILY_FILE  = os.path.join(_DATA_DIR, "daily_summary.json")
_LIVE_FILE   = os.path.join(_DATA_DIR, "live_positions.json")
_EQUITY_FILE = os.path.join(_DATA_DIR, "equity_curve.csv")
_CLUSTER_FILE = os.path.join(_DATA_DIR, "setup_clusters.json")
_AUDIT_FILE = os.path.join(_DATA_DIR, "trade_audit.log")

_ROLLING_WINDOW  = 20
_MIN_TRADES      = 5

valid_strategies = {"TREND", "MEAN_REV", "BREAKOUT"}

_RUNTIME_STATE_FILE = os.path.join(_DATA_DIR, "live", "runtime_state.json")
_CAPITAL_FILE = os.path.join(_REPO_ROOT, "capital.json")


def _trade_quote_pnl(rec: dict) -> float:
    for key in ("realized_pnl_quote", "pnl_quote", "pnl"):
        raw = rec.get(key)
        if raw is None:
            continue
        try:
            return float(raw)
        except (TypeError, ValueError):
            continue
    return 0.0


def _trade_closed_date(rec: dict) -> str:
    closed_str = str(rec.get("closed_at_str") or "")
    if len(closed_str) >= 10:
        return closed_str[:10]
    raw_ts = rec.get("closed_at")
    if raw_ts is not None:
        try:
            return datetime.datetime.fromtimestamp(float(raw_ts)).date().isoformat()
        except (TypeError, ValueError, OSError):
            pass
    return ""


def _is_phantom_daily_trade(rec: dict) -> bool:
    try:
        from core.execution.exit_failure_classifier import is_reconciliation_phantom_trade

        return bool(is_reconciliation_phantom_trade(rec))
    except Exception:
        return False


def _equity_baseline_for_daily_pct() -> float:
    for path in (_RUNTIME_STATE_FILE, _CAPITAL_FILE):
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(raw, dict):
            continue
        for key in (
            "starting_capital",
            "net_invested_capital",
            "baseline_equity_usdt",
            "total_equity_usdt",
        ):
            val = raw.get(key)
            if val is not None:
                try:
                    baseline = float(val)
                except (TypeError, ValueError):
                    continue
                if baseline > 0:
                    return baseline
    return 1000.0


def compute_daily_summary(for_date: datetime.date | None = None) -> dict:
    """
    Build today's dashboard summary from closed trades (trades.jsonl).

    ``total_pnl_pct`` is portfolio return (sum quote PnL / equity baseline),
    not the sum of per-trade ``pnl_pct`` values (which inflates to -90%+ on churn).
    Win rate counts trades with realized quote PnL > 0.
    """
    _ensure_data_dir()
    day = for_date or datetime.date.today()
    day_str = day.isoformat()
    baseline = _equity_baseline_for_daily_pct()

    seen_ids: set[str] = set()
    today_trades: list[dict] = []
    excluded_phantoms = 0
    try:
        from core.ops.paper_baseline import ts as _bl_ts, sejak_baseline as _bl_ok
        _bl_t0 = _bl_ts()
    except Exception:
        _bl_t0, _bl_ok = 0.0, (lambda _t, _b=None: True)
    for rec in _load_history():
        if _trade_closed_date(rec) != day_str:
            continue
        if _bl_t0 > 0 and not _bl_ok(rec, _bl_t0):      # hanya trade sejak baseline reset PnL
            continue
        if _is_phantom_daily_trade(rec):
            excluded_phantoms += 1
            continue
        tid = str(rec.get("trade_id") or rec.get("trade_uuid") or "")
        dedupe_key = tid or f"{rec.get('pair')}|{rec.get('closed_at_str')}|{_trade_quote_pnl(rec)}"
        if dedupe_key in seen_ids:
            continue
        seen_ids.add(dedupe_key)
        today_trades.append(rec)

    total_quote = sum(_trade_quote_pnl(t) for t in today_trades)
    wins = sum(1 for t in today_trades if _trade_quote_pnl(t) > 0)
    total_trades = len(today_trades)
    portfolio_pct = (total_quote / baseline * 100.0) if baseline > 0 else 0.0

    strat_stats: dict[str, dict] = {}
    for rec in today_trades:
        strategy = str(rec.get("strategy") or "UNKNOWN")
        bucket = strat_stats.setdefault(
            strategy,
            {"trades": 0, "wins": 0, "pnl_quote": 0.0},
        )
        bucket["trades"] += 1
        q = _trade_quote_pnl(rec)
        bucket["pnl_quote"] += q
        if q > 0:
            bucket["wins"] += 1

    strategies_out: dict[str, dict] = {}
    for name in sorted(set(strat_stats) | valid_strategies):
        s = strat_stats.get(name)
        if not s:
            strategies_out[name] = {
                "trades": 0,
                "wins": 0,
                "win_rate": 0.0,
                "pnl_quote": 0.0,
                "pnl_pct": 0.0,
                "weight": score_weight(name),
            }
            continue
        n = int(s["trades"])
        w = int(s["wins"])
        q = float(s["pnl_quote"])
        strategies_out[name] = {
            "trades": n,
            "wins": w,
            "win_rate": round(w / n * 100.0, 1) if n else 0.0,
            "pnl_quote": round(q, 4),
            "pnl_pct": round(q / baseline * 100.0, 4) if baseline > 0 else 0.0,
            "weight": score_weight(name),
        }

    # Read current equity from heartbeat or runtime state
    _equity = 0.0
    _dd_pct = 0.0
    _positions = []
    try:
        _hb_path = os.path.join(_DATA_DIR, "live", "heartbeat.json")
        if os.path.exists(_hb_path):
            with open(_hb_path) as _f:
                _hb = json.load(_f)
            _equity = float(_hb.get("equity_quote", 0) or 0)
    except Exception:
        pass
    try:
        _rs_path = os.path.join(_DATA_DIR, "live", "runtime_state.json")
        if os.path.exists(_rs_path):
            with open(_rs_path) as _f:
                _rs = json.load(_f)
            for _p in (_rs.get("positions") or []):
                _positions.append({
                    "pair": str(_p.get("pair", "")),
                    "pnl_pct": float(_p.get("unrealized_pnl_pct", 0) or 0),
                    "hold_min": float(_p.get("hold_minutes", 0) or 0),
                    "style": str(_p.get("trading_style", "") or ""),
                    "entry_reason": str(_p.get("entry_reason", "") or ""),
                })
    except Exception:
        pass
    if _equity > 0 and baseline > 0:
        _dd_pct = ((_equity - baseline) / baseline) * 100.0

    return {
        "date": day_str,
        "total_trades": total_trades,
        "wins": wins,
        "win_rate": round(wins / total_trades * 100.0, 1) if total_trades else 0.0,
        "total_pnl_quote": round(total_quote, 4),
        "total_pnl_pct": round(portfolio_pct, 4),
        "equity": round(_equity, 2),
        "equity_baseline": round(baseline, 2),
        "drawdown_pct": round(_dd_pct, 2),
        "positions": _positions,
        "excluded_phantoms": excluded_phantoms,
        "method": "portfolio_quote",
        "strategies": strategies_out,
    }


def _ensure_data_dir() -> None:
    os.makedirs(_DATA_DIR, exist_ok=True)


def _count_text_lines(path: str) -> int:
    if not os.path.isfile(path):
        return 0
    try:
        with open(path, "rb") as f:
            return sum(1 for _ in f)
    except OSError:
        return 0


def _append_trade_audit(rec: dict) -> None:
    """Append a verification row to trade_audit.log (post-persist)."""
    _ensure_data_dir()
    jl = _count_text_lines(_TRADES_FILE)
    cl = _count_text_lines(_CSV_FILE)
    payload = {
        "event": "TRADE_AUDIT",
        "ts": time.time(),
        "trade_id": rec.get("trade_id", ""),
        "pair": rec.get("pair", ""),
        "jsonl_line_count": jl,
        "csv_line_count": cl,
        "row_sha16": hashlib.sha256(
            json.dumps(rec, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()[:16],
    }
    try:
        with open(_AUDIT_FILE, "a") as af:
            af.write(json.dumps(payload, default=str) + "\n")
            af.flush()
            os.fsync(af.fileno())
        log.info(
            "[AUDIT] trade_audit ok trade_id=%s jsonl_lines=%s csv_lines=%s sha16=%s",
            payload["trade_id"],
            jl,
            cl,
            payload["row_sha16"],
        )
    except Exception as e:
        log.exception("[AUDIT] trade_audit.log write failed — %s", e)
        raise TradePersistenceError(f"trade_audit.log append failed: {e}") from e


# ══════════════════════════════════════════════
# TRADE RECORD
# ══════════════════════════════════════════════
@dataclass
class TradeRecord:
    # Identity
    trade_id:      str
    pair:          str
    direction:     str

    # Strategy context
    strategy:      str
    regime:        str
    signal_score:  int

    # Entry indicators
    entry_price:   float
    atr_pct:       float
    rsi_at_entry:  float = 0.0
    adx_at_entry:  float = 0.0

    # SL/TP context
    sl_pct:        float = 0.0
    tp_pct:        float = 0.0
    rr_planned:    float = 0.0

    # Outcome
    exit_price:    float = 0.0
    pnl_quote:       float = 0.0
    pnl_pct:       float = 0.0
    result:        str   = ""
    exit_reason:   str   = ""
    hold_minutes:  float = 0.0
    max_profit_pct: float = 0.0

    # Context
    btc_bias:         str   = ""
    rebound_score:    int   = 0
    ml_confidence:    float = 0.0    # NEW
    final_score:      float = 0.0    # NEW: weighted composite score
    continuation_quality: float = 0.0  # NEW
    regime_strength:  int   = 0      # NEW
    vol_ratio:        float = 1.0    # NEW

    # ── DECISION AUDIT (why the bot entered) ────────────────────────────
    # Persisted so history can be segmented by decision quality. Without
    # these, threshold tuning (FUSION_*, MIN_EDGE, confidence floors) runs
    # blind: there is no way to check whether a high score predicted a win.
    final_edge_score:     float = 0.0   # layer-5 fusion output
    calibrated_confidence: float = 0.0  # calibrator output at entry
    trap_probability:     float = 0.0   # trap estimate at entry
    structure_score:      float = 0.0   # layer-2 structure quality
    memory_adjustment:    float = 0.0   # layer-4 memory adj (capped +-0.06)

    # Quality analytics (NEW)
    mae_pct:        float = 0.0    # max adverse excursion
    mfe_pct:        float = 0.0    # max favourable excursion
    hold_quality:   str   = ""     # "premature_stop" | "well_timed" | "late_entry" | ""

    # Timestamps
    opened_at:     float = 0.0
    closed_at:     float = field(default_factory=time.time)
    closed_at_str: str   = ""

    # Two-book outcome (clean bot vs system failure vs excluded)
    trade_outcome_class: str = "clean"
    system_failure_reason: str = ""
    counts_toward_strategy_learning: bool = True

    # ── KONTEKS BERITA & FLOW (diperbaiki 2026-09-17) ────────────────────
    # Patch 17/09 11:40 menambahkan 14 kwarg ke record_trade() tapi hanya 5
    # field ke kelas ini. Sembilan di bawah tidak pernah dideklarasikan,
    # sehingga TradeRecord.__init__() melempar:
    #     unexpected keyword argument 'news_macro_level'
    #
    # Akibatnya berantai dan senyap: record_trade() crash -> event EXIT tidak
    # pernah masuk trade_ledger.jsonl -> closed_positions.json berhenti
    # diperbarui (baris terakhir 15/09 10:11) -> trade_history.json tidak
    # pernah dibuat -> dashboard kosong. Dompet & Telegram memakai jalur lain
    # sehingga keduanya tetap benar — itu yang membuat kerusakan ini terlihat
    # seperti "trade ada tapi tidak tercatat" alih-alih seperti error.
    #
    # Default None (bukan 0.0) untuk yang numerik: 0.0 tidak bisa dibedakan
    # dari "tidak ada data", dan jebakan itu sudah tiga kali menipu proyek ini.
    news_macro_level: str = ""
    news_macro_score: float | None = None
    news_sector_score: float | None = None
    news_institutional: float | None = None
    news_adjustment_pct: float | None = None
    news_narrative: str = ""
    news_source_ok: bool = False
    # PATCH M3: wadah field M2 (crowding/funding). None = tidak direkam,
    # BUKAN 0.0 — supaya "nol" tidak tertukar dengan "tidak ada data".
    funding_at_entry: float | None = None
    crowding_label: str = ""
    # A5b: timeframe gate saat entry (mis. "1d") — sebelumnya TIDAK ADA slot
    # di TradeRecord sehingga nilai dari strategy.py:1463 hilang saat disimpan.
    entry_tf: str = ""
    entry_reason: str = ""
    confidence_at_entry: float = 0.0
    flow_bias_at_entry: str = ""
    rotation_strength: float | None = None

    # ── PATCH 36: JEJAK PQS (2026-09-18) ─────────────────────────────
    # PQS dipakai untuk MEMUTUS keluar/membuang posisi:
    #   PQS_EXIT_THRESHOLD = 0.1     (exit kalau kualitas < 0.1)
    #   ROTASI victim     <= 0.35    (buang posisi lemah)
    # Tanpa jejak per-trade, apakah ambang itu memotong pemenang
    # TIDAK BISA DIJAWAB.
    # Konvensi: -1.0 = belum pernah diukur; 0.0 = nilai sah; None = N/A.
    pqs_at_exit:     float | None = None   # PQS saat keluar
    pqs_min_seen:    float | None = None   # TERENDAH selama ditahan
    pqs_min_state:   str   = ""            # state saat terendah
    pqs_n_samples:   int   = 0             # 0 = tidak pernah diukur
    pqs_would_evict: bool | None = None    # pqs_min <= 0.35 (syarat rotasi)
    pqs_would_exit:  bool | None = None    # pqs_min < 0.1 (syarat PQS exit)
    rotation_reason: str   = ""            # alasan rotasi kalau via rotasi
    rotation_victim_pqs: float | None = None
    rotation_incoming:   float | None = None
    rotation_hold_min:   float | None = None
    rotation_unreal_pct: float | None = None

    # ── PATCH 38: JEJAK EXIT untuk kalibrasi (2026-09-18) ────────────
    # Untuk membuktikan apakah bot
    # memotong posisi di TITIK TERENDAH (bukan karena arah salah), kita
    # perlu tahu: PnL saat MAE tercapai, dan berapa banyak pulih sesudahnya.
    # mae_pct SEBELUMNYA selalu 0 karena tidak ada penulis (bug PATCH 38).
    mae_at_exit:      float | None = None   # MAE terakhir yg tercatat
    pnl_at_mae_pct:   float | None = None   # PnL saat titik terendah
    recovered_pct:    float | None = None   # pulih dari titik terendah
    mae_price:        float | None = None   # harga titik terendah

    # ── PATCH 44: GATE YANG MENGIZINKAN ENTRY ────────────────────────
    # Bot punya 2 gate masuk berbeda (stoch vs oversold_reversal) +
    # pintu breakout. Tanpa label ini, tidak bisa dibandingkan mana
    # yang profit. Nilai: "stoch" | "oversold_reversal" | "both" |
    # "stoch+breakout_bypass" | "".
    entry_gate:       str   = ""

    def __post_init__(self):
        if not self.closed_at_str:
            self.closed_at_str = datetime.datetime.fromtimestamp(
                self.closed_at
            ).strftime("%Y-%m-%d %H:%M:%S")


# Stable CSV column order: all TradeRecord fields + fee estimate (not on dataclass).
_TRADE_CSV_EXTRA_KEYS: tuple[str, ...] = ("fee_entry_quote", "fee_exit_quote", "fee_total_quote")
TRADE_HISTORY_CSV_COLUMNS: tuple[str, ...] = (
    tuple(f.name for f in fields(TradeRecord)) + _TRADE_CSV_EXTRA_KEYS
)


# ══════════════════════════════════════════════
# PERFORMANCE STATS
# ══════════════════════════════════════════════
@dataclass
class StrategyStats:
    name:          str
    total_trades:  int   = 0
    wins:          int   = 0
    total_pnl_pct: float = 0.0
    avg_hold_min:  float = 0.0
    last_n_results: list = field(default_factory=list)

    @property
    def win_rate(self) -> float:
        return self.wins / self.total_trades if self.total_trades > 0 else 0.0

    @property
    def avg_pnl_pct(self) -> float:
        return self.total_pnl_pct / self.total_trades if self.total_trades > 0 else 0.0


@dataclass
class StrategyPerformance:
    strategies: dict = field(default_factory=dict)
    total_trades: int   = 0
    total_wins:   int   = 0
    total_pnl_pct: float = 0.0

    @property
    def overall_win_rate(self) -> float:
        return self.total_wins / self.total_trades if self.total_trades > 0 else 0.0


# ══════════════════════════════════════════════
# IN-MEMORY STATS STORE
# ══════════════════════════════════════════════
_perf = StrategyPerformance()
_perf.strategies = {s: StrategyStats(name=s) for s in valid_strategies}


def _load_history() -> list[dict]:
    _ensure_data_dir()
    records = []
    if not os.path.exists(_TRADES_FILE):
        return records
    with open(_TRADES_FILE) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    records.append(obj)
            except json.JSONDecodeError:
                pass
    return records


def _rebuild_stats() -> None:
    global _perf
    _perf = StrategyPerformance()
    _perf.strategies = {s: StrategyStats(name=s) for s in valid_strategies}
    records = _load_history()
    for r in records[-(_ROLLING_WINDOW * len(valid_strategies)):]:
        strategy = r.get("strategy", "UNKNOWN")
        if strategy not in _perf.strategies:
            _perf.strategies[strategy] = StrategyStats(name=strategy)
        stats = _perf.strategies[strategy]
        stats.total_trades += 1
        _perf.total_trades += 1
        result = r.get("result", "")
        if result == "win":
            stats.wins += 1
            _perf.total_wins += 1
        pnl = r.get("pnl_pct", 0.0)
        stats.total_pnl_pct += pnl
        _perf.total_pnl_pct += pnl
        hold = r.get("hold_minutes", 0.0)
        stats.avg_hold_min = (
            (stats.avg_hold_min * (stats.total_trades - 1) + hold) / stats.total_trades
            if stats.total_trades > 0 else hold
        )
        stats.last_n_results.append(result)
        if len(stats.last_n_results) > _ROLLING_WINDOW:
            stats.last_n_results.pop(0)


_rebuild_stats()


# ══════════════════════════════════════════════
# SETUP CLUSTER ANALYTICS  (NEW)
# ══════════════════════════════════════════════

def _cluster_key(r: dict) -> str:
    """
    Generate a cluster key from trade features.

    Robustness note: this key used to read ``adx_at_entry`` and
    ``continuation_quality`` unconditionally with a 0 default. Those fields
    were never populated on the record (Position did not carry them), so both
    branches always resolved to the low bucket and every trade collapsed into
    a handful of clusters — silently destroying the granularity the setup
    learning was supposed to have.

    The key now derives the bands from whichever source is actually present:
    the persisted fields, or the already-computed ``final_score`` /
    ``vol_ratio`` as a fallback. The bucket count is what matters, so it is
    asserted in tests rather than assumed.
    """

    def _num(*keys: str, default: float = 0.0) -> float:
        for k in keys:
            v = r.get(k)
            if v is None:
                continue
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            if fv != 0.0 or k == keys[-1]:
                return fv
        return default

    regime = r.get("regime", "UNKNOWN") or "UNKNOWN"
    btc_bias = r.get("btc_bias", "neutral") or "neutral"
    strategy = r.get("strategy") or r.get("strategy_name") or "UNKNOWN"

    # Prefer the real ADX; fall back to a score-derived band when ADX is absent
    # so the dimension still carries signal instead of collapsing to a constant.
    adx = _num("adx_at_entry", default=0.0)
    if adx > 0:
        adx_band = "adx_high" if adx >= 25 else "adx_low"
    else:
        score = _num("final_edge_score", "final_score", "signal_score", default=0.0)
        # final_edge_score is 0-1; signal_score is an integer 0-10+.
        norm = score if score <= 1.5 else score / 10.0
        adx_band = "adx_high" if norm >= 0.62 else "adx_low"

    cont = _num("continuation_quality", default=0.0)
    if cont > 0:
        cont_q = "cont_high" if cont >= 0.5 else "cont_low"
    else:
        vol = _num("vol_ratio", default=0.0)
        cont_q = "cont_high" if vol >= 1.3 else "cont_low"

    return f"{strategy}|{regime}|{btc_bias}|{adx_band}|{cont_q}"


def _load_clusters() -> dict:
    try:
        if os.path.exists(_CLUSTER_FILE):
            with open(_CLUSTER_FILE) as f:
                return json.load(f)
    except Exception:
        pass
    return {}


def _save_clusters(clusters: dict) -> None:
    try:
        _ensure_data_dir()
        with open(_CLUSTER_FILE, "w") as f:
            json.dump(clusters, f, indent=2)
    except Exception as e:
        log.debug(f"[CLUSTER] save failed: {e}")


def update_setup_cluster(record: dict) -> None:
    """Update win/loss counters for this setup's cluster."""
    try:
        clusters = _load_clusters()
        key = _cluster_key(record)
        if key not in clusters:
            clusters[key] = {"wins": 0, "losses": 0, "total": 0}
        c = clusters[key]
        c["total"] += 1
        if record.get("result") == "win":
            c["wins"] += 1
        else:
            c["losses"] += 1
        # Keep only last 200 clusters to avoid unbounded growth
        if len(clusters) > 200:
            # Remove oldest (lowest total)
            worst_key = min(clusters, key=lambda k: clusters[k]["total"])
            del clusters[worst_key]
        _save_clusters(clusters)
    except Exception as e:
        log.debug(f"[CLUSTER] update failed: {e}")


def cluster_win_rate(record: dict) -> float:
    """Return historical win rate for this setup cluster (0.5 if unknown)."""
    try:
        clusters = _load_clusters()
        key = _cluster_key(record)
        c = clusters.get(key, {})
        total = c.get("total", 0)
        if total < 3:
            return 0.5   # insufficient data
        return c.get("wins", 0) / total
    except Exception:
        return 0.5


# ══════════════════════════════════════════════
# RECORD TRADE
# ══════════════════════════════════════════════
def _paper_full_cost_pnl(pos, entry: float, q: float, price_pnl_pct: float):
    """PnL BERSIH dari model biaya paper penuh (fee + slippage + spread kedua sisi), selaras dengan dompet paper, Telegram, dan risk.
    Dibaca dari atribut *_net_paper yang disalin execution.py SAAT posisi ditutup — pos.pnl/fee_* bisa ditimpa belakangan oleh
    apply_fees_to_position (hitungan fee-saja), itu sebabnya catatan dashboard sempat lebih besar dari dompet (7 Okt 2026).
    Mengembalikan (pnl, pnl_gross_mid, f_buy, f_sell, f_total, pnl_pct_net, pnl_pct_gross_mid) atau None bila tidak berlaku."""
    try:
        net = getattr(pos, "pnl_net_paper", None)
        if q <= 0 or net is None:
            return None
        pnl = float(net)
        drag = float(getattr(pos, "total_execution_drag_quote", 0) or 0)
        gross_mid = float(getattr(pos, "pnl_gross_mid_net_paper", 0) or 0) or (pnl + drag)
        f_sell = float(getattr(pos, "fee_exit_net_paper", 0) or 0)
        f_total = float(getattr(pos, "fee_paid_net_paper", 0) or 0)
        f_buy = max(0.0, f_total - f_sell)
        notional = entry * q
        pct_net = (pnl / notional * 100.0) if notional > 0 else price_pnl_pct
        pct_gross = float(getattr(pos, "pnl_pct_mid_net_paper", 0) or 0) or price_pnl_pct
        return pnl, gross_mid, f_buy, f_sell, f_total, pct_net, pct_gross
    except Exception:
        return None


def record_trade(
    pos,
    strategy_name: str = "",
    signal_score:  int = 0,
    regime:        str = "",
) -> None:
    """
    Record a closed trade to history and update in-memory stats.
    Enhanced with feature context and cluster analytics.
    """
    _ensure_data_dir()
    now = time.time()

    entry  = getattr(pos, "entry_price", 0.0)
    exit_p = getattr(pos, "exit_price",  0.0)
    opened = getattr(pos, "opened_at",   now)
    q = float(getattr(pos, "qty", 0) or getattr(pos, "real_qty", 0) or 0)

    from core.exchange.bybit_fee import apply_fees_to_position

    _short = str(getattr(pos, "direction", "long") or "long").strip().lower() == "short"
    price_pnl_pct = ((exit_p / entry) - 1) * 100 if entry > 0 else 0.0
    if _short and entry > 0:                                        # 20 Okt 2026: short untung bila harga TURUN
        price_pnl_pct = -price_pnl_pct

    # FIX: kalau qty=0 (posisi sudah di-close, qty di-nol-kan),
    # pakai pos.pnl yang sudah dihitung benar oleh paper_close_economics
    # atau _signed_profit_pct, JANGAN hitung ulang dari qty=0
    # (qty=0 -> cost=max(1e-9,0)=1e-9 -> net_pct=net/1e-9*100 = 75.000.000%)
    _pf = None
    _bursa = getattr(pos, "pnl_bursa", None)
    if _bursa is not None and q > 0:
        # 20 Okt 2026: posisi LIVE — angka RESMI Bybit (closed-pnl/eksekusi + fee + funding) dipasang mesin live sebelum record_trade.
        pnl = float(_bursa)
        f_total = float(getattr(pos, "fee_bursa", 0) or 0)
        f_buy = f_sell = f_total / 2.0
        pnl_gross = pnl + f_total - float(getattr(pos, "funding_bursa", 0) or 0)
        pnl_pct = pnl / (float(entry) * q) * 100.0 if entry else price_pnl_pct
        if entry:
            price_pnl_pct = ((float(entry) - float(exit_p)) if _short else (float(exit_p) - float(entry))) / float(entry) * 100.0
    elif q <= 0:
        pnl = float(getattr(pos, "pnl", 0) or 0)
        pnl_pct = float(getattr(pos, "pnl_pct", 0) or 0) or price_pnl_pct
        pnl_gross = pnl
        f_buy = float(getattr(pos, "fee_entry_quote", 0) or 0)
        f_sell = float(getattr(pos, "fee_exit_quote", 0) or 0)
        f_total = f_buy + f_sell
    elif (_pf := _paper_full_cost_pnl(pos, entry, q, price_pnl_pct)) is not None:
        pnl, pnl_gross, f_buy, f_sell, f_total, pnl_pct, price_pnl_pct = _pf
    elif _short and str(getattr(pos, "position_type", "")) == "live" and getattr(pos, "pnl", None) is not None:
        # 20 Okt 2026: short LIVE (perpetual) — PnL bersih sudah dihitung mesin live dari closed-pnl Bybit. apply_fees_to_position memakai
        # rumus LONG -> AAVE short untung +84 tercatat rugi -94 ("loss") di ledger/risk sampai penyelaras Bybit mengoreksinya.
        pnl = float(pos.pnl)
        pnl_gross = (float(entry) - float(exit_p)) * q
        f_total = max(0.0, pnl_gross - pnl)
        f_buy = f_sell = f_total / 2.0
        pnl_pct = pnl / (float(entry) * q) * 100.0 if entry and q else price_pnl_pct
    else:
        fee_breakdown = apply_fees_to_position(pos)
        pnl = float(fee_breakdown["pnl_quote"])
        pnl_gross = float(fee_breakdown["pnl_gross_quote"])
        f_buy = float(fee_breakdown["fee_entry_quote"])
        f_sell = float(fee_breakdown["fee_exit_quote"])
        f_total = float(fee_breakdown["fee_total_quote"])
        pnl_pct = float(fee_breakdown.get("pnl_pct_net") or price_pnl_pct)
    hold_min    = (now - opened) / 60.0
    from core.exchange.trade_result_accounting import classify_trade_result

    notional = entry * q if entry > 0 and q > 0 else 0.0
    result = classify_trade_result(pnl, notional_quote=notional)

    atr_pct  = getattr(pos, "atr",        0.0)
    if entry > 0 and atr_pct > 0:
        atr_pct = atr_pct / entry

    sl_pct   = ((entry - getattr(pos, "stop_loss",   entry)) / entry) if entry > 0 else 0
    tp_pct   = ((getattr(pos, "take_profit", entry) - entry) / entry) if entry > 0 else 0
    rr       = tp_pct / max(sl_pct, 0.001) if sl_pct > 0 else 0.0

    # Hold quality classification
    hold_quality = ""
    if result == "loss" and hold_min < 30:
        hold_quality = "premature_stop"
    elif result == "win" and hold_min > getattr(pos, "expected_hold_min", 120) * 1.5:
        hold_quality = "late_exit"
    elif result == "win":
        hold_quality = "well_timed"
    elif result == "breakeven":
        hold_quality = "fee_churn"

    rec = TradeRecord(
        trade_id    = getattr(pos, "id", ""),
        pair        = getattr(pos, "pair", ""),
        direction   = getattr(pos, "direction", "long"),
        strategy    = strategy_name or getattr(pos, "strategy_name", "UNKNOWN"),
        entry_tf    = str(getattr(pos, "entry_tf", "") or ""),
        regime      = regime or getattr(pos, "regime", "UNKNOWN"),
        signal_score = signal_score or getattr(pos, "signal_score", 0),
        entry_price = entry,
        atr_pct     = round(atr_pct, 6),
        sl_pct      = round(sl_pct, 4),
        tp_pct      = round(tp_pct, 4),
        rr_planned  = round(rr, 3),
        exit_price  = exit_p,
        pnl_quote     = round(pnl, 2),
        pnl_pct     = round(pnl_pct, 4),
        result      = result,
        exit_reason = getattr(pos, "exit_reason", ""),
        hold_minutes = round(hold_min, 1),
        rsi_at_entry = round(float(getattr(pos, "rsi_at_entry", 0) or 0), 2),
        adx_at_entry = round(float(getattr(pos, "adx_at_entry", 0) or 0), 2),
        max_profit_pct = round(
            float(getattr(pos, "peak_profit_pct", 0) or getattr(pos, "max_profit_pct", 0) or 0)
            * 100.0,
            4,
        ),
        btc_bias    = getattr(pos, "btc_bias", ""),
        rebound_score = getattr(pos, "rebound_score", 0),
        ml_confidence = getattr(pos, "ml_confidence", 0.0),
        entry_reason = str(getattr(pos, "entry_reason", "") or ""),
        confidence_at_entry = float(getattr(pos, "confidence", 0.0) or 0.0),
        final_score = getattr(pos, "final_score", 0.0),
        continuation_quality = getattr(pos, "continuation_quality", 0.0),
        regime_strength = getattr(pos, "regime_strength", 0),
        vol_ratio   = getattr(pos, "vol_ratio", 1.0),
        final_edge_score = round(float(getattr(pos, "final_edge_score", 0.0) or 0.0), 4),
        # PATCH-4: konteks berita/flow/rotasi saat entry (None = tidak tersedia)
        news_macro_level = str(getattr(pos, "news_macro_level", "") or ""),
        news_macro_score = (lambda _v: (round(float(_v), 2) if _v is not None else None))(
            getattr(pos, "news_macro_score", None)
        ),
        news_adjustment_pct = (lambda _v: (round(float(_v), 4) if _v is not None else None))(
            getattr(pos, "news_adjustment_pct", None)
        ),
        news_sector_score = (lambda _v: (round(float(_v), 3) if _v is not None else None))(
            getattr(pos, "news_sector_score", None)
        ),
        news_institutional = (lambda _v: (round(float(_v), 2) if _v is not None else None))(
            getattr(pos, "news_institutional", None)
        ),
        news_narrative = str(getattr(pos, "news_narrative", "") or ""),
        flow_bias_at_entry = str(getattr(pos, "flow_bias_at_entry", "") or ""),
        rotation_strength = (lambda _v: (round(float(_v), 2) if _v is not None else None))(
            getattr(pos, "rotation_strength", None)
        ),
        news_source_ok = bool(getattr(pos, "news_source_ok", False)),
        funding_at_entry = (lambda _v: (round(float(_v), 6) if _v is not None else None))(
            getattr(pos, "funding_at_entry", None)
        ),
        crowding_label = str(getattr(pos, "crowding_label", "") or ""),
        # ── PATCH 38C: TradeRecord.mae_pct SEBELUMNYA TIDAK PERNAH DIISI.
        # mae_at_exit (PATCH 38) sudah ada, tapi field lama `mae_pct`
        # dibaca oleh trade_quality_memory.py dan
        # historical_memory_sanitizer.py -> keduanya buta tanpa ini.
        # Disimpan NEGATIF (mis. -0.03). 0.0 hanya kalau posisi tidak
        # pernah minus; None dari Position -> 0.0 (posisi tanpa minus).
        mae_pct = (lambda _v: (round(float(_v), 6) if _v is not None
                               else 0.0))(
            getattr(pos, "mae_pct", None)
        ),
        # ── PATCH 36: jejak PQS + rotasi ──────────────────────────────
        pqs_at_exit = (lambda _v: (round(float(_v), 4) if _v is not None
                                   and float(_v) >= 0 else None))(
            getattr(pos, "last_pqs_score", None)
        ),
        pqs_min_seen = (lambda _v: (round(float(_v), 4) if _v is not None
                                    and float(_v) >= 0 else None))(
            getattr(pos, "pqs_min_seen", None)
        ),
        pqs_min_state = str(getattr(pos, "pqs_min_state", "") or ""),
        # PATCH 44: gate yang mengizinkan entry (dari Signal -> Position)
        entry_gate = str(getattr(pos, "entry_gate", "") or ""),
        pqs_n_samples = int(getattr(pos, "pqs_n_samples", 0) or 0),
        pqs_would_evict = (lambda _v: (None if _v is None
                                       else bool(float(_v) <= 0.35)))(
            (getattr(pos, "pqs_min_seen", -1.0)
             if float(getattr(pos, "pqs_min_seen", -1.0) or -1.0) >= 0 else None)
        ),
        pqs_would_exit = (lambda _v: (None if _v is None
                                      else bool(float(_v) < 0.10)))(
            (getattr(pos, "pqs_min_seen", -1.0)
             if float(getattr(pos, "pqs_min_seen", -1.0) or -1.0) >= 0 else None)
        ),
        rotation_reason = str(getattr(pos, "rotation_reason", "") or ""),
        rotation_victim_pqs = (lambda _v: (round(float(_v), 4)
                                           if _v is not None and float(_v) >= 0
                                           else None))(
            getattr(pos, "rotation_victim_pqs", None)
        ),
        rotation_incoming = (lambda _v: (round(float(_v), 2)
                                         if _v is not None and float(_v) >= 0
                                         else None))(
            getattr(pos, "rotation_incoming", None)
        ),
        rotation_hold_min = (lambda _v: (round(float(_v), 1)
                                         if _v is not None and float(_v) >= 0
                                         else None))(
            getattr(pos, "rotation_hold_min", None)
        ),
        rotation_unreal_pct = (lambda _v: (round(float(_v), 3)
                                           if _v is not None and float(_v) > -90
                                           else None))(
            getattr(pos, "rotation_unreal_pct", None)
        ),
        # ── PATCH 38: MAE + jejak kalibrasi exit ────────────────────
        mae_at_exit = (lambda _v: (round(float(_v), 6)
                                   if _v is not None else None))(
            getattr(pos, "mae_pct", None)
        ),
        pnl_at_mae_pct = (lambda _v: (round(float(_v) * 100.0, 4)
                                      if _v is not None else None))(
            getattr(pos, "mae_pct", None)
        ),
        recovered_pct = (lambda _m, _e: (
            None if _m is None or not _e else
            round((float(_e) - float(_m)) / float(_m) * 100.0, 4)
            if float(_m) > 0 else None))(
            getattr(pos, "mae_price", None),
            exit_p,
        ),
        mae_price = (lambda _v: (round(float(_v), 8)
                                 if _v else None))(
            getattr(pos, "mae_price", 0.0)
        ),
        calibrated_confidence = round(
            float(getattr(pos, "calibrated_confidence", 0.0) or 0.0), 4
        ),
        trap_probability = round(float(getattr(pos, "trap_probability", 0.0) or 0.0), 4),
        structure_score = round(float(getattr(pos, "structure_score", 0.0) or 0.0), 4),
        memory_adjustment = round(float(getattr(pos, "memory_adjustment", 0.0) or 0.0), 4),
        hold_quality = hold_quality,
        opened_at   = opened,
    )

    rec_dict = asdict(rec)
    rec_dict["pnl_quote"] = round(pnl, 2)
    rec_dict["pnl_pct"] = round(pnl_pct, 4)
    rec_dict["pnl_pct_gross"] = round(price_pnl_pct, 4)
    rec_dict["realized_pnl_quote"] = round(pnl, 2)
    rec_dict["realized_pnl_pct"] = round(pnl_pct, 4)
    rec_dict["pnl_gross_quote"] = round(pnl_gross, 4)
    rec_dict["fee_entry_quote"] = round(f_buy, 4)
    rec_dict["fee_exit_quote"] = round(f_sell, 4)
    rec_dict["fee_total_quote"] = round(f_total, 4)
    rec_dict["fee_included"] = True
    rec_dict["pnl_basis"] = ("bybit" if _bursa is not None and q > 0 else
                             "paper_cost_full" if _pf is not None else "fee_only")      # dasar hitung PnL (bybit = angka resmi bursa)
    if _bursa is not None and q > 0:
        rec_dict["funding_quote"] = round(float(getattr(pos, "funding_bursa", 0) or 0), 4)
    rec_dict["trading_mode"] = str(getattr(config, "TRADING_MODE", "paper") or "paper").lower()   # 19 Okt 2026: pisahkan paper vs live di riwayat
    rec_dict["akun_demo"] = bool(getattr(config, "BYBIT_DEMO", False))
    rec_dict["fee_paid_quote"] = round(f_total, 4)
    rec_dict["slippage_cost_quote"] = round(float(getattr(pos, "slippage_cost_quote", 0) or 0), 4)
    # v3.1-cost-aware: rincian biaya (hanya posisi bertanda memuat pajak)
    rec_dict["tax_paid_quote"] = round(float(getattr(pos, "tax_paid_quote", 0) or 0), 4)
    rec_dict["cost_profile"] = str(getattr(pos, "cost_profile", "") or "")
    rec_dict["spread_cost_quote"] = round(float(getattr(pos, "spread_cost_quote", 0) or 0), 4)
    drag = float(getattr(pos, "total_execution_drag_quote", 0) or 0)
    if drag <= 0 and rec_dict["slippage_cost_quote"] + rec_dict["spread_cost_quote"] + f_total > 0:
        drag = rec_dict["slippage_cost_quote"] + rec_dict["spread_cost_quote"] + f_total
    rec_dict["total_execution_drag_quote"] = round(drag, 4)
    rec_dict["result"] = result
    rec_dict["mfe_pct"] = rec_dict.get("max_profit_pct", 0.0)
    rec_dict["order_id"] = str(getattr(pos, "order_id", "") or rec_dict.get("order_id") or "")
    rec_dict["fill_count"] = int(getattr(pos, "fill_count", 0) or rec_dict.get("fill_count") or 0)
    _exp_arm = str(getattr(pos, "experiment_arm", "") or "")
    if _exp_arm:
        rec_dict["experiment_arm"] = _exp_arm

    try:
        from core.strategy.asym_guard import enrich_trade_record

        rec_dict = enrich_trade_record(rec_dict, pos)
    except Exception:
        log.debug("[ASYM_GUARD] trade enrich skipped", exc_info=True)

    # PATCH-NOTIONAL (22 Sep 2026): notional & hold_seconds tidak pernah
    # masuk ke trades.jsonl walau ADA di objek pos (dan di ledger). Akibatnya
    # pnl_quote di trades.jsonl dihitung dari basis nol. Diisi di sini.
    _pn_entry = float(rec_dict.get("entry_price") or 0.0)
    _pn_qty = float(getattr(pos, "qty", 0) or 0.0)
    rec_dict["notional"] = round(_pn_entry * _pn_qty, 6)
    rec_dict["config_version"] = __import__("os").environ.get("CONFIG_VERSION", "unknown")
    _pn_hold_min = float(rec_dict.get("hold_minutes") or 0.0)
    rec_dict["hold_seconds"] = round(_pn_hold_min * 60.0, 2)
    # JANGAN menulis pnl_quote di sini: baris ~821 sudah menulis nilai NET
    # (dari fee_breakdown). Menimpanya dgn pos.pnl = GROSS = profit ilusi.

    # H4 (21 Sep 2026): 9 field audit tidak ada di TradeRecord/enrich.
    # enrich_trade_record menambah signal_source, legacy_pre_asym,
    # regime_at_entry, planned_rr, asym_source_strategy, asym_guard_phase,
    # realized_rr, capture_ratio, hold_candles — tapi BUKAN field ini.
    # H12 (22 Sep 2026): `asym_initial_sl` ikut direkam. Tanpa stop AWAL,
    # R dari sebuah trade tidak bisa dihitung ulang saat audit — stop yang
    # tersimpan (`hard_stop_loss`) sudah berubah oleh ratchet/BE, jadi
    # "rugi berapa R" mustahil diverifikasi setelah posisi ditutup.
    for _h4_f in ("asym_be_armed", "asym_trail_armed", "trailing_stop",
                   "hard_stop_loss", "stop_loss", "funding_at_entry",
                   "crowding_label", "vol_ratio_at_entry", "strategy_name",
                   "asym_initial_sl"):
        _h4_v = getattr(pos, _h4_f, None)
        if _h4_v is not None:
            rec_dict[_h4_f] = _h4_v

    try:
        from core.strategy.asym_guard import register_catastrophe_attention_from_close

        register_catastrophe_attention_from_close(pos, float(pnl or 0), caller="record_trade")
    except Exception:
        log.debug("[ASYM_GUARD] catastrophe registry backup skipped", exc_info=True)

    try:
        from core.execution.exit_failure_classifier import apply_outcome_tags

        rec_dict = apply_outcome_tags(rec_dict)
    except Exception:
        log.debug("[TRADE_OUTCOME] classify skipped", exc_info=True)
        rec_dict.setdefault("trade_outcome_class", "clean")
        rec_dict.setdefault("system_failure_reason", "")
        rec_dict.setdefault("counts_toward_strategy_learning", True)

    try:
        from core.ops.forensic_experiment import record_experiment_close

        record_experiment_close(rec_dict)
    except Exception:
        log.debug("[FORENSIC_EXPERIMENT] close record skipped", exc_info=True)

    try:
        from core.forensics.hard_stop_forensic_engine import record_hard_stop_forensic

        record_hard_stop_forensic(pos, rec_dict)
    except Exception:
        log.debug("[HS_FORENSIC] record skipped", exc_info=True)

    try:
        from core.intelligence.sector_commander import record_sector_close_forensics

        record_sector_close_forensics(rec_dict)
    except Exception:
        log.debug("[SECTOR_COMMANDER] close forensics skipped", exc_info=True)

    try:
        from core.ops.post_patch_validation import record_validation_close

        record_validation_close(
            pair=str(rec_dict.get("pair") or ""),
            strategy=str(rec_dict.get("strategy") or rec_dict.get("strategy_name") or ""),
            pnl_quote=float(pnl or 0),
            won=result == "win",
            exit_reason=str(rec_dict.get("exit_reason") or ""),
        )
    except Exception:
        log.debug("[POST_PATCH_VALIDATION] close record skipped", exc_info=True)

    try:
        from core.ops.entry_gate_calibration import record_calibration_close

        record_calibration_close(
            pair=str(rec_dict.get("pair") or ""),
            pnl_quote=float(pnl or 0),
            won=result == "win",
            exit_reason=str(rec_dict.get("exit_reason") or ""),
        )
    except Exception:
        log.debug("[ENTRY_GATE_CALIB] close record skipped", exc_info=True)

    try:
        from core.ops.exit_tuning_experiment import record_experiment_close as record_exit_tuning_close

        record_exit_tuning_close(
            pair=str(rec_dict.get("pair") or ""),
            pnl_quote=float(pnl or 0),
            won=result == "win",
            exit_reason=str(rec_dict.get("exit_reason") or ""),
        )
    except Exception:
        log.debug("[EXIT_TUNING] close record skipped", exc_info=True)

    try:
        from core.analytics.post_exit_runner import register_post_exit_runner

        register_post_exit_runner(rec_dict, pos)
    except Exception:
        log.debug("[POST_EXIT_RUNNER] register skipped", exc_info=True)

    counts_learning = bool(rec_dict.get("counts_toward_strategy_learning", True))
    if rec_dict.get("trade_outcome_class") == "system_failure":
        log.warning(
            "[TRADE_OUTCOME] system_failure — excluded from strategy learning | "
            "trade_id=%s pair=%s reason=%s exit=%s pnl_pct=%s",
            rec_dict.get("trade_id"),
            rec_dict.get("pair"),
            rec_dict.get("system_failure_reason"),
            rec_dict.get("exit_reason"),
            rec_dict.get("pnl_pct"),
        )

    try:
        mce_state = str(getattr(pos, "momentum_state", "") or "")
        cont_sc = float(
            getattr(pos, "mce_continuation_score", 0)
            or getattr(pos, "continuation_score", 0)
            or 0
        )
        if counts_learning and (mce_state or cont_sc > 0):
            from core.ml.continuation_outcomes import record_continuation_trade_outcome

            record_continuation_trade_outcome(
                pair=str(getattr(pos, "pair", "") or ""),
                result=result,
                exit_reason=str(getattr(pos, "exit_reason", "") or ""),
                pnl_quote=float(pnl or 0),
                momentum_state=mce_state,
                continuation_score=cont_sc,
                rv_score=float(getattr(pos, "mce_rv_score", 0) or 0),
            )
    except Exception:
        pass

    log.info(
        "[TRADE_HISTORY] persist start trade_id=%s pair=%s result=%s exit=%s | "
        "csv=%s jsonl=%s",
        rec_dict.get("trade_id"),
        rec_dict.get("pair"),
        result,
        rec_dict.get("exit_reason"),
        _CSV_FILE,
        _TRADES_FILE,
    )

    try:
        _append_jsonl(rec_dict)
        _append_csv_row(rec_dict)
    except TradePersistenceError:
        raise
    except Exception as e:
        log.exception("[TRADE_PERSISTED] disk write failed")
        raise TradePersistenceError(f"trade persistence failed: {e}") from e

    try:
        from core.persistence.trade_history_json import append_closed_trade_dashboard_row

        append_closed_trade_dashboard_row(rec_dict, pos)
    except Exception:
        log.warning(
            "[TRADE_HISTORY_JSON] dashboard trade log append failed (non-fatal)",
            exc_info=True,
        )

    try:
        from core.persistence.live_trade_ledger import (
            append_live_history_event,
            classify_status_from_exit_reason,
            is_phantom_close_row,
        )

        ledger_row = {
            "exit_reason": str(rec_dict.get("exit_reason") or ""),
            "status": classify_status_from_exit_reason(str(rec_dict.get("exit_reason") or "")),
            "trade_id": str(rec_dict.get("trade_id") or ""),
            "trade_uuid": str(rec_dict.get("trade_id") or getattr(pos, "id", "") or ""),
        }
        skip_ledger = is_phantom_close_row(ledger_row) or (
            str(rec_dict.get("trade_outcome_class") or "") == "system_failure"
            and str(rec_dict.get("system_failure_reason") or "") == "manual_override"
        )
        if not skip_ledger:
            _alpha_ctx = getattr(pos, "alpha_context", None) or {}
            try:
                from core.ops.trading_mode import paper_trade_history_labels

                _ledger_los, _ = paper_trade_history_labels()
                if str(getattr(pos, "position_type", "live")) == "live":
                    _ledger_los = "live"
                elif _ledger_los != "live":
                    _ledger_los = "shadow"
            except Exception:
                _ledger_los = (
                    "live"
                    if str(getattr(pos, "position_type", "live")) == "live"
                    else "shadow"
                )
            append_live_history_event(
                timestamp=float(rec_dict.get("closed_at") or time.time()),
                cycle=int(getattr(pos, "closed_cycle", 0) or 0),
                trade_uuid=str(rec_dict.get("trade_id") or getattr(pos, "id", "") or ""),
                position_uuid=str(getattr(pos, "id", "") or rec_dict.get("trade_id") or ""),
                pair=str(rec_dict.get("pair") or ""),
                side="LONG" if str(rec_dict.get("direction", "long")).lower() != "short" else "SHORT",
                strategy=str(rec_dict.get("strategy") or ""),
                policy=str(getattr(pos, "policy_id", "") or rec_dict.get("strategy") or ""),
                entry_price=float(rec_dict.get("entry_price") or 0.0),
                exit_price=float(rec_dict.get("exit_price") or 0.0),
                size=float(getattr(pos, "qty", 0) or 0.0),
                notional=float((rec_dict.get("entry_price") or 0.0) * (getattr(pos, "qty", 0) or 0.0)),
                pnl=float(rec_dict.get("pnl_quote") or 0.0),
                pnl_pct=float(rec_dict.get("pnl_pct") or 0.0),
                hold_seconds=float(rec_dict.get("hold_minutes") or 0.0) * 60.0,
                exit_reason=str(rec_dict.get("exit_reason") or ""),
                market_regime=str(rec_dict.get("regime") or ""),
                expectancy=float(getattr(pos, "continuation_quality", 0) or 0.0),
                confidence=float(getattr(pos, "ml_confidence", 0) or 0.0),
                live_or_shadow=_ledger_los,
                status=classify_status_from_exit_reason(str(rec_dict.get("exit_reason") or "")),
                order_id=str(rec_dict.get("order_id") or ""),
                fill_count=int(rec_dict.get("fill_count") or 0),
                # A4-3 (21 Sep 2026): field audit yang selama ini KOSONG
                # (0/2459 terisi) sehingga label exit tak bisa diverifikasi.
                stop_loss=float(getattr(pos, "stop_loss", 0) or 0),
                hard_stop_loss=float(getattr(pos, "hard_stop_loss", 0) or 0),
                asym_be_armed=bool(getattr(pos, "asym_be_armed", False)),
                asym_trail_armed=bool(getattr(pos, "asym_trail_armed", False)),
                peak_profit_pct=float(getattr(pos, "peak_profit_pct", 0) or 0),
                trailing_stop=float(getattr(pos, "trailing_stop", 0) or 0),
                # G3d (21 Sep 2026): 8 field audit sisanya — semuanya ADA di
                # objek pos (dibuktikan execution.py:2565/2584 & :3629/3648),
                # hanya tidak pernah diteruskan ke ledger. Tanpa ini analisa
                # per-gate/per-TF/per-regime mustahil.
                entry_gate=str(getattr(pos, "entry_gate", "") or ""),
                entry_tf=str(getattr(pos, "entry_tf", "") or ""),
                rsi_at_entry=float(getattr(pos, "rsi_at_entry", 0) or 0),
                adx_at_entry=float(getattr(pos, "adx_at_entry", 0) or 0),
                # PATCH FR (23 Sep 2026): Position menyimpan "vol_ratio", BUKAN
                # "vol_ratio_at_entry". getattr lama selalu gagal -> `or 0`
                # -> field terisi 0.0 (BUKAN None) sehingga
                # tidak bisa dibedakan dari "tidak diukur". Fallback berurutan.
                vol_ratio_at_entry=float(getattr(pos, "vol_ratio_at_entry", None)
                                        or getattr(pos, "vol_ratio", None)
                                        or 0.0),
                vol_ratio_recorded=getattr(pos, "vol_ratio", None) is not None,
                funding_at_entry=getattr(pos, "funding_at_entry", None),
                crowding_label=str(getattr(pos, "crowding_label", "") or ""),
                strategy_name=str(getattr(pos, "strategy_name", "") or ""),
                fee_paid_quote=float(rec_dict.get("fee_total_quote") or getattr(pos, "fee_paid_quote", 0) or 0),
                fee_entry_quote=float(rec_dict.get("fee_entry_quote") or getattr(pos, "fee_entry_quote", 0) or 0),
                fee_exit_quote=float(rec_dict.get("fee_exit_quote") or getattr(pos, "fee_exit_quote", 0) or 0),
                slippage_cost_quote=float(
                    getattr(pos, "slippage_cost_quote", 0) or rec_dict.get("slippage_cost_quote") or 0
                ),
                spread_cost_quote=float(
                    getattr(pos, "spread_cost_quote", 0) or rec_dict.get("spread_cost_quote") or 0
                ),
                total_execution_drag_quote=float(
                    getattr(pos, "total_execution_drag_quote", 0)
                    or rec_dict.get("total_execution_drag_quote")
                    or 0
                ),
                pnl_gross_quote=float(rec_dict.get("pnl_gross_quote") or 0.0),
                sector=getattr(pos, "sector", None) or _alpha_ctx.get("sector"),
                relative_strength_rank=getattr(pos, "relative_strength_rank", None)
                or _alpha_ctx.get("relative_strength_rank"),
                relative_strength_percentile=getattr(pos, "relative_strength_percentile", None)
                or _alpha_ctx.get("relative_strength_percentile"),
                sector_breadth=getattr(pos, "sector_breadth", None) or _alpha_ctx.get("sector_breadth"),
                sector_state=getattr(pos, "sector_state", None) or _alpha_ctx.get("sector_state"),
                sector_leader=getattr(pos, "sector_leader", None) or _alpha_ctx.get("sector_leader"),
                leader_distance=getattr(pos, "leader_distance", None) or _alpha_ctx.get("leader_distance"),
                leader_follower_bonus=getattr(pos, "leader_follower_bonus", None)
                or _alpha_ctx.get("leader_follower_bonus"),
                alpha_score=getattr(pos, "alpha_score", None) or _alpha_ctx.get("alpha_score"),
                alpha_class=getattr(pos, "alpha_class", None) or _alpha_ctx.get("alpha_class"),
                mfe=float(getattr(pos, "mfe_pct", 0) or rec_dict.get("mfe_pct") or 0),
                mae=float(getattr(pos, "mae_pct", 0) or rec_dict.get("mae_pct") or 0),
            )
            try:
                from core.intelligence.cross_sectional_alpha_forensics import record_alpha_close

                record_alpha_close(
                    pair=str(rec_dict.get("pair") or ""),
                    strategy=str(rec_dict.get("strategy") or ""),
                    regime=str(rec_dict.get("regime") or ""),
                    trade_uuid=str(rec_dict.get("trade_id") or getattr(pos, "id", "") or ""),
                    pnl=float(rec_dict.get("pnl_quote") or 0.0),
                    pnl_pct=float(rec_dict.get("pnl_pct") or 0.0),
                    mfe=float(getattr(pos, "mfe_pct", 0) or 0),
                    mae=float(getattr(pos, "mae_pct", 0) or 0),
                    exit_reason=str(rec_dict.get("exit_reason") or ""),
                    ctx=_alpha_ctx if isinstance(_alpha_ctx, dict) else {},
                )
            except Exception:
                log.debug("[ALPHA_FORENSICS] close record skipped", exc_info=True)
    except Exception:
        log.warning("[LIVE_HISTORY_APPEND] exit append failed (non-fatal)", exc_info=True)

    log.info(
        "[TRADE_PERSISTED] trade_id=%s pair=%s pnl_quote=%s",
        rec_dict.get("trade_id"),
        rec_dict.get("pair"),
        rec_dict.get("pnl_quote"),
    )
    _append_trade_audit(rec_dict)

    fp = getattr(pos, "feature_payload", None)
    fp_dict = fp if isinstance(fp, dict) else None

    try:
        from core.behavior.trade_quality_memory import ingest_closed_trade

        ingest_closed_trade(rec_dict)
    except Exception:
        log.debug("[TRADE_QUALITY_MEMORY] ingest skipped", exc_info=True)

    sf_reason = str(rec_dict.get("system_failure_reason") or "")
    if sf_reason in ("peak_giveback", "peak_giveback_unrecorded"):
        try:
            from core.ml.lose_lesson_engine import ingest_exit_giveback_lesson

            ingest_exit_giveback_lesson(rec_dict, feature_payload=fp_dict)
        except Exception:
            log.debug("[EXIT_GIVEBACK_LESSON] ingest skipped", exc_info=True)

    if not counts_learning:
        log.info(
            "[TRADE_OUTCOME] strategy learning skipped | trade_id=%s class=%s",
            rec_dict.get("trade_id"),
            rec_dict.get("trade_outcome_class"),
        )
        return

    # Update setup cluster analytics
    update_setup_cluster(rec_dict)

    # Update ML engine market memory
    try:
        from ml.ml_engine import update_market_memory, adapt_weights_from_outcome
        update_market_memory(
            regime       = rec.regime,
            outcome      = result,
            btc_bias     = rec.btc_bias,
            continuation_quality = rec.continuation_quality,
            hold_minutes = hold_min,
        )
        adapt_weights_from_outcome(
            outcome      = result,
            regime       = rec.regime,
            adx          = rec.adx_at_entry,
            btc_bias     = rec.btc_bias,
            vol_ratio    = rec.vol_ratio,
            continuation_score = rec.continuation_quality,
        )
    except Exception as e:
        log.debug(f"[MEMORY] ML update failed: {e}")

    # Update in-memory stats
    strategy = rec.strategy
    if strategy not in _perf.strategies:
        _perf.strategies[strategy] = StrategyStats(name=strategy)
    stats = _perf.strategies[strategy]
    stats.total_trades += 1
    _perf.total_trades += 1
    if result == "win":
        stats.wins += 1
        _perf.total_wins += 1
    stats.total_pnl_pct += pnl_pct
    _perf.total_pnl_pct += pnl_pct
    stats.avg_hold_min = (
        (stats.avg_hold_min * (stats.total_trades - 1) + hold_min) / stats.total_trades
    )
    stats.last_n_results.append(result)
    if len(stats.last_n_results) > _ROLLING_WINDOW:
        stats.last_n_results.pop(0)

    if result == "win":
        try:
            from core.ml.win_lesson_engine import ingest_win_lesson

            ingest_win_lesson(rec_dict, source="live", feature_payload=fp_dict)
        except Exception:
            log.debug("[WIN_LESSON] live ingest skipped", exc_info=True)
    elif result == "loss":
        try:
            from core.ml.lose_lesson_engine import ingest_lose_lesson

            ingest_lose_lesson(rec_dict, source="live", feature_payload=fp_dict)
        except Exception:
            log.debug("[LOSE_LESSON] live ingest skipped", exc_info=True)

    try:
        from core.ml.adaptive_feedback_engine import record_trade_feedback

        setup = "continuation"
        if "BREAK" in str(rec.strategy or "").upper():
            setup = "breakout"
        elif "MEAN" in str(rec.strategy or "").upper():
            setup = "mean_reversion"
        record_trade_feedback(
            pair=str(rec.pair),
            regime=str(rec.regime or ""),
            setup_type=setup,
            features={
                "ml_confidence": float(rec.ml_confidence or 0),
                "continuation_quality": float(rec.continuation_quality or 0),
                "final_score": float(rec.final_score or 0),
            },
            outcome_win=(result == "win"),
            pnl_pct=float(pnl_pct or 0),
        )
    except Exception:
        log.debug("[ADAPTIVE_FEEDBACK] record skipped", exc_info=True)

    log.info(
        f"[MEMORY] Recorded {result.upper()} | {rec.pair} [{rec.strategy}] "
        f"pnl={pnl:+,.0f} IDR ({pnl_pct:+.2f}%) "
        f"hold={hold_min:.0f}min | hold_quality={hold_quality or 'n/a'}"
    )

    # Log BTC-neutral effectiveness
    if rec.btc_bias == "neutral" and result in ("win", "loss"):
        log.info(f"[MEMORY] BTC-neutral trade result: {result} | pair={rec.pair}")

    try:
        from core.ml.shadow_live_proven_gate import invalidate_live_proven_cache

        invalidate_live_proven_cache()
    except Exception:
        pass


def _csv_header_differs_from_expected(csv_path: str, expected: tuple[str, ...]) -> bool:
    """True if an existing non-empty CSV header does not match the canonical column set."""
    if not os.path.isfile(csv_path) or os.path.getsize(csv_path) == 0:
        return False
    with open(csv_path, "r", newline="") as f:
        first = f.readline().rstrip("\r\n")
    if not first:
        return False
    row = next(csv.reader([first]), None)
    if row is None:
        return True
    if row and str(row[0]).startswith("\ufeff"):
        row[0] = str(row[0]).lstrip("\ufeff")
    return tuple(row) != expected


def _append_jsonl(rec: dict) -> None:
    _ensure_data_dir()
    try:
        line = json.dumps(rec, default=str) + "\n"
        with open(_TRADES_FILE, "a") as f:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
    except Exception as e:
        log.exception("[TRADE_PERSISTED] JSONL append failed path=%s", _TRADES_FILE)
        raise TradePersistenceError(f"trades.jsonl append failed: {_TRADES_FILE}: {e}") from e


def _append_csv_row(rec: dict) -> None:
    """Append one row to trade_history.csv using a fixed column order; flush + fsync."""
    _ensure_data_dir()
    expected_cols = TRADE_HISTORY_CSV_COLUMNS
    row = {k: rec.get(k, "") for k in expected_cols}

    try:
        if _csv_header_differs_from_expected(_CSV_FILE, expected_cols):
            if os.path.isfile(_CSV_FILE) and os.path.getsize(_CSV_FILE) > 0:
                bak = f"{_CSV_FILE}.bak.{int(time.time())}"
                shutil.move(_CSV_FILE, bak)
                log.warning(
                    "[TRADE_HISTORY] CSV header/schema mismatch — backed up to %s "
                    "(writing new header)",
                    bak,
                )

        write_header = (not os.path.isfile(_CSV_FILE)) or os.path.getsize(_CSV_FILE) == 0
        with open(_CSV_FILE, "a", newline="") as f:
            w = csv.DictWriter(
                f,
                fieldnames=list(expected_cols),
                extrasaction="ignore",
                restval="",
            )
            if write_header:
                w.writeheader()
            w.writerow(row)
            f.flush()
            os.fsync(f.fileno())
    except Exception as e:
        log.exception("[CSV_WRITE] failed path=%s", _CSV_FILE)
        raise TradePersistenceError(f"trade_history.csv append failed: {_CSV_FILE}: {e}") from e

    log.info(
        "[CSV_WRITE] ok trade_id=%s pair=%s rows_cols=%d path=%s",
        row.get("trade_id", ""),
        row.get("pair", ""),
        len(expected_cols),
        _CSV_FILE,
    )


# ══════════════════════════════════════════════
# ADAPTIVE SCORING WEIGHT
# ══════════════════════════════════════════════
def score_weight(strategy_name: str) -> float:
    """
    Adaptive weight (0.5-1.5) for _score_signal().
    Now also considers setup cluster performance for the recent regime.

    win_rate > 55% → amplify (up to 1.5×)
    win_rate < 45% → dampen (down to 0.5×)
    insufficient data → 1.0×
    """
    stats = _perf.strategies.get(strategy_name)
    if stats is None or stats.total_trades < _MIN_TRADES:
        return 1.0

    last_n = stats.last_n_results[-_ROLLING_WINDOW:]
    if len(last_n) < _MIN_TRADES:
        return 1.0

    recent_wins = sum(1 for r in last_n if r == "win")
    wr = recent_wins / len(last_n)

    if wr > 0.65:
        return 1.5
    elif wr > 0.55:
        return 1.2
    elif wr < 0.35:
        return 0.5
    elif wr < 0.45:
        return 0.8
    return 1.0


# ══════════════════════════════════════════════
# STATS AND REPORTING
# ══════════════════════════════════════════════
def compute_stats() -> StrategyPerformance:
    return _perf


def get_performance() -> StrategyPerformance:
    return _perf


def log_learning_summary() -> None:
    for name, stats in _perf.strategies.items():
        if stats.total_trades == 0:
            continue
        w = score_weight(name)
        log.info(
            f"[LEARNING] {name} | "
            f"trades={stats.total_trades}  "
            f"win_rate={stats.win_rate*100:.1f}%  "
            f"avg_pnl={stats.avg_pnl_pct:+.2f}%  "
            f"avg_hold={stats.avg_hold_min:.0f}min  "
            f"weight={w:.1f}"
        )
    # Log cluster insights
    try:
        clusters = _load_clusters()
        if clusters:
            top = sorted(
                clusters.items(),
                key=lambda kv: kv[1].get("wins", 0) / max(kv[1].get("total", 1), 1),
                reverse=True
            )[:3]
            for k, v in top:
                wr = v["wins"] / max(v["total"], 1) * 100
                log.info(f"[CLUSTER TOP] {k} | wr={wr:.0f}% n={v['total']}")
    except Exception:
        pass


def write_daily_summary() -> None:
    _ensure_data_dir()
    summary = compute_daily_summary()
    with open(_DAILY_FILE, "w") as f:
        json.dump(summary, f, indent=2)
    try:
        from core.ops.telegram_notifier import notify_daily_report

        notify_daily_report(summary)
    except Exception:
        pass


def _try_persistence_auto_heal(
    engine,
    *,
    engine_count: int,
    exchange_count: int,
    persist_count: int,
    open_positions,
) -> None:
    """
    Re-sync live_positions.json from engine when drift is small (±N).

    Does not adopt exchange orphans — only heals persist↔engine mismatch.
    """
    if not bool(getattr(config, "PERSISTENCE_AUTO_HEAL_ENABLED", True)):
        return
    max_drift = int(getattr(config, "PERSISTENCE_AUTO_HEAL_MAX_DRIFT", 2) or 2)
    eng_ex = abs(int(engine_count) - int(exchange_count))
    eng_persist = abs(int(engine_count) - int(persist_count))
    if eng_ex > max_drift:
        log.warning(
            "[PERSISTENCE_DRIFT_HIGH] engine=%s exchange=%s drift=%s > max=%s — skip auto-heal",
            engine_count,
            exchange_count,
            eng_ex,
            max_drift,
        )
        return
    if eng_persist <= 0 or eng_persist > max_drift:
        return
    try:
        from core.persistence.live_positions_persistence import persist_open_positions_from_engine

        positions = open_positions if open_positions is not None else getattr(engine, "open_positions", [])
        persist_open_positions_from_engine(positions, log_tag="[PERSISTENCE_AUTO_HEAL]")
        log.info(
            "[PERSISTENCE_AUTO_HEAL] re-synced persist from engine "
            "engine=%s exchange=%s persist_before=%s",
            engine_count,
            exchange_count,
            persist_count,
        )
    except Exception as e:
        log.warning("[PERSISTENCE_AUTO_HEAL] failed: %s", e)


def write_live_positions(open_positions, engine=None, risk=None) -> None:
    """
    Persist all open LIVE positions for crash recovery.

    Delegates to live_positions_persistence (atomic, validated, full schema).
  Optional ``engine``/``risk`` enable shutdown exchange-truth guard.
    """
    try:
        if engine is not None:
            try:
                from core.execution.live_exchange_reconciliation import fetch_exchange_live_assets
                from core.persistence.live_positions_persistence import load_live_positions_json
                from core.recovery.position_recovery import count_live_open_positions

                engine_count = int(count_live_open_positions(engine))
                exchange_assets = fetch_exchange_live_assets(engine)
                exchange_count = int(exchange_assets.get("material_count") or 0)
                persisted_rows = load_live_positions_json()
                persist_count = int(len(persisted_rows or []))
                if engine_count != exchange_count or persist_count != engine_count:
                    log.warning(
                        "[PERSISTENCE_MISMATCH] engine_positions=%s exchange_assets=%s persist_positions=%s",
                        engine_count,
                        exchange_count,
                        persist_count,
                    )
                    _try_persistence_auto_heal(
                        engine,
                        engine_count=engine_count,
                        exchange_count=exchange_count,
                        persist_count=persist_count,
                        open_positions=open_positions,
                    )
            except Exception:
                log.debug("[PERSISTENCE_MISMATCH] pre-commit compare skipped", exc_info=True)

        if engine is not None:
            try:
                from core.execution.live_exchange_reconciliation import (
                    shutdown_live_reconciliation_guard,
                )

                if shutdown_live_reconciliation_guard(
                    engine,
                    risk,
                    open_positions=open_positions,
                ):
                    open_positions = getattr(engine, "open_positions", open_positions)
            except Exception:
                log.debug("[SHUTDOWN_RECONCILE] guard skipped", exc_info=True)

        from core.persistence.live_positions_persistence import persist_open_positions_from_engine

        persist_open_positions_from_engine(open_positions, log_tag="[PERSISTENCE]")
    except Exception as e:
        log.error("[PERSISTENCE] write_live_positions failed: %s", e, exc_info=True)


def print_terminal_summary() -> None:
    total = _perf.total_trades
    wins  = _perf.total_wins
    wr    = wins / total * 100 if total else 0
    print(
        f"\n{'═'*50}\n"
        f"  TRADE MEMORY SUMMARY\n"
        f"  Total trades : {total}\n"
        f"  Win rate     : {wr:.1f}%\n"
        f"  Total PnL    : {_perf.total_pnl_pct:+.2f}%\n"
        f"{'═'*50}"
    )
    for name, s in _perf.strategies.items():
        if s.total_trades == 0:
            continue
        print(
            f"  {name:<12} | trades={s.total_trades:3d} "
            f"wr={s.win_rate*100:5.1f}% "
            f"pnl={s.total_pnl_pct:+.2f}% "
            f"weight={score_weight(name):.1f}"
        )
    print("")


def append_equity_point(equity: float, net_capital: float, pnl_quote: float) -> None:
    _ensure_data_dir()
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    write_header = not os.path.exists(_EQUITY_FILE)
    with open(_EQUITY_FILE, "a") as f:
        if write_header:
            f.write("timestamp,equity,net_capital,pnl_quote\n")
        f.write(f"{ts},{equity:.0f},{net_capital:.0f},{pnl_quote:.0f}\n")