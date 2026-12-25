"""
Centralized canonical sector registry for Capital Flow Intelligence.
"""

from __future__ import annotations

from typing import Any

CANONICAL_SECTORS = (
    "AI",
    "MEME",
    "LAYER1",
    "LAYER2",
    "DEFI",
    "RWA",
    "GAMING",
    "INFRASTRUCTURE",
    "DEX",
    "PAYMENTS",
    "PRIVACY",
    "STORAGE",
    "ORACLE",
    "SOCIAL",
    "OTHER",
)

# Extendable registry: sector -> base symbols
SECTOR_ASSETS: dict[str, tuple[str, ...]] = {
    "AI": ("FET", "RENDER", "RNDR", "TAO", "AKT", "AIOZ", "ARC", "WLD", "ARKM", "AGIX", "OCEAN", "GRASS"),
    "MEME": ("DOGE", "SHIB", "PEPE", "BONK", "WIF", "FLOKI", "MEME", "TRUMP", "PENGU", "BRETT"),
    "LAYER1": ("BTC", "ETH", "SOL", "AVAX", "SUI", "ATOM", "NEAR", "APT", "SEI", "INJ", "DOT", "ADA", "TON", "HBAR"),
    "LAYER2": ("ARB", "OP", "STRK", "ZK", "POL", "MATIC", "IMX", "MANTA", "METIS", "BLAST"),
    "DEFI": ("AAVE", "UNI", "CRV", "MKR", "COMP", "LINK", "SNX", "LDO", "PENDLE", "GMX", "DYDX", "JUP"),
    "RWA": ("ONDO", "POLYX", "XDC", "CFG", "TRU", "PROVE", "OM", "PAXG"),
    "GAMING": ("IMX", "GALA", "BEAM", "AXS", "SAND", "MANA", "PIXEL", "PORTAL", "RONIN"),
    "INFRASTRUCTURE": ("LINK", "FIL", "THETA", "GRT", "AR", "STORJ", "ANKR", "LPT", "PYTH", "TNSR", "AXL"),
    "DEX": ("JUP", "RAY", "DYDX", "ORCA", "CAKE", "SUSHI", "1INCH"),
    "PAYMENTS": ("XRP", "XLM", "HBAR", "LTC", "BCH", "TRX"),
    "PRIVACY": ("ZEC", "XMR", "SC", "ROSE", "DASH"),
    "STORAGE": ("FIL", "AR", "STORJ", "BTT"),
    "ORACLE": ("LINK", "PYTH", "BAND", "API3", "UMA", "TRB"),
    "SOCIAL": ("CHZ", "MASK", "GMT", "FRIEND"),
}

# Map legacy sector_map names → canonical
LEGACY_SECTOR_MAP: dict[str, str] = {
    "L1": "LAYER1",
    "L2": "LAYER2",
    "INFRA": "INFRASTRUCTURE",
    "REAL_WORLD_ASSETS": "RWA",
    "RWA": "RWA",
    "AI_AGENTS": "AI",
    "COMPUTE": "AI",
    "DATA": "INFRASTRUCTURE",
    "DEPIN": "INFRASTRUCTURE",
    "DERIVATIVES": "DEFI",
    "LIQUID_STAKING": "DEFI",
    "STAKING": "LAYER1",
    "MODULAR": "LAYER2",
    "BRIDGE": "INFRASTRUCTURE",
    "MARKETPLACE": "GAMING",
    "ECOSYSTEM": "LAYER1",
    "EXCHANGE": "INFRASTRUCTURE",
    "STORE_OF_VALUE": "LAYER1",
    "LAUNCHPAD": "DEFI",
    "GOVERNANCE": "DEFI",
    "OTHER": "OTHER",
}

_ASSET_TO_SECTOR: dict[str, str] = {}
for _sec, _bases in SECTOR_ASSETS.items():
    for _b in _bases:
        _ASSET_TO_SECTOR.setdefault(_b.upper(), _sec)


def base_symbol(pair: str) -> str:
    return str(pair or "").split("/")[0].strip().upper()


def canonicalize_sector(sector: str) -> str:
    s = str(sector or "OTHER").strip().upper()
    return LEGACY_SECTOR_MAP.get(s, s if s in CANONICAL_SECTORS else "OTHER")


def resolve_registry_sector(pair: str) -> str | None:
    base = base_symbol(pair)
    return _ASSET_TO_SECTOR.get(base)


def register_asset(sector: str, base: str) -> None:
    """Dynamically extend registry."""
    sec = canonicalize_sector(sector)
    if sec == "OTHER":
        return
    base_u = str(base or "").strip().upper()
    if not base_u:
        return
    cur = list(SECTOR_ASSETS.get(sec, ()))
    if base_u not in cur:
        cur.append(base_u)
        SECTOR_ASSETS[sec] = tuple(cur)
        _ASSET_TO_SECTOR[base_u] = sec


def all_registered_assets() -> dict[str, str]:
    return dict(_ASSET_TO_SECTOR)
