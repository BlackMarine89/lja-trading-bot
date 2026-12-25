"""
News classification — category, impact, sentiment, sector mapping.
"""

from __future__ import annotations

import re
import time
from typing import Any

CATEGORIES = frozenset(
    {"MACRO", "ETF", "REGULATION", "EXCHANGE", "SECURITY", "SECTOR", "PROJECT", "NARRATIVE"}
)
IMPACTS = frozenset({"LOW", "MEDIUM", "HIGH", "CRITICAL"})
SENTIMENTS = frozenset({"BULLISH", "BEARISH", "NEUTRAL"})

# Display sector names (mapped from internal sector_map where applicable)
SECTOR_ALIASES = {
    "L1": "LAYER1",
    "L2": "LAYER2",
    "INFRA": "INFRASTRUCTURE",
    "REAL_WORLD_ASSETS": "RWA",
    "RWA": "RWA",
    "DEX": "DEX",
    "AI": "AI",
    "AI_AGENTS": "AI",
    "DEFI": "DEFI",
    "MEME": "MEME",
    "GAMING": "GAMING",
    "PAYMENTS": "PAYMENTS",
    "EXCHANGE": "EXCHANGE",
    "STAKING": "LAYER1",
    "MODULAR": "LAYER2",
    "BRIDGE": "INFRASTRUCTURE",
}

_SECTOR_KEYWORDS: dict[str, tuple[str, ...]] = {
    "AI": (
        "openai", "artificial intelligence", " ai ", "machine learning", "render network",
        "gpu", "compute", "agent", "inference", "nvidia",
    ),
    "LAYER1": (
        "solana", "ethereum", "bitcoin", " layer 1", "layer-1", "l1 ", "staking",
        "proof of stake", "mainnet", "validator",
    ),
    "LAYER2": ("layer 2", "layer-2", "l2 ", "rollup", "arbitrum", "optimism", "zk"),
    "DEFI": ("defi", "dex", "lending", "yield", "liquidity pool", "aave", "uniswap"),
    "RWA": ("rwa", "real world asset", "tokenization", "tokenized", "treasury bill", "ondo"),
    "MEME": ("meme coin", "memecoin", "doge", "pepe", "shib", "meme sector"),
    "GAMING": ("gamefi", "gaming", "play to earn", "metaverse", "nft game"),
    "INFRASTRUCTURE": ("infrastructure", "oracle", "bridge", "interop", "data availability"),
    "DEX": ("dex volume", "decentralized exchange", "swap volume"),
    "PAYMENTS": ("payment", "remittance", "stablecoin payment", "cross-border"),
    "EXCHANGE": ("binance", "coinbase", "bybit", "exchange listing", "delist"),
}

_MACRO_KW = (
    "fomc", "federal reserve", "fed ", "cpi", "ppi", "nfp", "nonfarm", "gdp",
    "interest rate", "rate decision", "powell", "inflation", "jobs report", "bls", "bea",
)
_ETF_KW = ("etf", "inflow", "outflow", "blackrock", "fidelity", "grayscale", "spot bitcoin etf")
_REG_KW = ("sec ", "regulation", "regulatory", "lawsuit", "compliance", "ban", "legal")
_EXCHANGE_KW = ("exchange", "listing", "delist", "withdrawal", "deposit", "netflow", "inflow to exchange")
_SECURITY_KW = ("hack", "exploit", "breach", "stolen", "vulnerability", "attack")
_BULL_KW = (
    "surge", "rally", "inflow", "bullish", "record high", "approval", "adoption",
    "breakout", "expansion", "strength", "boost", "upgrade",
)
_BEAR_KW = (
    "crash", "plunge", "outflow", "bearish", "selloff", "liquidation", "ban", "hack",
    "weakness", "decline", "fear", "risk-off", "tightening", "hike",
)
_CRITICAL_KW = ("fomc", "rate decision", "cpi report", "nfp", "emergency", "halt trading", "black swan")
_HIGH_KW = ("etf", "liquidation", "regulation", "fed", "inflation", "jobs report", "sec ")


def _norm_text(item: dict[str, Any]) -> str:
    return " ".join(
        str(item.get(k) or "") for k in ("title", "summary", "macro_event")
    ).lower()


def _match_any(text: str, keywords: tuple[str, ...]) -> bool:
    return any(k in text for k in keywords)


def _classify_category(text: str, item: dict[str, Any]) -> str:
    if item.get("macro_event") or _match_any(text, _MACRO_KW):
        return "MACRO"
    if _match_any(text, _ETF_KW):
        return "ETF"
    if _match_any(text, _REG_KW):
        return "REGULATION"
    if _match_any(text, _EXCHANGE_KW):
        return "EXCHANGE"
    if _match_any(text, _SECURITY_KW):
        return "SECURITY"
    if _match_any(text, tuple(k for ks in _SECTOR_KEYWORDS.values() for k in ks)):
        return "SECTOR"
    if item.get("source_tier", 99) >= 4:
        return "NARRATIVE"
    return "PROJECT"


def _classify_impact(text: str, category: str) -> str:
    if _match_any(text, _CRITICAL_KW) or category == "MACRO" and "fomc" in text:
        return "CRITICAL"
    if _match_any(text, _HIGH_KW) or category in ("ETF", "REGULATION", "SECURITY"):
        return "HIGH"
    if category in ("SECTOR", "EXCHANGE", "NARRATIVE"):
        return "MEDIUM"
    return "LOW"


def _classify_sentiment(text: str) -> str:
    bull = sum(1 for k in _BULL_KW if k in text)
    bear = sum(1 for k in _BEAR_KW if k in text)
    if bull > bear:
        return "BULLISH"
    if bear > bull:
        return "BEARISH"
    return "NEUTRAL"


def map_sectors(text: str) -> list[str]:
    found: list[str] = []
    for sector, keywords in _SECTOR_KEYWORDS.items():
        if any(k in text for k in keywords):
            found.append(sector)
    # Narrative labels
    if "solana" in text and "LAYER1" not in found:
        found.append("LAYER1")
    if "solana ecosystem" in text or "solana network" in text:
        if "SOLANA_ECOSYSTEM" not in found:
            found.append("SOLANA_ECOSYSTEM")
    if "tokenization" in text or "tokenized" in text:
        if "TOKENIZATION" not in found:
            found.append("TOKENIZATION")
    if "openai" in text and "AI" not in found:
        found.append("AI")
    return list(dict.fromkeys(found))


def classify_item(raw: dict[str, Any]) -> dict[str, Any]:
    text = _norm_text(raw)
    category = _classify_category(text, raw)
    impact = _classify_impact(text, category)
    sentiment = _classify_sentiment(text)
    sectors = map_sectors(text)
    return {
        **raw,
        "category": category,
        "impact": impact,
        "sentiment": sentiment,
        "sectors": sectors,
        "classified_at": time.time(),
    }


def classify_items(raw_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [classify_item(r) for r in raw_items if isinstance(r, dict)]
