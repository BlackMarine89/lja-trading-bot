"""ASYM_GUARD exit reason canonical mapping."""

from core.execution.exit_layers import (
    ENTRY_QUALITY_ABORT,
    TREND_STALL_EXIT,
    normalize_exit_reason,
)


def test_catastrophe_stop_not_bot_exit():
    assert normalize_exit_reason("CATASTROPHE_STOP") == "CATASTROPHE_STOP"


def test_initial_stop_passthrough():
    assert normalize_exit_reason("INITIAL_STOP") == "INITIAL_STOP"


def test_entry_quality_abort_not_bot_exit():
    assert normalize_exit_reason("ENTRY_QUALITY_ABORT") == ENTRY_QUALITY_ABORT


def test_trend_stall_exit_not_bot_exit():
    assert normalize_exit_reason("TREND_STALL_EXIT") == TREND_STALL_EXIT
