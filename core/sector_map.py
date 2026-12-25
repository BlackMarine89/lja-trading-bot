"""
Coin → sector mapping for Sector Rotation Intelligence (Phase 2.5).

Manual map + dynamic classifier (keyword / metadata fallback).
Unknown symbols resolve to OTHER with low confidence.
"""

from __future__ import annotations

SECTORS = (
    "L1",
    "L2",
    "AI",
    "AI_AGENTS",
    "DEFI",
    "REAL_WORLD_ASSETS",
    "RWA",
    "MEME",
    "GAMING",
    "INFRA",
    "EXCHANGE",
    "STORE_OF_VALUE",
    "DEPIN",
    "ORACLE",
    "DATA",
    "SOCIAL",
    "PRIVACY",
    "STAKING",
    "DERIVATIVES",
    "PAYMENTS",
    "LAUNCHPAD",
    "GOVERNANCE",
    "MODULAR",
    "STORAGE",
    "COMPUTE",
    "BRIDGE",
    "LIQUID_STAKING",
    "MARKETPLACE",
    "ECOSYSTEM",
    "OTHER",
)

# Sectors eligible for strength ranking / capital rotation (OTHER excluded)
RANKING_SECTORS = tuple(s for s in SECTORS if s != "OTHER")

SECTOR_MAP: dict[str, str] = {}

_L1 = (
    "ETH", "SOL", "AVAX", "SUI", "NEAR", "APT", "ATOM", "TIA", "SEI", "INJ", "DOT", "ADA",
    "TON", "HBAR", "ICP", "ALGO", "XTZ", "EGLD", "FLOW", "KAS", "TRX", "XRP", "LTC", "BCH",
    "ETC", "FIL", "STX", "MINA", "MANTRA", "XLM", "S", "HYPE", "MON", "FLR", "KAS", "XDC",
    "ZETA", "IP", "CORE", "CFX", "ONE", "VET", "THETA", "EOS", "IOTA", "ZIL", "QTUM",
)
_L2 = (
    "ARB", "OP", "POL", "MATIC", "STRK", "MANTA", "METIS", "ZK", "IMX", "LRC", "SKL", "CELO",
    "BOBA", "ALT", "BLAST", "MODE", "ZETA", "MNT", "LINEA", "SCROLL", "MANTLE",
)
_AI = ("FET", "RENDER", "RNDR", "TAO", "WLD", "ARKM", "AGIX", "OCEAN", "AI", "AIOZ", "GRASS")
_AI_AGENTS = ("VIRTUAL", "AIXBT", "ZKP", "COOKIE", "SWARMS", "GRIFFAIN", "ARC", "AI16Z")
_DEFI = (
    "LINK", "UNI", "AAVE", "CRV", "MKR", "SNX", "COMP", "LDO", "PENDLE", "GMX", "DYDX", "1INCH",
    "CAKE", "SUSHI", "RUNE", "BAND", "API3", "UMA", "ENS", "MORPHO", "EIGEN", "ETHFI", "JUP",
    "JTO", "ORCA", "RAY", "SUN", "ENA", "BEL", "KMNO", "LDO", "CVX", "FXS", "RDNT", "AERO",
    "ASTER", "DRIFT", "FLUID", "LISTA", "REZ", "MORPHO", "EUL", "CAKE",
)
_GAMING = (
    "AXS", "SAND", "MANA", "GALA", "ENJ", "IMX", "PIXEL", "PORTAL", "RONIN", "BEAM", "PRIME",
    "ILV", "YGG", "GMT", "APE", "CHZ", "BIGTIME", "NOT", "SUPER", "MAGIC", "PIXEL", "GUN",
)
_RWA = ("ONDO", "CFG", "TRU", "POLYX", "PAXG", "XAUT", "OM", "PROVE", "MPL", "CPOOL")
_REAL_WORLD_ASSETS = ("ONDO", "CFG", "PROVE", "OM", "POLYX", "PAXG", "XAUT", "TRU", "MPL")
_INFRA = (
    "GRT", "THETA", "AR", "STORJ", "ANKR", "LPT", "HNT", "W", "ZRO", "PYTH", "TNSR", "WORMHOLE",
    "AXL", "ROSE", "DYM", "SAGA", "WCT", "TAC", "SQD", "NTRN", "ZIG", "CTC", "SIGN",
)
_EXCHANGE = ("BNB", "OKB", "CRO", "KCS", "GT", "HT", "LEO", "BGB")
_STORE_OF_VALUE = ("BTC", "PAXG", "XAUT")
_MEME_FALLBACK = (
    "DOGE", "PEPE", "WIF", "SHIB", "FLOKI", "BONK", "MEME", "BRETT", "POPCAT", "NEIRO", "TURBO",
    "MOG", "BABYDOGE", "LUNC", "PENGU", "TRUMP", "FARTCOIN", "ORDI", "HMSTR", "PUMP", "BABY",
    "BANANAS31", "DOOD", "DEGEN", "RATS", "BRETT", "MOG", "TURBO", "NEIRO", "ACT", "PNUT",
)
_DEPIN = ("HNT", "IO", "GRASS", "ROAM", "HEI", "MOBILE", "IOTX", "AKT", "LPT", "HONEY")
_ORACLE = ("LINK", "BAND", "API3", "UMA", "PYTH", "TRB", "DIA", "API3", "UMA")
_DATA = ("GRT", "NMR", "PROVE", "SQD", "NTRN", "INDEX", "LIT")
_SOCIAL = ("CHZ", "GMT", "MASK", "RARE", "DESO")
_PRIVACY = ("ROSE", "ZEC", "XMR", "SC", "SECRET", "DUSK", "KEEP")
_STAKING = ("RPL", "SSV", "ANKR", "SD")
_DERIVATIVES = ("DYDX", "GMX", "GNS", "SNX", "PERP", "KWENTA")
_PAYMENTS = ("XRP", "XLM", "LTC", "BCH", "TRX", "XDC", "CELO")
_LAUNCHPAD = ("DAO", "LAUNCH", "SALE", "BOND")
_GOVERNANCE = ("UNI", "AAVE", "MKR", "COMP", "ENS")
_MODULAR = ("TIA", "DYM", "SAGA", "ALT", "AVAIL", "EIGEN", "MANTA")
_STORAGE = ("AR", "FIL", "STORJ", "BTT", "SC", "ARWEAVE")
_COMPUTE = ("RENDER", "RNDR", "AKT", "IO", "GPU", "NVIDIA")
_BRIDGE = ("ZRO", "W", "AXL", "STG", "HOP", "ACX", "WORMHOLE")
_LIQUID_STAKING = ("LDO", "ETHFI", "EIGEN", "RPL", "SSV", "STETH", "RETH", "CBETH")
_MARKETPLACE = ("BLUR", "LOOKS", "MAGIC", "X2Y2")
_ECOSYSTEM = (
    "WLFI", "MNT", "MON", "HYPE", "METIS", "S", "H", "HOODX", "NVDAX", "CRCLX", "SPK",
    "BILL", "BR", "EAT", "ESE", "FIGHT", "GAIB", "GRAM", "TA", "VVV", "AVL", "AGI", "BABY1",
    "PUFFER", "KERNEL", "MITO", "MIRA", "MEGA", "OPEN", "PARTI", "RED", "ROBO", "SAGA",
)

_TUPLES: list[tuple[tuple[str, ...], str]] = [
    (_L1, "L1"),
    (_L2, "L2"),
    (_AI, "AI"),
    (_AI_AGENTS, "AI_AGENTS"),
    (_DEFI, "DEFI"),
    (_GAMING, "GAMING"),
    (_RWA, "RWA"),
    (_REAL_WORLD_ASSETS, "REAL_WORLD_ASSETS"),
    (_INFRA, "INFRA"),
    (_EXCHANGE, "EXCHANGE"),
    (_STORE_OF_VALUE, "STORE_OF_VALUE"),
    (_MEME_FALLBACK, "MEME"),
    (_DEPIN, "DEPIN"),
    (_ORACLE, "ORACLE"),
    (_DATA, "DATA"),
    (_SOCIAL, "SOCIAL"),
    (_PRIVACY, "PRIVACY"),
    (_STAKING, "STAKING"),
    (_DERIVATIVES, "DERIVATIVES"),
    (_PAYMENTS, "PAYMENTS"),
    (_LAUNCHPAD, "LAUNCHPAD"),
    (_GOVERNANCE, "GOVERNANCE"),
    (_MODULAR, "MODULAR"),
    (_STORAGE, "STORAGE"),
    (_COMPUTE, "COMPUTE"),
    (_BRIDGE, "BRIDGE"),
    (_LIQUID_STAKING, "LIQUID_STAKING"),
    (_MARKETPLACE, "MARKETPLACE"),
    (_ECOSYSTEM, "ECOSYSTEM"),
]

for syms, sec in _TUPLES:
    for sym in syms:
        SECTOR_MAP[sym] = sec

SECTOR_MAP.update(
    {
        "BTC": "STORE_OF_VALUE",
        "ETH": "L1",
        "SOL": "L1",
        "ONDO": "REAL_WORLD_ASSETS",
        "RENDER": "COMPUTE",
        "FET": "AI",
        "TAO": "AI",
        "DOGE": "MEME",
        "UNI": "DEFI",
        "AAVE": "DEFI",
        "LINK": "ORACLE",
        "PYTH": "ORACLE",
        "WLD": "AI",
        "VIRTUAL": "AI_AGENTS",
        "AIXBT": "AI_AGENTS",
        "WLFI": "ECOSYSTEM",
        "PROVE": "DATA",
        "ASTER": "DEFI",
        "HYPE": "L1",
        "S": "L1",
        "MNT": "L2",
        "EIGEN": "LIQUID_STAKING",
        "ETHFI": "LIQUID_STAKING",
        "LDO": "LIQUID_STAKING",
        "ZRO": "BRIDGE",
        "W": "BRIDGE",
        "AXL": "BRIDGE",
        "AR": "STORAGE",
        "FIL": "STORAGE",
        "GRT": "DATA",
        "CHZ": "SOCIAL",
        "TRX": "PAYMENTS",
        "BNB": "EXCHANGE",
        # Phase 2.5 — active scan universe coverage
        "2Z": "ECOSYSTEM",
        "A": "L1",
        "ACH": "PAYMENTS",
        "AEVO": "DERIVATIVES",
        "AGLD": "GAMING",
        "AVA": "PAYMENTS",
        "AVNT": "ECOSYSTEM",
        "BAT": "PAYMENTS",
        "BICO": "SOCIAL",
        "BMT": "ECOSYSTEM",
        "BOME": "MEME",
        "BREV": "ECOSYSTEM",
        "CATI": "GAMING",
        "CGPT": "AI",
        "CHIP": "AI_AGENTS",
        "CITY": "SOCIAL",
        "CYBER": "SOCIAL",
        "DOGS": "MEME",
        "DOLO": "DEFI",
        "ENSO": "ECOSYSTEM",
        "ERA": "MODULAR",
        "F": "DERIVATIVES",
        "FF": "ECOSYSTEM",
        "FIDA": "INFRA",
        "FOGO": "MEME",
        "FRAX": "DEFI",
        "FTT": "EXCHANGE",
    }
)


def base_symbol(pair: str) -> str:
    p = str(pair or "").upper().strip()
    if "/" in p:
        return p.split("/", 1)[0]
    for suf in ("USDT", "USDC", "IDR", "BUSD"):
        if p.endswith(suf) and len(p) > len(suf):
            return p[: -len(suf)]
    return p


def meme_bases() -> frozenset[str]:
    extra: set[str] = set(_MEME_FALLBACK)
    try:
        import config

        cfg = getattr(config, "MEME_COIN_BASES", ()) or ()
        extra.update(str(x).upper() for x in cfg)
    except Exception:
        pass
    return frozenset(extra)


def resolve_sector(pair: str) -> str:
    """Primary sector resolver — dynamic classifier with safe fallback."""
    try:
        from core.dynamic_sector_classifier import classify_pair

        return classify_pair(pair).sector
    except Exception:
        base = base_symbol(pair)
        if not base:
            return "OTHER"
        if base in meme_bases():
            return "MEME"
        return SECTOR_MAP.get(base, "OTHER")


def classify_sector(pair: str) -> str:
    return resolve_sector(pair)


def classify_sector_detail(pair: str) -> dict:
    """Sector + confidence + source for logging."""
    try:
        from core.dynamic_sector_classifier import classify_pair

        return classify_pair(pair).to_dict()
    except Exception:
        return {"sector": "OTHER", "sector_confidence": 0.0, "source": "failure"}


def resolve_sector_legacy(pair: str) -> str:
    """Manual map only (pre Phase 2.5) — for audit before/after."""
    try:
        from core.dynamic_sector_classifier import classify_pair_legacy_manual_only

        return classify_pair_legacy_manual_only(pair).sector
    except Exception:
        base = base_symbol(pair)
        if not base:
            return "OTHER"
        if base in meme_bases():
            return "MEME"
        return SECTOR_MAP.get(base, "OTHER")
