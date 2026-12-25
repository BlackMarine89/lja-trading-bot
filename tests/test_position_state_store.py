"""Tests for ``core.persistence.position_state_store`` and recovery merge helpers."""

from __future__ import annotations

import json
from unittest import mock

def test_write_load_roundtrip(tmp_path) -> None:
    from core.persistence import position_state_store as pss

    p = str(tmp_path / "position_runtime_state.json")
    rows = [
        {
            "id": "abc123",
            "pair": "DOGE/IDR",
            "mode": "live",
            "entry_price": 1984.0,
            "stop_loss": 1910.0,
            "take_profit": 2140.0,
            "qty": 66.18,
            "direction": "long",
        }
    ]
    assert pss.write_snapshot_from_rows(rows, path=p) is True
    by_id = pss.load_snapshot(p)
    assert "abc123" in by_id
    assert by_id["abc123"]["pair"] == "DOGE/IDR"
    assert by_id["abc123"]["take_profit"] == 2140.0


def test_load_corrupt_json_returns_empty(tmp_path) -> None:
    from core.persistence import position_state_store as pss

    p = tmp_path / "bad.json"
    p.write_text("{not valid json", encoding="utf-8")
    assert pss.load_snapshot(str(p)) == {}


def test_load_missing_file_returns_empty(tmp_path) -> None:
    from core.persistence import position_state_store as pss

    assert pss.load_snapshot(str(tmp_path / "nope.json")) == {}


def test_merge_store_into_record_fills_thin_row() -> None:
    from core.persistence import position_state_store as pss

    thin = {"id": "x", "pair": "BTC/IDR", "entry_price": 1e9, "qty": 0.01}
    store = {
        "x": {
            "id": "x",
            "pair": "BTC/IDR",
            "stop_loss": 9e8,
            "take_profit": 1.1e9,
            "trailing_active": True,
            "trailing_stop": 1.05e9,
            "partial_tp_done": True,
        }
    }
    merged = pss.merge_store_into_record(thin, store)
    assert merged["stop_loss"] == 9e8
    assert merged["take_profit"] == 1.1e9
    assert merged["trailing_active"] is True
    assert merged["trailing_stop"] == 1.05e9
    assert merged["partial_tp_done"] is True


def test_assess_post_merge_metadata() -> None:
    from core.persistence import position_state_store as pss

    ok_rec = {
        "entry_price": 100.0,
        "stop_loss": 95.0,
        "take_profit": 110.0,
        "direction": "long",
    }
    assert pss.assess_post_merge_metadata(ok_rec) == (False, "")

    unsafe, reason = pss.assess_post_merge_metadata(
        {"entry_price": 100.0, "stop_loss": 0.0, "take_profit": 110.0, "direction": "long"}
    )
    assert unsafe is True
    assert reason == "missing_tp_sl"


def test_remove_position_from_store(tmp_path) -> None:
    from core.persistence import position_state_store as pss

    p = str(tmp_path / "position_runtime_state.json")
    rows = [
        {"id": "a", "pair": "ETH/IDR", "mode": "live"},
        {"id": "b", "pair": "BTC/IDR", "mode": "live"},
    ]
    assert pss.write_snapshot_from_rows(rows, path=p)
    pss.remove_position_from_store(position_id="a", path=p)
    snap = pss.load_snapshot(p)
    assert set(snap) == {"b"}


def test_write_atomic_replace_failure_keeps_prior_snapshot(tmp_path) -> None:
    from core.persistence import position_state_store as pss

    p = str(tmp_path / "position_runtime_state.json")
    v1 = [{"id": "1", "pair": "A/IDR", "mode": "live"}]
    v2 = [{"id": "2", "pair": "B/IDR", "mode": "live"}]
    assert pss.write_snapshot_from_rows(v1, path=p) is True
    with mock.patch("os.replace", side_effect=OSError("ebusy")):
        assert pss.write_snapshot_from_rows(v2, path=p) is False
    snap = pss.load_snapshot(p)
    assert "1" in snap and "2" not in snap


def test_upsert_merge_preserves_sl_when_new_has_zero(tmp_path) -> None:
    from core.recovery import position_recovery as pr

    live = str(tmp_path / "live_positions.json")
    rich = {
        "id": "p1",
        "pair": "DOGE/IDR",
        "entry_price": 100.0,
        "qty": 10.0,
        "stop_loss": 90.0,
        "take_profit": 120.0,
        "mode": "live",
    }
    pr._write_file(live, [rich])
    thin = {
        "id": "p1",
        "pair": "DOGE/IDR",
        "entry_price": 100.0,
        "qty": 10.0,
        "stop_loss": 0.0,
        "take_profit": 0.0,
        "mode": "live",
    }
    pr._upsert_record(live, thin)
    rows = pr._load_file(live)
    assert len(rows) == 1
    assert rows[0]["stop_loss"] == 90.0
    assert rows[0]["take_profit"] == 120.0


def test_paper_rows_not_written_to_runtime_store(tmp_path) -> None:
    from core.persistence import position_state_store as pss

    p = str(tmp_path / "position_runtime_state.json")
    rows = [{"id": "p", "pair": "X/IDR", "mode": "paper"}]
    assert pss.write_snapshot_from_rows(rows, path=p) is True
    with open(p, encoding="utf-8") as f:
        data = json.load(f)
    assert data["positions"] == []
