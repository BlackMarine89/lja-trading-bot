"""
Binance spot wallet helpers — earn-token filtering, equity alignment.

Separated from position_recovery so data.py / executors can import without
pulling the full recovery stack.
"""

from __future__ import annotations

import config


def is_binance_simple_earn_asset(asset: str, *, prefix: str | None = None) -> bool:
    """
    True for Binance Simple Earn flexible balances (e.g. LDUSDT, LDBTC).

    Must NOT match spot tickers whose symbol merely starts with "LD" (e.g. LDO).
    Earn tokens use prefix + base asset (at least 3 chars after the prefix).
    """
    au = str(asset or "").upper().strip()
    if not au:
        return False
    pfx = str(prefix or getattr(config, "BINANCE_EARN_TOKEN_PREFIX", "LD") or "LD").upper()
    if not pfx or not au.startswith(pfx):
        return False
    return len(au) > len(pfx) + 2


def is_ignored_wallet_asset(asset: str) -> bool:
    """
    Skip wallet recon / MTM for non-spot Binance balances.

    Returns False on non-Binance exchanges (Bybit has no LD* earn layer).
    """
    au = str(asset or "").upper().strip()
    if not au:
        return True
    import os as _os                                             # 19 Okt 2026: aset bawaan akun DEMO (mis. 1 BTC, 1 ETH) bukan posisi bot -> diabaikan
    if au in {x.strip().upper() for x in _os.environ.get("WALLET_ABAIKAN_ASET", "").split(",") if x.strip()}:
        return True
    if str(getattr(config, "EXCHANGE", "") or "").lower() != "binance":
        return False
    raw = str(getattr(config, "BINANCE_IGNORE_WALLET_ASSETS", "LDUSDT") or "")
    ignore_set = {x.strip().upper() for x in raw.split(",") if x.strip()}
    if au in ignore_set:
        return True
    return is_binance_simple_earn_asset(au)
