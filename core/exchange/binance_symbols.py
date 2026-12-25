"""CCXT pair ↔ Binance REST/WS symbol helpers."""

from __future__ import annotations


def pair_to_binance_symbol(pair: str) -> str:
    ps = str(pair or "").strip().upper()
    if "/" in ps:
        base, quote = ps.split("/", 1)
        return f"{base}{quote}"
    return ps.replace("/", "")


def binance_symbol_to_pair(symbol: str) -> str:
    sym = str(symbol or "").strip().upper()
    if not sym:
        return ""
    if sym.endswith("USDT"):
        return f"{sym[:-4]}/USDT"
    if sym.endswith("USDC"):
        return f"{sym[:-4]}/USDC"
    if sym.endswith("BUSD"):
        return f"{sym[:-4]}/BUSD"
    if sym.endswith("FDUSD"):
        return f"{sym[:-5]}/FDUSD"
    return sym
