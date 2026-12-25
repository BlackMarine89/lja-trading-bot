"""Tests for exchange-native Bybit SL/TP arming."""

from __future__ import annotations

import json
import os
import tempfile

import config
from core.exchange import bybit_exchange_sltp as sltp


def test_effective_stop_from_dict():
    row = {
        "hard_stop_loss": 0.31,
        "stop_loss": 0.30,
        "trailing_stop": 0.315,
        "profit_floor": 0.312,
    }
    assert sltp.effective_exchange_stop_from_dict(row) == 0.315


def test_armed_state_roundtrip(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "armed.json")
        monkeypatch.setattr(config, "EXCHANGE_SLTP_STATE_PATH", path)
        monkeypatch.setattr(sltp, "_STATE_PATH", path)
        sltp.save_armed_state({"armed": True, "pairs": {"BTC/USDT": {"sl": 90000}}})
        st = sltp.load_armed_state()
        assert st["armed"] is True
        assert "BTC/USDT" in st["pairs"]


def test_bot_exit_not_blocked_on_ac_when_armed(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "armed.json")
        monkeypatch.setattr(config, "EXCHANGE_SLTP_ENABLED", True)
        monkeypatch.setattr(config, "EXCHANGE_SLTP_SKIP_BOT_EXIT_WHEN_ARMED", True)
        monkeypatch.setattr(config, "EXCHANGE_SLTP_STATE_PATH", path)
        monkeypatch.setattr(sltp, "_STATE_PATH", path)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"armed": True, "pairs": {"ETH/USDT": {}}}, fh)
        monkeypatch.setattr(
            "core.ops.ups_power_guard.is_on_ac_power", lambda: True, raising=False
        )
        assert sltp.bot_exit_blocked_for_pair("ETH/USDT") is False


def test_bot_exit_blocked_on_battery_when_armed(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "armed.json")
        monkeypatch.setattr(config, "EXCHANGE_SLTP_ENABLED", True)
        monkeypatch.setattr(config, "EXCHANGE_SLTP_SKIP_BOT_EXIT_WHEN_ARMED", True)
        monkeypatch.setattr(config, "EXCHANGE_SLTP_STATE_PATH", path)
        monkeypatch.setattr(sltp, "_STATE_PATH", path)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"armed": True, "pairs": {"ETH/USDT": {}}}, fh)
        monkeypatch.setattr(
            "core.ops.ups_power_guard.is_on_ac_power", lambda: False, raising=False
        )
        assert sltp.bot_exit_blocked_for_pair("ETH/USDT") is True
        assert sltp.bot_exit_blocked_for_pair("SOL/USDT") is False


def test_format_status_not_armed(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "armed.json")
        monkeypatch.setattr(config, "EXCHANGE_SLTP_STATE_PATH", path)
        msg = sltp.format_sltp_status_message()
        assert "OFF" in msg


def test_dashboard_block_disarm(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "armed.json")
        monkeypatch.setattr(config, "EXCHANGE_SLTP_STATE_PATH", path)
        block = sltp.dashboard_exchange_sltp_block()
        assert block["armed"] is False
        assert block["label"] == "DISARM"


def test_auto_disarm_on_startup(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "armed.json")
        monkeypatch.setattr(config, "EXCHANGE_SLTP_ENABLED", True)
        monkeypatch.setattr(config, "EXCHANGE_SLTP_DISARM_ON_STARTUP", True)
        monkeypatch.setattr(config, "EXCHANGE_SLTP_STATE_PATH", path)
        monkeypatch.setattr(sltp, "_STATE_PATH", path)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "armed": True,
                    "source": "shutdown",
                    "pairs": {"ETH/USDT": {"order_ids": ["1"], "sl": 1.0, "tp": 2.0}},
                },
                fh,
            )
        monkeypatch.setattr(sltp, "disarm_exchange_sltp", lambda **kw: {"ok": True, "disarmed": 1})
        out = sltp.maybe_disarm_exchange_sltp_on_startup()
        assert out.get("disarmed") == 1


def test_auto_disarm_skipped_when_not_armed(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "armed.json")
        monkeypatch.setattr(config, "EXCHANGE_SLTP_ENABLED", True)
        monkeypatch.setattr(config, "EXCHANGE_SLTP_DISARM_ON_STARTUP", True)
        monkeypatch.setattr(config, "EXCHANGE_SLTP_STATE_PATH", path)
        monkeypatch.setattr(sltp, "_STATE_PATH", path)
        monkeypatch.setattr(sltp, "_sweep_spot_protective_sell_orders", lambda ex: [])
        monkeypatch.setattr(
            "data.get_live_exchange_bybit", lambda: object(), raising=False
        )
        out = sltp.maybe_disarm_exchange_sltp_on_startup()
        assert out.get("skipped") is True
        assert out.get("reason") == "not_armed"


def test_release_locked_balance_skips_when_free_matches_total(monkeypatch) -> None:
    class _Ex:
        def fetch_balance(self):
            return {"free": {"OPN": 605.93}, "used": {"OPN": 0}, "total": {"OPN": 605.93}}

    monkeypatch.setattr(config, "LIVE_EXIT_UNLOCK_LOCKED_BALANCE", True)
    out = sltp.release_locked_balance_for_exit(
        "OPN/USDT", internal_qty=605.93, ex=_Ex()
    )
    assert out.get("unlocked") is False
    assert out.get("reason") == "not_locked"


def test_release_locked_balance_unlocks_opn_pattern(monkeypatch) -> None:
    calls = {"disarm": 0, "sweep": 0, "n_bal": 0}

    class _Ex:
        def fetch_balance(self):
            calls["n_bal"] += 1
            if calls["n_bal"] == 1:
                return {"free": {"OPN": 0.029}, "used": {"OPN": 605.9}, "total": {"OPN": 605.93}}
            return {"free": {"OPN": 605.93}, "used": {"OPN": 0}, "total": {"OPN": 605.93}}

    monkeypatch.setattr(config, "LIVE_EXIT_UNLOCK_LOCKED_BALANCE", True)
    monkeypatch.setattr(config, "LIVE_EXIT_UNLOCK_SETTLE_S", 0)
    monkeypatch.setattr(
        sltp,
        "disarm_exchange_sltp",
        lambda **kw: calls.__setitem__("disarm", calls["disarm"] + 1),
    )
    monkeypatch.setattr(
        sltp,
        "sweep_protective_orders_for_pair",
        lambda ex, pair: calls.__setitem__("sweep", calls["sweep"] + 1) or ["oid1"],
    )
    monkeypatch.setattr(
        "core.exchange.bybit_market_meta.precision_fields",
        lambda _m: {"min_amount": 0.1},
        raising=False,
    )
    monkeypatch.setattr(
        "core.exchange.bybit_market_meta.market_for_pair",
        lambda ex, pair: {},
        raising=False,
    )

    out = sltp.release_locked_balance_for_exit("OPN/USDT", internal_qty=605.93, ex=_Ex())
    assert calls["disarm"] == 1
    assert calls["sweep"] == 1
    assert out.get("unlocked") is True
    assert abs(float(out.get("free") or 0) - 605.93) < 1e-6


def test_sweep_spot_protective_sell_orders(monkeypatch):
    class _Ex:
        def private_get_v5_order_realtime(self, _params):
            return {
                "result": {
                    "list": [
                        {
                            "side": "Sell",
                            "orderStatus": "New",
                            "stopOrderType": "tpslOrder",
                            "symbol": "IOUSDT",
                            "orderId": "oid1",
                        },
                        {
                            "side": "Buy",
                            "orderStatus": "New",
                            "stopOrderType": "tpslOrder",
                            "symbol": "IOUSDT",
                            "orderId": "oid2",
                        },
                    ]
                }
            }

        def private_post_v5_order_cancel_all(self, body):
            assert body.get("orderFilter") == "tpslOrder"
            return {"result": {"list": [{"orderId": "oid1"}]}}

        def cancel_order(self, oid, pair, params=None, **kwargs):
            raise AssertionError("should use cancel-all first")

        def fetch_open_orders(self):
            return []

    cancelled = sltp._sweep_spot_protective_sell_orders(_Ex())
    assert cancelled == ["oid1"]


def test_bybit_symbol_to_pair():
    assert sltp._bybit_symbol_to_pair("SEIUSDT") == "SEI/USDT"
    assert sltp._bybit_symbol_to_pair("BTCUSDT") == "BTC/USDT"
