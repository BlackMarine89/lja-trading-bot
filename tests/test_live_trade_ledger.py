from __future__ import annotations

from pathlib import Path

from core.persistence import live_trade_ledger as ltl


def test_append_and_load_live_history(tmp_path, monkeypatch):
    ledger = tmp_path / "trade_ledger.jsonl"
    index = tmp_path / "live_history_index.json"
    closed = tmp_path / "closed_positions.json"
    monkeypatch.setattr(ltl, "LEDGER_PATH", str(ledger))
    monkeypatch.setattr(ltl, "INDEX_PATH", str(index))
    monkeypatch.setattr(ltl, "CLOSED_POSITIONS_PATH", str(closed))

    ok = ltl.append_live_history_event(
        trade_uuid="t-1",
        position_uuid="p-1",
        pair="BTC/IDR",
        side="LONG",
        strategy="TREND",
        policy="MOMENTUM_HUNTER",
        status="ENTRY",
    )
    assert ok is True

    ok2 = ltl.append_live_history_event(
        trade_uuid="t-1",
        position_uuid="p-1",
        pair="BTC/IDR",
        side="LONG",
        strategy="TREND",
        policy="MOMENTUM_HUNTER",
        pnl=1234.0,
        pnl_pct=1.23,
        status="EXIT",
    )
    assert ok2 is True

    rows = ltl.load_live_history()
    assert len(rows) == 2
    assert rows[0]["status"] in ("EXIT", "ENTRY")
    assert Path(index).is_file()
    assert Path(closed).is_file()


def test_validate_live_history_missing_fields_recovered(tmp_path, monkeypatch):
    ledger = tmp_path / "trade_ledger.jsonl"
    monkeypatch.setattr(ltl, "LEDGER_PATH", str(ledger))
    monkeypatch.setattr(ltl, "INDEX_PATH", str(tmp_path / "idx.json"))
    monkeypatch.setattr(ltl, "CLOSED_POSITIONS_PATH", str(tmp_path / "closed.json"))
    ledger.write_text('{"trade_uuid":"x","pair":"ETH/IDR"}\n', encoding="utf-8")

    report = ltl.validate_live_history()
    assert report["ledger_rows"] == 1
    assert report["missing_fields"] >= 1
