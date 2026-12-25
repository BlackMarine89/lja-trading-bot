"""Monitor price sanity rejects cross-exchange ghost ticks."""

from types import SimpleNamespace

import config
from core.exchange.monitor_price import resolve_monitor_price, validate_monitor_price


def test_rejects_impossible_jump_vs_entry(monkeypatch):
    monkeypatch.setattr(config, "MONITOR_PRICE_SANITY_ENABLED", True)
    monkeypatch.setattr(config, "MONITOR_PRICE_MAX_JUMP_FRAC", 0.25)
    import core.exchange.monitor_price as _mp
    monkeypatch.setattr(_mp, "_harga_bursa_eksekusi", lambda pair: 0.0)   # bursa eksekusi tak terjangkau (tes tanpa jaringan)

    pos = SimpleNamespace(entry_price=1.7792, last_good_mark=1.7792)
    snap = {"last": 0.743, "bid": 0.743}

    px = resolve_monitor_price("LIT/USDT", snap, pos)
    assert px == 1.7792
    assert int(getattr(pos, "monitor_price_reject_count", 0) or 0) >= 1


def test_accepts_normal_tick(monkeypatch):
    monkeypatch.setattr(config, "MONITOR_PRICE_SANITY_ENABLED", True)
    pos = SimpleNamespace(entry_price=1.7792, last_good_mark=1.7792)
    accepted, rejected, _ = validate_monitor_price("LIT/USDT", 1.785, pos)
    assert rejected is False
    assert accepted == 1.785
