"""Trade quality memory — realized PnL and giveback pair penalties."""

from __future__ import annotations

from core.behavior import trade_quality_memory as tqm
from core.ml.lose_lesson_engine import ingest_exit_giveback_lesson


def test_effective_pnl_derives_from_prices_when_quote_zero():
    rec = {
        "entry_price": 67.08,
        "exit_price": 65.11,
        "qty": 1.14,
        "pnl_quote": 0.0,
        "pnl_pct": 0.96,
        "result": "win",
    }
    assert tqm._effective_pnl_quote(rec) < -2.0
    assert tqm._effective_pnl_pct(rec) < -2.0
    assert tqm._effective_result(rec) == "loss"


def test_giveback_row_detected_from_system_failure_reason():
    rec = {
        "system_failure_reason": "peak_giveback",
        "pnl_pct": -2.5,
        "result": "loss",
    }
    assert tqm._is_giveback_row(rec)


def test_evaluate_pair_memory_penalizes_high_giveback_rate(monkeypatch):
    mem = {
        "pairs": {
            "SOL/USDT": {
                "n": 5,
                "winrate": 0.4,
                "expectancy": -0.18,
                "confidence": 0.5,
            }
        },
        "pair_extras": {
            "SOL/USDT": {
                "trap_frequency": 0.3,
                "continuation_success": 0.5,
                "overextension_failure_rate": 0.2,
                "giveback_rate": 0.4,
                "giveback_count": 2,
            }
        },
        "regimes": {},
        "setups": {},
        "btc_environments": {},
    }
    monkeypatch.setattr(tqm, "load_memory", lambda **_: mem)
    out = tqm.evaluate_pair_memory("SOL/USDT", regime="TRENDING", setup_type="continuation")
    assert out["pair_expectancy"] < 0
    assert out["final_memory_adjustment"] < -0.05


def test_ingest_exit_giveback_lesson_derives_loss_from_prices(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "core.ml.lose_lesson_engine._LESSONS_PATH",
        str(tmp_path / "lose_lessons.jsonl"),
    )
    monkeypatch.setattr(
        "core.ml.lose_lesson_engine._PLAYBOOK_PATH",
        str(tmp_path / "lose_playbook.json"),
    )
    monkeypatch.setattr("core.ml.lose_lesson_engine._enabled", lambda: True)
    monkeypatch.setattr("core.ml.lose_lesson_engine.reset_dedup_cache", lambda: None)
    monkeypatch.setattr("core.ml.lose_lesson_engine._DEDUP_LOADED", True)

    lesson = ingest_exit_giveback_lesson(
        {
            "trade_id": "test_gb_1",
            "pair": "HYPE/USDT",
            "entry_price": 10.0,
            "exit_price": 9.5,
            "qty": 2.0,
            "pnl_quote": 0.0,
            "pnl_pct": 0.5,
            "exit_reason": "STOP LOSS",
            "max_profit_pct": 1.2,
            "system_failure_reason": "peak_giveback",
        }
    )
    assert lesson is not None
    assert lesson["source"] == "exit_giveback"
    assert "peak_giveback" in lesson["loss_drivers"]
    assert lesson["pnl_quote"] < 0
