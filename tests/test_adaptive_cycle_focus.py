"""Adaptive cycle focus — portfolio monitor when book is full."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import config
from core.ops.adaptive_cycle_focus import held_live_pairs, resolve_adaptive_cycle_focus


class _Pos:
    def __init__(self, pair: str) -> None:
        self.pair = pair
        self.position_type = "live"
        self.is_paper = False


def test_held_live_pairs_dedupes():
    engine = SimpleNamespace(open_positions=[_Pos("BTC/USDT"), _Pos("btc/usdt"), _Pos("ETH/USDT")])
    assert held_live_pairs(engine) == ["BTC/USDT", "ETH/USDT"]


@patch("core.exchange.realtime_tier3_fallback.tier3_fallback_active", return_value=False)
@patch("core.intelligence.live_ranking_selector.entry_slots_for_cycle", return_value=0)
@patch("core.risk.exposure_governance.effective_exposure_count", return_value=8)
@patch("core.risk.exposure_governance.standard_entry_ceiling", return_value=(8, 8, 0, 0))
def test_portfolio_monitor_when_book_full(_ceil, _eff, _slots, _tier3):
    engine = SimpleNamespace(open_positions=[_Pos("XRP/USDT"), _Pos("SOL/USDT")])
    risk = MagicMock()
    focus = resolve_adaptive_cycle_focus(
        engine=engine,
        risk=risk,
        btc_bias="neutral",
        cycle=10,
    )
    assert focus["mode"] == "portfolio_monitor"
    assert focus["skip_pair_screening"] is True
    assert focus["skip_shadow_orchestration"] is True
    assert focus["held_pairs"] == ["SOL/USDT", "XRP/USDT"]
    assert float(focus["loop_sleep_sec"]) == float(config.ADAPTIVE_FOCUS_MONITOR_SLEEP_SEC)


@patch("core.intelligence.live_ranking_selector.entry_slots_for_cycle", return_value=2)
@patch("core.risk.exposure_governance.effective_exposure_count", return_value=4)
@patch("core.risk.exposure_governance.standard_entry_ceiling", return_value=(8, 8, 4, 0))
def test_scan_mode_when_slots_available(_ceil, _eff, _slots):
    engine = SimpleNamespace(open_positions=[_Pos("BTC/USDT")])
    focus = resolve_adaptive_cycle_focus(
        engine=engine,
        risk=MagicMock(),
        btc_bias="bullish",
        cycle=3,
    )
    assert focus["mode"] == "scan"
    assert focus["skip_pair_screening"] is False


@patch("core.intelligence.live_ranking_selector.entry_slots_for_cycle", return_value=1)
@patch("core.risk.exposure_governance.effective_exposure_count", return_value=5)
@patch("core.risk.exposure_governance.standard_entry_ceiling", return_value=(8, 8, 0, 0))
def test_massive_screening_keeps_scan_when_slots_open(_ceil, _eff, _slots):
    focus = resolve_adaptive_cycle_focus(
        engine=SimpleNamespace(open_positions=[_Pos("BTC/USDT")]),
        risk=MagicMock(),
        btc_bias="neutral",
        cycle=7,
    )
    assert focus["mode"] == "scan"
    assert focus["skip_pair_screening"] is False
    assert focus["mode"] == "scan"  # reason bisa scan_default atau massive_screening


@patch("core.intelligence.live_ranking_selector.entry_slots_for_cycle", return_value=0)
@patch("core.risk.exposure_governance.effective_exposure_count", return_value=6)
@patch("core.risk.exposure_governance.standard_entry_ceiling", return_value=(8, 8, 0, 0))
def test_portfolio_monitor_on_treasury_block(_ceil, _eff, _slots):
    focus = resolve_adaptive_cycle_focus(
        engine=SimpleNamespace(open_positions=[]),
        risk=MagicMock(),
        btc_bias="neutral",
        cycle=5,
        skip_new_entries=True,
    )
    assert focus["mode"] == "portfolio_monitor"
    assert "entries_blocked" in str(focus.get("reason"))


@patch("core.intelligence.live_ranking_selector.entry_slots_for_cycle", return_value=0)
@patch("core.risk.exposure_governance.effective_exposure_count", return_value=8)
@patch("core.risk.exposure_governance.standard_entry_ceiling", return_value=(8, 8, 0, 0))
def test_probe_watchlist_every_n_cycles(_ceil, _eff, _slots):
    engine = SimpleNamespace(open_positions=[_Pos("ADA/USDT")])
    focus = resolve_adaptive_cycle_focus(
        engine=engine,
        risk=MagicMock(),
        btc_bias="neutral",
        cycle=15,
    )
    assert focus["probe_watchlist"] is True
