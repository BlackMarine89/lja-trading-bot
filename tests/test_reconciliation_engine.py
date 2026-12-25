"""Paper book reconciliation — trading gate."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import config
from core.ops.reconciliation_engine import run_position_reconciliation


def test_paper_reconciliation_uses_paper_file(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "TRADING_MODE", "paper")

    paper_file = tmp_path / "paper_positions.json"
    paper_file.write_text(
        '[{"pair": "BTC/USDT", "qty": 1.0, "real_qty": 1.0, "entry_price": 100.0}]',
        encoding="utf-8",
    )
    import core.persistence.live_positions_persistence as lpp

    monkeypatch.setattr(lpp, "PAPER_POSITIONS_FILE", str(paper_file))

    class Pos:
        pair = "BTC/USDT"
        qty = 1.0

    engine = SimpleNamespace(open_positions=[Pos()])
    report = run_position_reconciliation(engine)
    assert report.ok is True
    assert report.engine_count == 1
    assert report.live_file_count == 1
    assert not report.issues


def test_paper_reconciliation_fails_on_mismatch(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "TRADING_MODE", "paper")

    paper_file = tmp_path / "paper_positions.json"
    paper_file.write_text("[]", encoding="utf-8")
    import core.persistence.live_positions_persistence as lpp

    monkeypatch.setattr(lpp, "PAPER_POSITIONS_FILE", str(paper_file))

    class Pos:
        pair = "ETH/USDT"
        qty = 1.0

    engine = SimpleNamespace(open_positions=[Pos()])
    report = run_position_reconciliation(engine)
    assert report.ok is True  # single medium ghost — below 3-issue threshold
    assert report.engine_count == 1
    assert report.live_file_count == 0


def test_merge_duplicate_position_records_weighted_entry():
    from core.persistence.live_positions_persistence import merge_duplicate_position_records

    rows = [
        {
            "id": "a1",
            "pair": "HUMA/USDT",
            "mode": "paper",
            "qty": 100.0,
            "real_qty": 100.0,
            "entry_price": 0.02,
            "opened_at": 100.0,
        },
        {
            "id": "a2",
            "pair": "HUMA/USDT",
            "mode": "paper",
            "qty": 200.0,
            "real_qty": 200.0,
            "entry_price": 0.03,
            "opened_at": 200.0,
        },
    ]
    merged, notes = merge_duplicate_position_records(rows)
    assert notes == ["HUMA/USDT x2"]
    assert len(merged) == 1
    assert merged[0]["qty"] == pytest.approx(300.0)
    assert merged[0]["entry_price"] == pytest.approx((100 * 0.02 + 200 * 0.03) / 300)


def test_repair_paper_duplicates_clears_reconciliation(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "TRADING_MODE", "paper")

    paper_file = tmp_path / "paper_positions.json"
    paper_file.write_text(
        json.dumps(
            [
                {
                    "id": "h1",
                    "pair": "HUMA/USDT",
                    "mode": "paper",
                    "qty": 10.0,
                    "real_qty": 10.0,
                    "entry_price": 1.0,
                    "opened_at": 1.0,
                },
                {
                    "id": "h2",
                    "pair": "HUMA/USDT",
                    "mode": "paper",
                    "qty": 20.0,
                    "real_qty": 20.0,
                    "entry_price": 1.0,
                    "opened_at": 2.0,
                },
            ]
        ),
        encoding="utf-8",
    )
    import core.persistence.live_positions_persistence as lpp

    monkeypatch.setattr(lpp, "PAPER_POSITIONS_FILE", str(paper_file))

    class Pos:
        def __init__(self, pair, qty, entry=1.0, opened_at=1.0):
            self.pair = pair
            self.qty = qty
            self.real_qty = qty
            self.entry_price = entry
            self.opened_at = opened_at

    engine = SimpleNamespace(
        open_positions=[
            Pos("HUMA/USDT", 10.0, opened_at=1.0),
            Pos("HUMA/USDT", 20.0, opened_at=2.0),
        ]
    )
    from core.ops.reconciliation_engine import repair_paper_position_duplicates, run_position_reconciliation

    out = repair_paper_position_duplicates(engine)
    assert out["repaired"] is True
    assert "HUMA/USDT x2" in out["merged"]
    report = run_position_reconciliation(engine)
    assert report.ok is True
    assert not any(i.code == "duplicate_tracked" for i in report.issues)
    assert len(engine.open_positions) == 1
    assert float(engine.open_positions[0].qty) == pytest.approx(30.0)
