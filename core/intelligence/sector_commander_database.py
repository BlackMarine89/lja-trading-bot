"""
Sector Commander V1 — dynamic sector membership database.

Canonical commander sectors (display) map from capital-flow / sector_map names.
"""

from __future__ import annotations

from typing import Any

# Commander taxonomy (user-facing)
COMMANDER_SECTORS: tuple[str, ...] = (
    "AI",
    "Gaming",
    "DeFi",
    "RWA",
    "Layer1",
    "Layer2",
    "Exchange",
    "Infrastructure",
    "Oracle",
    "Storage",
    "Privacy",
    "Payments",
    "Restaking",
    "Meme",
    "SocialFi",
    "Real Yield",
    "NFT",
    "Data",
    "Cross Chain",
    "Prediction Markets",
    "Unknown",
)

# Map internal/canonical sector names → commander display sector
_CANONICAL_TO_COMMANDER: dict[str, str] = {
    "AI": "AI",
    "AI_AGENTS": "AI",
    "COMPUTE": "AI",
    "GAMING": "Gaming",
    "DEFI": "DeFi",
    "DERIVATIVES": "DeFi",
    "LIQUID_STAKING": "Restaking",
    "STAKING": "Restaking",
    "RWA": "RWA",
    "REAL_WORLD_ASSETS": "RWA",
    "L1": "Layer1",
    "LAYER1": "Layer1",
    "STORE_OF_VALUE": "Layer1",
    "ECOSYSTEM": "Layer1",
    "L2": "Layer2",
    "LAYER2": "Layer2",
    "MODULAR": "Layer2",
    "EXCHANGE": "Exchange",
    "DEX": "Exchange",
    "INFRA": "Infrastructure",
    "INFRASTRUCTURE": "Infrastructure",
    "DEPIN": "Infrastructure",
    "BRIDGE": "Cross Chain",
    "ORACLE": "Oracle",
    "STORAGE": "Storage",
    "PRIVACY": "Privacy",
    "PAYMENTS": "Payments",
    "MEME": "Meme",
    "SOCIAL": "SocialFi",
    "DATA": "Data",
    "MARKETPLACE": "NFT",
    "LAUNCHPAD": "Real Yield",
    "GOVERNANCE": "DeFi",
    "OTHER": "Unknown",
}

# Known membership (extendable at runtime via register_commander_asset)
SECTOR_MEMBERS: dict[str, tuple[str, ...]] = {
    "AI": ("TAO", "RENDER", "RNDR", "AKT", "FET", "AGIX", "OCEAN", "WLD", "ARKM", "GRASS"),
    "RWA": ("ONDO", "CFG", "OM", "MPL", "POLYX", "TRU", "PROVE"),
    "Layer1": ("SUI", "SEI", "APT", "ATOM", "AVAX", "SOL", "NEAR", "INJ", "DOT", "ADA"),
    "Layer2": ("ARB", "OP", "STRK", "ZK", "POL", "IMX", "MANTA", "METIS"),
    "Gaming": ("IMX", "GALA", "AXS", "SAND", "MANA", "PIXEL", "PORTAL", "RONIN"),
    "DeFi": ("AAVE", "UNI", "CRV", "MKR", "PENDLE", "GMX", "JUP", "LDO"),
    "Meme": ("DOGE", "PEPE", "BONK", "WIF", "FLOKI", "SHIB", "PENGU"),
    "Infrastructure": ("LINK", "FIL", "GRT", "AR", "PYTH", "TNSR", "AXL", "ANKR"),
    "Oracle": ("LINK", "PYTH", "BAND", "API3", "UMA", "TRB"),
    "Storage": ("FIL", "AR", "STORJ", "BTT"),
    "Privacy": ("ZEC", "XMR", "ROSE", "DASH"),
    "Payments": ("XRP", "XLM", "TRX", "LTC"),
    "Exchange": ("BNB", "OKB", "CAKE", "RAY"),
    "Restaking": ("EIGEN", "ETHFI", "REZ", "PENDLE"),
    "SocialFi": ("CHZ", "MASK", "GMT"),
    "Data": ("GRT", "NMR", "OCEAN"),
    "Cross Chain": ("AXL", "W", "ZRO", "STG"),
    "NFT": ("BLUR", "LOOKS", "APE"),
    "Real Yield": ("PENDLE", "GMX", "GNS"),
    "Prediction Markets": ("UMA", "POLY", "REP"),
}

_ASSET_INDEX: dict[str, str] = {}
for _sec, _bases in SECTOR_MEMBERS.items():
    for _b in _bases:
        _ASSET_INDEX.setdefault(_b.upper(), _sec)


def base_symbol(pair: str) -> str:
    return str(pair or "").split("/")[0].strip().upper()


def to_commander_sector(sector: str) -> str:
    s = str(sector or "OTHER").strip().upper()
    if s in _CANONICAL_TO_COMMANDER:
        return _CANONICAL_TO_COMMANDER[s]
    # Title-case keys in COMMANDER_SECTORS
    for cs in COMMANDER_SECTORS:
        if cs.upper().replace(" ", "_") == s.replace(" ", "_"):
            return cs
    return "Unknown"


def resolve_commander_sector(pair: str, *, fallback_sector: str = "") -> str:
    base = base_symbol(pair)
    if base in _ASSET_INDEX:
        return _ASSET_INDEX[base]
    if fallback_sector:
        return to_commander_sector(fallback_sector)
    try:
        from core.capital_flow.sector_classifier import classify_asset

        cls = classify_asset(pair)
        return to_commander_sector(str(cls.get("sector") or "OTHER"))
    except Exception:
        pass
    try:
        from core.sector_map import resolve_sector

        return to_commander_sector(resolve_sector(pair))
    except Exception:
        return "Unknown"


def register_commander_asset(sector: str, base: str) -> None:
    """Dynamically extend sector membership."""
    sec = to_commander_sector(sector)
    if sec == "Unknown":
        return
    base_u = base_symbol(base)
    if not base_u:
        return
    cur = list(SECTOR_MEMBERS.get(sec, ()))
    if base_u not in cur:
        cur.append(base_u)
        SECTOR_MEMBERS[sec] = tuple(cur)
        _ASSET_INDEX[base_u] = sec


def sector_members(sector: str) -> tuple[str, ...]:
    sec = to_commander_sector(sector)
    return SECTOR_MEMBERS.get(sec, ())


def all_membership() -> dict[str, list[str]]:
    return {k: list(v) for k, v in SECTOR_MEMBERS.items()}
