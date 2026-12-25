"""
Manual capital accounting for dashboard / ROI (external deposits & withdrawals).

Separate from ``capital.json`` / ``CapitalTracker`` flow detection — this file is the
authoritative **declared** net invested capital for **trading performance** metrics:

  net_invested_capital = starting_capital  (fixed PnL baseline for display)
  trading_pnl          = current_equity - starting_capital - total_deposit + total_withdrawal
  trading_pnl_pct      = (trading_pnl / starting_capital) * 100   if starting_capital > 0

All helpers are best-effort: failures log and return safe defaults; they never raise
to callers that must keep the trading loop alive.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from typing import Any

log = logging.getLogger(__name__)

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
CAPITAL_ACCOUNTING_PATH = os.path.join(_REPO_ROOT, "data", "capital_accounting.json")

# Seeded defaults (used if file missing or corrupt). Edit ``data/capital_accounting.json`` for ops.
_DEFAULT_ACCOUNTING_IDR: dict[str, Any] = {
    "schema_version": 1,
    "updated_at": 0.0,
    "starting_capital": 1_000_000.0,
    "total_deposit": 1_500_000.0,
    "total_withdrawal": 843_750.0,
    "net_invested_capital": 1_656_250.0,
    "notes": "Edit totals here after deposits/withdrawals; net is recomputed on save.",
}

_DEFAULT_ACCOUNTING_USDT: dict[str, Any] = {
    "schema_version": 1,
    "updated_at": 0.0,
    "starting_capital": 100.0,
    "total_deposit": 0.0,
    "total_withdrawal": 0.0,
    "net_invested_capital": 100.0,
    "notes": "Binance USDT baseline — edit after external deposits/withdrawals.",
}


def _default_accounting() -> dict[str, Any]:
    try:
        import config as _cfg

        if str(getattr(_cfg, "QUOTE_ASSET", "USDT") or "USDT").strip().upper() == "USDT":
            out = dict(_DEFAULT_ACCOUNTING_USDT)
            if str(getattr(_cfg, "TRADING_MODE", "paper") or "paper").strip().lower() == "paper":
                from core.persistence.paper_wallet_state import modal_awal_paper

                modal = modal_awal_paper()
                if modal > 0:
                    out["starting_capital"] = out["net_invested_capital"] = modal
            return out
    except Exception:
        pass
    return dict(_DEFAULT_ACCOUNTING_IDR)


def _recompute_net(acct: dict[str, Any]) -> float:
    """Fixed PnL baseline (starting capital only — deposits do not inflate baseline)."""
    return float(acct.get("starting_capital", 0) or 0)


def _total_invested_capital(acct: dict[str, Any]) -> float:
    sc = float(acct.get("starting_capital", 0) or 0)
    td = float(acct.get("total_deposit", 0) or 0)
    tw = float(acct.get("total_withdrawal", 0) or 0)
    return sc + td - tw


def load_capital_accounting(path: str | None = None) -> dict[str, Any]:
    """Load ``data/capital_accounting.json``; merge onto defaults; never raises."""
    p = os.path.abspath(path or CAPITAL_ACCOUNTING_PATH)
    out = _default_accounting()
    if not os.path.exists(p):
        out["net_invested_capital"] = _recompute_net(out)
        return out
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            log.warning("[CAPITAL_ACCOUNTING] root is not a dict path=%s", p)
            out["net_invested_capital"] = _recompute_net(out)
            return out
        out.update(data)
        out["net_invested_capital"] = _recompute_net(out)
        return out
    except Exception:
        log.exception("[CAPITAL_ACCOUNTING] load failed path=%s", p)
        out["net_invested_capital"] = _recompute_net(out)
        return out


def save_capital_accounting(fields: dict[str, Any], path: str | None = None) -> bool:
    """
    Merge ``fields`` into current file (or defaults), recompute ``net_invested_capital``,
    atomic JSON write. Returns False on failure.
    """
    p = os.path.abspath(path or CAPITAL_ACCOUNTING_PATH)
    try:
        base = load_capital_accounting(p)
        base.update({k: v for k, v in fields.items() if not str(k).startswith("_")})
        base["net_invested_capital"] = _recompute_net(base)
        base["updated_at"] = time.time()
        d = os.path.dirname(p) or "."
        os.makedirs(d, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(
            prefix=".capital_accounting_", suffix=".tmp", dir=d
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                fd = -1  # ownership transferred to file object
                json.dump(base, f, indent=2, default=str)
                f.flush()
                os.fsync(f.fileno())
            with open(tmp_path, encoding="utf-8") as rf:
                replay = json.load(rf)
            if not isinstance(replay, dict):
                raise ValueError("not a dict")
            os.replace(tmp_path, p)
            return True
        except Exception:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
            raise
    except Exception:
        log.exception("[CAPITAL_ACCOUNTING] save failed path=%s", p)
        return False


def calculate_trading_pnl(
    current_equity: float,
    accounting: dict[str, Any] | None = None,
) -> dict[str, float]:
    """
    Return floats for dashboard / emitter (never raises).

    Keys: ``starting_capital``, ``total_deposit``, ``total_withdrawal``,
    ``net_invested_capital``, ``trading_pnl``, ``trading_pnl_pct``, ``current_equity``.
    """
    ce = float(current_equity or 0.0)
    try:
        acct = accounting if accounting is not None else load_capital_accounting()
        sc = float(acct.get("starting_capital", 0) or 0)
        td = float(acct.get("total_deposit", 0) or 0)
        tw = float(acct.get("total_withdrawal", 0) or 0)
        baseline = _recompute_net(acct)
        tp = ce - sc - td + tw
        # 21 Okt 2026: aliran dari Log Transaksi Bybit (live) -> persen terhadap modal yang benar-benar disetor (awal + setoran - penarikan)
        _dasar = _total_invested_capital(acct) if acct.get("aliran_sumber") == "bybit_transaction_log" else sc
        pct = (tp / _dasar * 100.0) if _dasar > 0 else 0.0
        return {
            "starting_capital": round(sc, 2),
            "total_deposit": round(td, 2),
            "total_withdrawal": round(tw, 2),
            "net_invested_capital": round(baseline, 2),
            "total_invested_capital": round(_total_invested_capital(acct), 2),
            "trading_pnl": round(tp, 2),
            "trading_pnl_pct": round(pct, 4),
            "current_equity": round(ce, 2),
        }
    except Exception:
        log.exception("[CAPITAL_ACCOUNTING] calculate_trading_pnl failed equity=%s", ce)
        return {
            "starting_capital": 0.0,
            "total_deposit": 0.0,
            "total_withdrawal": 0.0,
            "net_invested_capital": 0.0,
            "trading_pnl": 0.0,
            "trading_pnl_pct": 0.0,
            "current_equity": round(ce, 2),
        }
