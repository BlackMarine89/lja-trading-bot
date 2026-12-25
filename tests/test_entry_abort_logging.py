"""
Regresi instrumentasi celah kandidat->posisi (2026-08-08).

Kandidat bisa lolos semua gate tapi 0 posisi terbuka,
tanpa jejak apa pun. Test ini mengunci perilaku pembungkus:
  - kandidat gagal jadi posisi -> tercatat + alasan terklasifikasi
  - kandidat berhasil          -> TIDAK tercatat (tak ada berisik palsu)
  - kegagalan pencatatan tidak boleh menjatuhkan jalur entry
"""

import json

import pytest

from core.execution import entry_guards


class FakeEngine:
    def __init__(self, n=0):
        self.open_positions = list(range(n))


@pytest.fixture
def abort_log(tmp_path, monkeypatch):
    p = tmp_path / "aborts.jsonl"
    monkeypatch.setattr(entry_guards, "_ABORT_PATH", str(p))
    return p


def _read(p):
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text().strip().splitlines() if x]


# ── klasifikasi alasan ───────────────────────────────────────────────────────

@pytest.mark.parametrize("msgs,expected", [
    (["INFO:[X] SKIP — qty=0"], "qty_zero"),
    (["WARNING:[X] SKIP PAPER — ask=0"], "ask_zero"),
    (["WARNING:[X] SKIP PAPER — orderbook error: timeout"], "orderbook_error"),
    (["INFO:[X] sector_crowd_block reason=cluster"], "sector_crowd_block"),
    (["INFO:[X] LIVE_SKIP compression code=dd"], "compression"),
    (["INFO:[X] ENTRY_GUARD_SKIP last_candle_red"], "entry_guard"),
    (["INFO:tidak dikenal"], "unknown"),
    ([], "unknown"),
])
def test_classify_abort(msgs, expected):
    assert entry_guards.classify_abort(msgs) == expected


def test_classify_picks_first_match_in_order():
    msgs = ["INFO:mulai", "INFO:[X] SKIP — qty=0", "INFO:[X] cooldown aktif"]
    assert entry_guards.classify_abort(msgs) == "qty_zero"


# ── pencatatan ───────────────────────────────────────────────────────────────

def test_log_entry_abort_writes_record(abort_log):
    entry_guards.log_entry_abort(
        "X/USDT",
        messages=["INFO:[X] SKIP — qty=0"],
        decision_trace={"final_edge_score": 0.71, "trap_probability": 0.23},
        price=1.23, regime="TRENDING", eff=3,
    )
    rec = _read(abort_log)[-1]
    assert rec["pair"] == "X/USDT"
    assert rec["reason"] == "qty_zero"
    assert rec["final_edge_score"] == 0.71
    assert rec["regime"] == "TRENDING"
    assert rec["messages"]


def test_log_entry_abort_truncates_messages(abort_log):
    entry_guards.log_entry_abort("X/USDT", messages=[f"m{i}" for i in range(40)])
    assert len(_read(abort_log)[-1]["messages"]) <= 12


def test_log_entry_abort_fail_open(abort_log):
    # decision_trace bukan dict & messages None -> tidak boleh raise
    entry_guards.log_entry_abort("Y/USDT", messages=None, decision_trace="bukan dict")
    assert _read(abort_log)[-1]["reason"] == "unknown"


# ── pembungkus di main ───────────────────────────────────────────────────────

def test_wrapper_logs_when_no_position_opened(abort_log, monkeypatch):
    import main

    eng = FakeEngine(2)  # tetap 2 posisi -> gagal
    monkeypatch.setattr(main, "_commit_qualified_entry_impl",
                        lambda **kw: main.log.info("[Z/USDT] SKIP — qty=0"))
    main._commit_qualified_entry(
        pair="Z/USDT", engine=eng, risk=None, health=None, signal=None,
        decision_trace={}, post_pred=None, pre_regime="TRENDING",
        current_price_quote=1.0, ob_met=None, eff=2,
    )
    recs = _read(abort_log)
    assert len(recs) == 1 and recs[0]["pair"] == "Z/USDT"
    assert recs[0]["reason"] == "qty_zero"


def test_wrapper_silent_when_position_opened(abort_log, monkeypatch):
    import main

    eng = FakeEngine(2)

    def _impl(**kw):
        eng.open_positions.append("baru")  # posisi bertambah -> sukses

    monkeypatch.setattr(main, "_commit_qualified_entry_impl", _impl)
    main._commit_qualified_entry(
        pair="Z/USDT", engine=eng, risk=None, health=None, signal=None,
        decision_trace={}, post_pred=None, pre_regime="TRENDING",
        current_price_quote=1.0, ob_met=None, eff=2,
    )
    assert _read(abort_log) == []


def test_wrapper_removes_log_handler(abort_log, monkeypatch):
    """Handler tak boleh menumpuk tiap panggilan (kebocoran memori/CPU)."""
    import main

    eng = FakeEngine(1)
    monkeypatch.setattr(main, "_commit_qualified_entry_impl", lambda **kw: None)
    n0 = len(main.log.handlers)
    for _ in range(5):
        main._commit_qualified_entry(
            pair="Z/USDT", engine=eng, risk=None, health=None, signal=None,
            decision_trace={}, post_pred=None, pre_regime="",
            current_price_quote=1.0, ob_met=None, eff=1,
        )
    assert len(main.log.handlers) == n0


def test_wrapper_removes_handler_even_on_exception(abort_log, monkeypatch):
    import main

    eng = FakeEngine(1)

    def _boom(**kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(main, "_commit_qualified_entry_impl", _boom)
    n0 = len(main.log.handlers)
    with pytest.raises(RuntimeError):
        main._commit_qualified_entry(
            pair="Z/USDT", engine=eng, risk=None, health=None, signal=None,
            decision_trace={}, post_pred=None, pre_regime="",
            current_price_quote=1.0, ob_met=None, eff=1,
        )
    assert len(main.log.handlers) == n0
