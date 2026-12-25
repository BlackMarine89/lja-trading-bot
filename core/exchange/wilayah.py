"""Wilayah akun Bybit: satu-satunya tempat alamat server Bybit ditentukan.

BYBIT_WILAYAH=global (bawaan) -> api.bybit.com / stream.bybit.com
BYBIT_WILAYAH=indonesia       -> api.bybit.id  / stream.bybit.id   (akun yang didaftarkan di www.bybit.id)

Kunci API, saldo, dan daftar koin kedua wilayah terpisah, jadi order DAN data pasar harus memakai alamat yang sama.
Sumber alamat: https://bybit-exchange.github.io/docs/v5/guide dan .../v5/ws/connect.
Nilai yang tidak dikenal ditolak, tidak diam-diam dianggap global. Akun demo hanya ada di server global.
"""
from __future__ import annotations

import os

_HOST = {"global": "bybit.com", "indonesia": "bybit.id"}


def wilayah() -> str:
    w = os.environ.get("BYBIT_WILAYAH", "").strip().lower() or "global"
    if w not in _HOST:
        raise ValueError(f"BYBIT_WILAYAH={w!r} tidak dikenal (pilihan: {', '.join(_HOST)})")
    if w != "global" and os.environ.get("BYBIT_DEMO", "0").strip().lower() in ("1", "true", "on", "yes"):
        raise ValueError("Akun demo hanya tersedia di Bybit Global. Untuk Bybit Indonesia pakai BYBIT_DEMO=0 dan mode simulasi.")
    return w


def host() -> str:
    return _HOST[wilayah()]


def rest(path: str = "") -> str:
    """URL REST publik/privat, mis. rest('/v5/market/time')."""
    return f"https://api.{host()}{path}"


def ws(path: str) -> str:
    """URL websocket, mis. ws('/v5/private')."""
    return f"wss://stream.{host()}{path}"


def opsi_ccxt(opsi: dict | None = None) -> dict:
    """Opsi untuk ccxt.bybit(...) dengan alamat server sesuai wilayah."""
    return {**(opsi or {}), "hostname": host()}
