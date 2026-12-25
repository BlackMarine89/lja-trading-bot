"""
Phase 2.5 — Dynamic sector classification with confidence scoring.

Priority: manual map → keyword → exchange metadata → OTHER fallback.
Never raises — failed classification returns OTHER with confidence 0.0.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_DISCOVERY_PATH = os.path.join(_REPO, "data", "ops", "new_unclassified_coins.json")
_DISCOVERY_STATE = os.path.join(_REPO, "data", "ops", "sector_discovery_state.json")

CONF_MANUAL = 0.98
CONF_KEYWORD = 0.82
CONF_METADATA = 0.61
CONF_OTHER = 0.12
CONF_FAILURE = 0.0

# Keyword rules: (sector, confidence, patterns matched against base + pair text)
_KEYWORD_RULES: list[tuple[str, float, tuple[str, ...]]] = [
    ("AI_AGENTS", CONF_KEYWORD, ("VIRTUAL", "AI16Z", "AIXBT", "AGENT", "COOKIE", "SWARMS")),
    ("AI", CONF_KEYWORD, ("FET", "TAO", "ARKM", "WLD", "AGIX", "OCEAN", "RNDR")),
    ("COMPUTE", CONF_KEYWORD, ("RENDER", "GPU", "COMPUTE", "AKT", "IO", "GRASS")),
    ("STORAGE", CONF_KEYWORD, ("ARWEAVE", "FILECOIN", "STORJ", "AR", "FIL", "BTT")),
    ("REAL_WORLD_ASSETS", CONF_KEYWORD, ("ONDO", "RWA", "TOKENIZED", "TREASURY", "PROVE", "CFG")),
    ("DEPIN", CONF_KEYWORD, ("DEPIN", "HNT", "ROAM", "HEI", "MOBILE", "IOT")),
    ("ORACLE", CONF_KEYWORD, ("ORACLE", "PYTH", "BAND", "API3", "UMA", "TRB", "DIA")),
    ("DATA", CONF_KEYWORD, ("DATA", "GRT", "NMR", "INDEX", "GRAPH", "SQD")),
    ("SOCIAL", CONF_KEYWORD, ("SOCIAL", "FRIEND", "CHZ", "GMT", "MASK")),
    ("PRIVACY", CONF_KEYWORD, ("PRIVACY", "ZEC", "XMR", "SC", "ROSE", "SECRET")),
    ("LIQUID_STAKING", CONF_KEYWORD, ("LST", "STETH", "ETHFI", "EIGEN", "RPL", "SSV", "LDO")),
    ("STAKING", CONF_KEYWORD, ("STAKE", "STAKING", "REStake")),
    ("DERIVATIVES", CONF_KEYWORD, ("PERP", "DERIV", "DYDX", "GMX", "GNS", "SNX")),
    ("PAYMENTS", CONF_KEYWORD, ("PAY", "XRP", "XLM", "LTC", "BCH", "TRX")),
    ("LAUNCHPAD", CONF_KEYWORD, ("LAUNCH", "PAD", "IDO", "SEED")),
    ("GOVERNANCE", CONF_KEYWORD, ("GOV", "DAO", "VOTE")),
    ("MODULAR", CONF_KEYWORD, ("MODULAR", "TIA", "DYM", "SAGA", "ALT", "AVAIL")),
    ("BRIDGE", CONF_KEYWORD, ("BRIDGE", "ZRO", "WORM", "AXL", "STG", "HOP")),
    ("MARKETPLACE", CONF_KEYWORD, ("MARKET", "NFT", "BLUR", "MAGIC", "LOOKS")),
    ("ECOSYSTEM", CONF_KEYWORD, ("WLFI", "ECOSYSTEM", "HYPE", "MNT", "MON", "METIS")),
    ("MEME", CONF_KEYWORD, ("MEME", "DOGE", "PEPE", "WIF", "BONK", "FLOKI", "TRUMP", "PENGU")),
    ("DEFI", CONF_KEYWORD, ("SWAP", "LEND", "DEX", "YIELD", "AMM", "DEFI", "UNI", "AAVE")),
    ("GAMING", CONF_KEYWORD, ("GAME", "PLAY", "GALA", "AXS", "SAND", "IMX", "PIXEL")),
    ("L2", CONF_KEYWORD, ("ROLLUP", "L2", "ARB", "OP", "STRK", "ZK", "BLAST")),
    ("L1", CONF_KEYWORD, ("L1", "CHAIN", "SOL", "SUI", "NEAR", "APT", "SEI")),
    ("EXCHANGE", CONF_KEYWORD, ("EXCHANGE", "BNB", "OKB", "CRO", "BGB")),
    ("INFRA", CONF_KEYWORD, ("INFRA", "RPC", "NODE", "VALIDATOR")),
    ("STORE_OF_VALUE", CONF_KEYWORD, ("BTC", "BITCOIN", "GOLD", "PAXG", "XAUT")),
]

_METADATA_TAG_MAP: dict[str, str] = {
    "defi": "DEFI",
    "decentralized finance": "DEFI",
    "layer 1": "L1",
    "layer 2": "L2",
    "l1": "L1",
    "l2": "L2",
    "meme": "MEME",
    "gaming": "GAMING",
    "gamefi": "GAMING",
    "ai": "AI",
    "artificial intelligence": "AI",
    "infrastructure": "INFRA",
    "oracle": "ORACLE",
    "storage": "STORAGE",
    "depin": "DEPIN",
    "rwa": "REAL_WORLD_ASSETS",
    "real world assets": "REAL_WORLD_ASSETS",
    "payments": "PAYMENTS",
    "exchange": "EXCHANGE",
    "bridge": "BRIDGE",
    "staking": "STAKING",
    "liquid staking": "LIQUID_STAKING",
    "privacy": "PRIVACY",
    "social": "SOCIAL",
    "data": "DATA",
    "modular": "MODULAR",
    "marketplace": "MARKETPLACE",
    "launchpad": "LAUNCHPAD",
    "governance": "GOVERNANCE",
    "ecosystem": "ECOSYSTEM",
    "compute": "COMPUTE",
    "derivatives": "DERIVATIVES",
}


@dataclass(frozen=True)
class SectorClassification:
    sector: str
    confidence: float
    source: str  # manual | keyword | metadata | other | failure

    def to_dict(self) -> dict[str, Any]:
        return {
            "sector": self.sector,
            "sector_confidence": round(float(self.confidence), 4),
            "source": self.source,
        }


def _normalize_sector(name: str) -> str:
    from core.sector_map import SECTORS

    s = str(name or "").upper().strip()
    if s in SECTORS:
        return s
    aliases = {
        "RWA": "REAL_WORLD_ASSETS",
        "REAL WORLD ASSETS": "REAL_WORLD_ASSETS",
    }
    return aliases.get(s, "OTHER")


def _manual_classify(base: str) -> SectorClassification | None:
    from core.sector_map import SECTOR_MAP, meme_bases

    if base in meme_bases():
        return SectorClassification("MEME", CONF_MANUAL, "manual")
    sec = SECTOR_MAP.get(base)
    if sec:
        return SectorClassification(_normalize_sector(sec), CONF_MANUAL, "manual")
    return None


def _keyword_classify(base: str, pair: str) -> SectorClassification | None:
    hay = f"{base} {pair}".upper()
    for sector, conf, patterns in _KEYWORD_RULES:
        for pat in patterns:
            if pat in hay or base == pat:
                return SectorClassification(_normalize_sector(sector), conf, "keyword")
    return None


def _metadata_classify(base: str, market: dict[str, Any] | None) -> SectorClassification | None:
    if not market or not isinstance(market, dict):
        return None
    parts: list[str] = []
    for key in ("type", "category", "subType", "sector"):
        v = market.get(key)
        if v:
            parts.append(str(v))
    info = market.get("info")
    if isinstance(info, dict):
        for key in ("category", "sector", "description", "tags"):
            v = info.get(key)
            if isinstance(v, list):
                parts.extend(str(x) for x in v)
            elif v:
                parts.append(str(v))
    text = " ".join(parts).lower()
    if not text.strip():
        return None
    for tag, sector in _METADATA_TAG_MAP.items():
        if tag in text:
            return SectorClassification(_normalize_sector(sector), CONF_METADATA, "metadata")
    return None


def classify_pair(
    pair: str,
    *,
    market: dict[str, Any] | None = None,
    use_dynamic: bool = True,
) -> SectorClassification:
    """Classify pair → sector + confidence. Safe fallback on any error."""
    try:
        from core.sector_map import base_symbol

        base = base_symbol(pair)
        if not base:
            return SectorClassification("OTHER", CONF_OTHER, "other")

        manual = _manual_classify(base)
        if manual:
            return manual

        if not use_dynamic:
            return SectorClassification("OTHER", CONF_OTHER, "other")

        kw = _keyword_classify(base, pair)
        if kw:
            return kw

        meta = _metadata_classify(base, market)
        if meta:
            return meta

        return SectorClassification("OTHER", CONF_OTHER, "other")
    except Exception:
        log.debug("[SECTOR_CLASSIFIER] classify failed pair=%s", pair, exc_info=True)
        return SectorClassification("OTHER", CONF_FAILURE, "failure")


def classify_pair_legacy_manual_only(pair: str) -> SectorClassification:
    """Manual map only — for coverage before/after audit."""
    return classify_pair(pair, use_dynamic=False)


def resolve_sector(pair: str, *, market: dict[str, Any] | None = None) -> str:
    return classify_pair(pair, market=market).sector


def sector_confidence(pair: str, *, market: dict[str, Any] | None = None) -> float:
    return classify_pair(pair, market=market).confidence


def compute_coverage_stats(pairs: list[str], *, use_dynamic: bool = True) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    dist: dict[str, int] = {}
    other_n = 0
    for pair in pairs:
        if use_dynamic:
            c = classify_pair(pair)
        else:
            c = classify_pair_legacy_manual_only(pair)
        rows.append({"pair": pair, **c.to_dict()})
        dist[c.sector] = dist.get(c.sector, 0) + 1
        if c.sector == "OTHER":
            other_n += 1
    total = max(len(pairs), 1)
    other_pct = round(100.0 * other_n / total, 2)
    coverage_pct = round(100.0 - other_pct, 2)
    sector_distribution = {
        sec: round(100.0 * n / total, 1) for sec, n in sorted(dist.items(), key=lambda x: -x[1])
    }
    return {
        "total_pairs": len(pairs),
        "known_sector_pairs": len(pairs) - other_n,
        "other_pairs": other_n,
        "coverage_pct": coverage_pct,
        "other_pct": other_pct,
        "sector_distribution": sector_distribution,
        "rows": rows,
        "sector_coverage_warning": other_pct > 10.0,
    }


def suggest_sector_keyword_only(pair: str) -> str:
    from core.sector_map import base_symbol

    base = base_symbol(pair)
    kw = _keyword_classify(base, pair)
    if kw:
        return kw.sector
    return "OTHER"


def generate_unclassified_discovery_report(
    pairs: list[str],
    *,
    volume_by_base: dict[str, float] | None = None,
    market_cap_by_base: dict[str, float] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """
    Daily report of OTHER-classified coins with keyword suggestions.
    Writes data/ops/new_unclassified_coins.json when due (24h) or force=True.
    """
    vol_map = volume_by_base or {}
    mcap_map = market_cap_by_base or {}
    candidates: list[dict[str, Any]] = []
    for pair in pairs:
        c = classify_pair(pair)
        if c.sector != "OTHER":
            continue
        from core.sector_map import base_symbol

        base = base_symbol(pair)
        suggested = suggest_sector_keyword_only(pair)
        candidates.append(
            {
                "symbol": base,
                "pair": pair,
                "volume_24h_quote": round(float(vol_map.get(base, 0) or 0), 2),
                "market_cap": round(float(mcap_map.get(base, 0) or 0), 2) if mcap_map.get(base) else None,
                "suggested_sector": suggested if suggested != "OTHER" else None,
                "sector_confidence": c.confidence,
            }
        )
    candidates.sort(key=lambda x: float(x.get("volume_24h_quote") or 0), reverse=True)

    now = time.time()
    should_write = force
    if not should_write:
        try:
            if os.path.isfile(_DISCOVERY_STATE):
                st = json.loads(open(_DISCOVERY_STATE, encoding="utf-8").read())
                last = float(st.get("last_run_ts") or 0)
                should_write = (now - last) >= 86400.0
            else:
                should_write = True
        except Exception:
            should_write = True

    report = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "generated_at_ts": now,
        "unclassified_count": len(candidates),
        "coins": candidates[:100],
    }

    if should_write:
        try:
            os.makedirs(os.path.dirname(_DISCOVERY_PATH), exist_ok=True)
            tmp = f"{_DISCOVERY_PATH}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(report, fh, indent=2, default=str)
            os.replace(tmp, _DISCOVERY_PATH)
            with open(_DISCOVERY_STATE, "w", encoding="utf-8") as fh:
                json.dump({"last_run_ts": now}, fh)
        except OSError:
            log.debug("[SECTOR_DISCOVERY] write failed", exc_info=True)

    return report


def build_sector_health_snapshot(pairs: list[str] | None = None) -> dict[str, Any]:
    """Dashboard / runtime sector health metrics."""
    try:
        if pairs is None:
            pairs = load_audit_universe()
    except Exception:
        pairs = []
    stats = compute_coverage_stats(pairs or [], use_dynamic=True)
    legacy = compute_coverage_stats(pairs or [], use_dynamic=False)
    return {
        "enabled": True,
        "phase": "2.5",
        "total_tradable_pairs": stats["total_pairs"],
        "known_sector_pairs": stats["known_sector_pairs"],
        "other_pairs": stats["other_pairs"],
        "coverage_pct": stats["coverage_pct"],
        "other_pct": stats["other_pct"],
        "sector_coverage_warning": stats["sector_coverage_warning"],
        "sector_distribution": stats["sector_distribution"],
        "coverage_before_pct": legacy["coverage_pct"],
        "coverage_after_pct": stats["coverage_pct"],
        "other_before_pct": legacy["other_pct"],
        "other_after_pct": stats["other_pct"],
        "target_coverage_pct": 95.0,
        "target_other_pct": 5.0,
        "meets_target": stats["other_pct"] < 5.0 and stats["coverage_pct"] > 95.0,
        "updated_at": time.time(),
    }


def load_audit_universe() -> list[str]:
    """Tradable USDT pairs for coverage audit (no live API required if cache exists)."""
    try:
        from core.analysis.market_scanner import get_tradeable_pairs

        pairs = get_tradeable_pairs()
        if pairs:
            return sorted(set(pairs))
    except Exception:
        log.debug("[SECTOR_CLASSIFIER] get_tradeable_pairs failed", exc_info=True)
    try:
        from core.exchange.tradable_universe import refresh_universe_cache
        import core.exchange.tradable_universe as tu

        refresh_universe_cache(force=False)
        with tu._CACHE_LOCK:
            bases = tu._CACHE.get("bases") or set()
        if bases:
            return sorted(f"{b}/USDT" for b in bases if b)
    except Exception:
        pass
    fb = getattr(__import__("config"), "FALLBACK_PAIRS", ["BTC/USDT", "ETH/USDT"])
    return list(fb)
