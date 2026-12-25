"""Exit infrastructure vs strategy loss — streak must not punish screening."""

from __future__ import annotations

import config
from core.execution.exit_failure_classifier import (
    TRADE_OUTCOME_CLEAN,
    TRADE_OUTCOME_EXCLUDED,
    TRADE_OUTCOME_SYSTEM_FAILURE,
    classify_trade_outcome,
    counts_toward_quality_memory,
    counts_toward_strategy_learning,
    is_exit_infrastructure_loss,
    is_exit_infrastructure_trade_record,
    is_system_failure_trade_record,
)


def test_manual_override_is_infrastructure():
    assert is_exit_infrastructure_loss(
        reason="MANUAL_OVERRIDE (external sell)",
        pnl=-8.0,
        peak_profit_pct=0.0,
    )


def test_peak_giveback_is_strategy_loss_not_infrastructure(monkeypatch):
    """Koreksi 2026-09-05: naik lalu balik kena stop = hasil strategi.

    Cabang lama hanya menyala saat pnl < 0, jadi ia hanya pernah membuang trade
    """
    assert not is_exit_infrastructure_loss(
        reason="STOP LOSS",
        pnl=-5.0,
        peak_profit_pct=0.0818,
    )


def test_peak_giveback_still_flaggable_via_config(monkeypatch):
    """Perilaku lama tetap bisa dihidupkan untuk forensik."""
    import config as _cfg

    monkeypatch.setattr(_cfg, "EXIT_INFRA_PEAK_GIVEBACK_AS_FAILURE", True, raising=False)
    assert is_exit_infrastructure_loss(
        reason="STOP LOSS",
        pnl=-5.0,
        peak_profit_pct=0.0818,
    )


def test_genuine_sl_without_peak_is_strategy_loss():
    assert not is_exit_infrastructure_loss(
        reason="STOP LOSS",
        pnl=-2.0,
        peak_profit_pct=0.005,
    )


def test_trade_record_manual_override_excluded():
    assert is_exit_infrastructure_trade_record(
        {
            "pair": "OPN/USDT",
            "exit_reason": "MANUAL_OVERRIDE",
            "pnl_quote": -8.21,
            "pnl_pct": -9.65,
        }
    )


def test_hbar_stale_pqs_is_system_failure():
    oc = classify_trade_outcome(
        {
            "trade_id": "hbar_test_stale",
            "pair": "HBAR/USDT",
            "strategy": "EARLY_MOMENTUM",
            "exit_reason": "POSITION QUALITY EXIT (PQS=0.10)",
            "pnl_pct": -5.53,
            "hold_minutes": 2884.7,
        }
    )
    assert oc["trade_outcome_class"] == TRADE_OUTCOME_SYSTEM_FAILURE
    assert oc["system_failure_reason"] == "stale_monitor_pqs_exit"
    assert not oc["counts_toward_strategy_learning"]


def test_exchange_recovery_is_excluded():
    oc = classify_trade_outcome(
        {
            "trade_id": "recv_BTC_1",
            "pair": "BTC/IDR",
            "strategy": "EXCHANGE_RECOVERY",
            "exit_reason": "MANUAL_OVERRIDE (external sell)",
            "pnl_pct": -1.0,
        }
    )
    assert oc["trade_outcome_class"] == TRADE_OUTCOME_EXCLUDED
    assert not is_system_failure_trade_record(
        {"trade_id": "recv_BTC_1", "strategy": "EXCHANGE_RECOVERY", "pnl_pct": -1}
    )


def test_flat_manual_override_large_pnl_is_excluded_accounting():
    oc = classify_trade_outcome(
        {
            "trade_id": "acct_doge_1",
            "pair": "DOGE/USDT",
            "entry_price": 0.08539,
            "exit_price": 0.08542,
            "realized_pnl_quote": -50.0,
            "exit_reason": "MANUAL_OVERRIDE",
            "strategy": "TREND",
        }
    )
    assert oc["trade_outcome_class"] == TRADE_OUTCOME_EXCLUDED
    assert not oc["counts_toward_strategy_learning"]


def test_clean_stop_loss_counts_toward_learning():
    oc = classify_trade_outcome(
        {
            "trade_id": "abc",
            "pair": "VVV/USDT",
            "strategy": "TREND",
            "exit_reason": "STOP LOSS",
            "pnl_pct": -2.0,
            "hold_minutes": 30,
        }
    )
    assert oc["trade_outcome_class"] == TRADE_OUTCOME_CLEAN
    assert counts_toward_strategy_learning(oc)


def test_peak_giveback_counts_toward_strategy_learning():
    trade = {
        "trade_id": "gb_sol",
        "pair": "SOL/USDT",
        "strategy": "CONSENSUS_CONT",
        "exit_reason": "STOP LOSS",
        "pnl_pct": -2.9,
        "max_profit_pct": 1.5,
        "hold_minutes": 120,
    }
    # Koreksi 2026-09-05: trade ini HARUS ikut dihitung. Membuangnya hanya
    # menghapus kerugian, tidak pernah keuntungan -> statistik bias ke atas.
    oc = classify_trade_outcome(trade)
    assert oc["trade_outcome_class"] != TRADE_OUTCOME_SYSTEM_FAILURE
    assert oc["system_failure_reason"] == ""
    assert counts_toward_strategy_learning(trade)
    assert counts_toward_quality_memory(trade)


def test_mfe_percent_points_not_misread_as_fraction():
    from core.execution.exit_failure_classifier import peak_profit_frac_from_trade

    assert abs(peak_profit_frac_from_trade({"mfe_pct": 0.7315}) - 0.007315) < 1e-6


def test_manual_override_excluded_from_quality_memory():
    trade = {
        "trade_id": "acct_doge_1",
        "pair": "DOGE/USDT",
        "entry_price": 0.08539,
        "exit_price": 0.08542,
        "realized_pnl_quote": -50.0,
        "exit_reason": "MANUAL_OVERRIDE",
        "strategy": "TREND",
    }
    oc = classify_trade_outcome(trade)
    assert oc["trade_outcome_class"] == TRADE_OUTCOME_EXCLUDED
    assert not counts_toward_quality_memory(trade)


def test_opn_known_peak_classified(monkeypatch):
    monkeypatch.setattr(config, "KNOWN_SYSTEM_FAILURE_TRADE_IDS", frozenset({"contoh-1"}))
    oc = classify_trade_outcome(
        {
            "trade_id": "contoh-1",
            "pair": "OPN/USDT",
            "strategy": "EARLY_MOMENTUM",
            "exit_reason": "MANUAL_OVERRIDE",
            "pnl_pct": -9.0,
            "hold_minutes": 260.0,
        }
    )
    assert oc["trade_outcome_class"] == TRADE_OUTCOME_SYSTEM_FAILURE


def test_recompute_streak_skips_infrastructure(monkeypatch):
    from core.persistence import trade_history_json as thj

    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "LIVE_PNL_STATS_EPOCH_TS", 0.0)

    def _runtime(trades):
        return (list(trades or []), [])

    def _history(trades):
        clean = [
            t
            for t in (trades or [])
            if "MANUAL_OVERRIDE" not in str(t.get("exit_reason") or "").upper()
        ]
        return clean, len(trades or []) - len(clean)

    monkeypatch.setattr(thj, "filter_trades_for_runtime_stats", _runtime)
    monkeypatch.setattr(thj, "filter_trades_for_trading_history", _history)
    trades = [
        {"pair": "A/USDT", "realized_pnl_quote": -1, "exit_reason": "STOP LOSS", "closed_at": 1, "live_or_shadow": "live"},
        {
            "pair": "OPN/USDT",
            "realized_pnl_quote": -8,
            "exit_reason": "MANUAL_OVERRIDE",
            "closed_at": 2,
            "live_or_shadow": "live",
        },
        {"pair": "B/USDT", "realized_pnl_quote": -1, "exit_reason": "STOP LOSS", "closed_at": 3, "live_or_shadow": "live"},
    ]
    assert thj.recompute_consecutive_losses(trades) == 2.0
