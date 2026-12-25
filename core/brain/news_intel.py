#!/usr/bin/env python3
"""
NEWS INTELLIGENCE FOR LLM — hubungkan berita ke pair.

1. Ekstrak berita relevan untuk pair yang sedang dievaluasi
2. Track dampak berita pada harga (apakah BEARISH news = harga turun?)
3. Feed konteks berita per-pair ke LLM prompt
"""
import json
import os
import time
import logging
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_NEWS_PATH = _REPO / "data" / "ops" / "news_intelligence_items.jsonl"
_BRIEFS_PATH = _REPO / "data" / "ops" / "news_intelligence_briefs.jsonl"
_IMPACT_PATH = _REPO / "data" / "brain" / "news_impact.jsonl"
_NEWS_MEMORY_PATH = _REPO / "data" / "brain" / "news_memory.json"

# Mapping pair symbol ke keywords berita
PAIR_KEYWORDS = {
    "BTC/USDT": ["bitcoin", "btc", "bitcoin etf", "btc etf", "microstrategy"],
    "ETH/USDT": ["ethereum", "eth", "vitalik", "defi", "layer 2", "l2"],
    "SOL/USDT": ["solana", "sol", "phantom", "jito", "marinade"],
    "BNB/USDT": ["binance", "bnb", "cz", "changpeng"],
    "XRP/USDT": ["ripple", "xrp", "sec", "garlinghouse"],
    "ADA/USDT": ["cardano", "ada", "hoskinson"],
    "DOGE/USDT": ["dogecoin", "doge", "elon", "musk"],
    "AVAX/USDT": ["avalanche", "avax", "subnet"],
    "LINK/USDT": ["chainlink", "link", "oracle", "ccip"],
    "DOT/USDT": ["polkadot", "dot", "parachain"],
    "UNI/USDT": ["uniswap", "uni", "dex", "amm"],
    "AAVE/USDT": ["aave", "lending", "defi lending"],
    "MATIC/USDT": ["polygon", "matic", "pol"],
    "ARB/USDT": ["arbitrum", "arb", "layer 2", "l2"],
    "OP/USDT": ["optimism", "op", "layer 2", "l2"],
    "SUI/USDT": ["sui", "move language"],
    "NEAR/USDT": ["near protocol", "near", "chain abstraction"],
    "APT/USDT": ["aptos", "apt", "move language"],
    "FIL/USDT": ["filecoin", "fil", "storage", "depin"],
    "INJ/USDT": ["injective", "inj", "defi"],
    "TIA/USDT": ["celestia", "tia", "modular", "data availability"],
    "ATOM/USDT": ["cosmos", "atom", "ibc", "interchain"],
    "RENDER/USDT": ["render", "rndr", "gpu", "ai", "depin"],
    "FET/USDT": ["fetch.ai", "fet", "ai agent", "artificial intelligence"],
    "WLD/USDT": ["worldcoin", "wld", "sam altman", "biometric"],
    "LDO/USDT": ["lido", "ldo", "staking", "liquid staking"],
    "MKR/USDT": ["maker", "mkr", "dai", "rwa"],
    "CRV/USDT": ["curve", "crv", "stablecoin", "amm"],
    "PENDLE/USDT": ["pendle", "yield", "lrt"],
    "JUP/USDT": ["jupiter", "jup", "solana dex"],
    "RUNE/USDT": ["thorchain", "rune", "cross-chain", "dex"],
}

# Global keywords that affect all pairs
MACRO_KEYWORDS = [
    "fed", "fomc", "interest rate", "inflation", "cpi", "employment",
    "regulation", "sec", "cftc", "ban", "etf", "institutional",
    "hack", "exploit", "rug", "scam", "bankruptcy", "liquidation",
    "whale", "accumulation", "sell-off", "crash", "rally", "pump",
    "stablecoin", "usdt", "usdc", "depeg",
]


# News cache — avoid re-reading disk every cycle
_NEWS_CACHE: list[dict] = []
_NEWS_CACHE_TS: float = 0.0
_NEWS_CACHE_TTL_S = 120  # 2 menit

def _load_news(limit: int = 500, max_age_hours: float = 48.0) -> list[dict]:
    """Load recent news items with age filter and cache."""
    global _NEWS_CACHE, _NEWS_CACHE_TS
    
    # Cache check
    now = time.time()
    if _NEWS_CACHE and (now - _NEWS_CACHE_TS) < _NEWS_CACHE_TTL_S:
        return _NEWS_CACHE[-limit:]
    
    if not _NEWS_PATH.is_file():
        return []
    items = []
    cutoff = now - (max_age_hours * 3600)
    try:
        lines = _NEWS_PATH.read_text().splitlines()
        for line in lines[-limit:]:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except Exception:
                continue
            # Age filter: skip items older than max_age_hours
            ts = item.get("collected_at") or item.get("published_at") or 0
            if ts > 0 and ts < cutoff:
                continue
            items.append(item)
    except Exception:
        pass
    
    _NEWS_CACHE = items
    _NEWS_CACHE_TS = now
    return items


def _load_briefs(limit: int = 10, max_age_hours: float = 6.0) -> list[dict]:
    """Load recent briefs with age filter."""
    if not _BRIEFS_PATH.is_file():
        return []
    items = []
    cutoff = time.time() - (max_age_hours * 3600)
    try:
        lines = _BRIEFS_PATH.read_text().splitlines()
        for line in lines[-limit:]:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except Exception:
                continue
            # Age filter: skip briefs older than max_age_hours
            ts = item.get("generated_at") or item.get("ts") or 0
            if ts > 0 and ts < cutoff:
                continue
            items.append(item)
    except Exception:
        pass
    return items


def get_pair_news(pair: str, hours: int = 24) -> list[dict]:
    """Get news relevant to a specific pair."""
    cutoff = time.time() - (hours * 3600)
    news = _load_news(1000)

    pair_upper = pair.upper().replace("/USDT", "").replace("/USD", "")
    keywords = PAIR_KEYWORDS.get(pair, [])
    # Also add the pair symbol itself
    keywords = keywords + [pair_upper.lower()]

    relevant = []
    for item in news:
        ts = item.get("collected_at") or item.get("published_at") or 0
        if ts < cutoff:
            continue

        title = (item.get("title") or "").lower()
        summary = (item.get("summary") or "").lower()
        text = title + " " + summary

        # Check pair-specific keywords
        pair_match = any(kw in text for kw in keywords)
        # Check macro keywords
        macro_match = any(kw in text for kw in MACRO_KEYWORDS)

        if pair_match or (macro_match and item.get("impact") in ("HIGH", "CRITICAL")):
            relevant.append({
                "title": item.get("title", "")[:100],
                "sentiment": item.get("sentiment", "NEUTRAL"),
                "impact": item.get("impact", "LOW"),
                "category": item.get("category", ""),
                "hours_ago": round((time.time() - ts) / 3600, 1),
                "pair_specific": pair_match,
            })

    # Sort by impact and recency
    impact_order = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}
    relevant.sort(key=lambda x: (impact_order.get(x["impact"], 9), x.get("hours_ago", 99)))

    return relevant[:10]


def get_market_news_context() -> str:
    """Get market-wide news context for LLM prompt."""
    lines = []

    # Get latest brief
    briefs = _load_briefs(1)
    if briefs:
        b = briefs[-1]
        macro = b.get("macro", "")
        bias = b.get("overall_bias", "")
        inst_flow = b.get("institutional_flow", "")
        strongest = b.get("strongest_sector", "")
        weakest = b.get("weakest_sector", "")
        risk = b.get("risk_warning", "")
        emerging = b.get("emerging_narrative", "")
        conf = b.get("confidence", 0)

        lines.append(f"MARKET NEWS:")
        lines.append(f"  Macro: {macro} | Bias: {bias} | Institutional: {inst_flow}")
        lines.append(f"  Strongest sector: {strongest} | Weakest: {weakest}")
        if emerging:
            lines.append(f"  Emerging narrative: {emerging}")
        if risk:
            lines.append(f"  ⚠️ Risk: {risk}")

        # Sector scores
        sectors = b.get("sector_scores", {})
        if sectors:
            top3 = sorted(sectors.items(), key=lambda x: x[1], reverse=True)[:3]
            bot3 = sorted(sectors.items(), key=lambda x: x[1])[:3]
            lines.append(f"  Sector top: {', '.join(f'{k}({v:+.0f})' for k,v in top3)}")
            lines.append(f"  Sector low: {', '.join(f'{k}({v:+.0f})' for k,v in bot3)}")

    # Recent high-impact news (already filtered by _load_news age filter)
    news = _load_news(200)
    high_impact = [n for n in news if n.get("impact") in ("HIGH", "CRITICAL")
                   and (time.time() - (n.get("collected_at") or 0)) < 6 * 3600]
    
    # Staleness check: warn if no fresh news
    if not news:
        lines.append("  ⚠️ No fresh news available (all items older than 48h)")
    if high_impact:
        lines.append(f"  Recent HIGH impact news:")
        for n in high_impact[:3]:
            lines.append(f"    [{n.get('sentiment')}] {n.get('title', '')[:80]}")

    return "\n".join(lines) if lines else ""


def get_pair_news_context(pair: str) -> str:
    """Get per-pair news context for LLM prompt."""
    items = get_pair_news(pair, hours=24)
    if not items:
        return ""

    lines = []
    bearish = [i for i in items if i["sentiment"] == "BEARISH"]
    bullish = [i for i in items if i["sentiment"] == "BULLISH"]

    if bearish:
        lines.append(f"  Berita BEARISH ({len(bearish)}):")
        for i in bearish[:2]:
            lines.append(f"    [{i['impact']}] {i['title'][:70]} ({i['hours_ago']}j lalu)")
    if bullish:
        lines.append(f"  Berita BULLISH ({len(bullish)}):")
        for i in bullish[:2]:
            lines.append(f"    [{i['impact']}] {i['title'][:70]} ({i['hours_ago']}j lalu)")

    return "\n".join(lines) if lines else ""


def register_news_impact(pair: str, news_sentiment: str, price_at_news: float,
                         price_after_1h: float = 0, price_after_4h: float = 0) -> None:
    """Track if news sentiment predicted price movement."""
    if price_at_news <= 0:
        return

    rec = {
        "pair": pair,
        "news_sentiment": news_sentiment,
        "price_at_news": price_at_news,
        "price_after_1h": price_after_1h,
        "price_after_4h": price_after_4h,
        "move_1h": round((price_after_1h - price_at_news) / price_at_news * 100, 4) if price_after_1h > 0 else 0,
        "move_4h": round((price_after_4h - price_at_news) / price_at_news * 100, 4) if price_after_4h > 0 else 0,
        "timestamp": time.time(),
    }

    _IMPACT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(_IMPACT_PATH, "a") as f:
        f.write(json.dumps(rec) + "\n")


def get_fed_macro_context() -> str:
    """Get Fed/FOMC macro context for LLM prompt."""
    try:
        from core.ops.fed_macro_calendar import macro_snapshot
        snap = macro_snapshot()
    except Exception:
        return ""

    if not snap or not snap.get("enabled"):
        return ""

    lines = []

    # Active event window
    if snap.get("active"):
        event = snap.get("label", "FOMC")
        phase = snap.get("phase", "")
        mins_to = snap.get("minutes_to_announce")
        mins_since = snap.get("minutes_since_announce")
        wib = snap.get("announce_at_wib", "")

        lines.append(f"🔴 FED EVENT AKTIF: {event}")
        if phase:
            lines.append(f"  Phase: {phase}")
        if mins_to and mins_to > 0:
            lines.append(f"  Pengumuman dalam: {mins_to} menit ({wib} WIB)")
        if mins_since and mins_since > 0:
            lines.append(f"  Sejak pengumuman: {mins_since} menit lalu")

        # Outcome (after announcement)
        outcome = snap.get("outcome", {})
        if outcome.get("active"):
            action = outcome.get("action", "")
            guidance = outcome.get("guidance", "")
            bias = outcome.get("crypto_bias", "")
            bps = outcome.get("bps_change", 0)
            lines.append(f"  Outcome: {action} {bps}bps | Guidance: {guidance}")
            lines.append(f"  Crypto bias: {bias.upper()}")

        if snap.get("entries_blocked"):
            lines.append(f"  ⚠️ ENTRY DIBLOKIR selama event window")

    # Upcoming event
    elif snap.get("upcoming"):
        event = snap.get("label", "FOMC")
        mins = snap.get("minutes_to_announce", 0)
        wib = snap.get("announce_at_wib", "")
        hours = mins / 60 if mins else 0

        if hours < 24:
            lines.append(f"🟡 FED EVENT MENDEKAT: {event} dalam {hours:.0f} jam ({wib} WIB)")
            lines.append(f"  ⚠️ Hati-hati entry baru — volatilitas tinggi saat pengumuman")
        else:
            days = hours / 24
            lines.append(f"📅 FED EVENT: {event} dalam {days:.1f} hari ({wib} WIB)")

    # Idle — no upcoming event
    else:
        lines.append("📅 FED: Tidak ada event dalam waktu dekat")

    return "\n".join(lines) if lines else ""


def get_news_accuracy() -> dict:
    """Check if news sentiment is predictive."""
    if not _IMPACT_PATH.is_file():
        return {}

    records = []
    try:
        for line in _IMPACT_PATH.read_text().splitlines():
            if line.strip():
                records.append(json.loads(line))
    except Exception:
        return {}

    if len(records) < 10:
        return {"status": "insufficient_data", "n": len(records)}

    stats = {}
    for r in records:
        sent = r.get("news_sentiment", "NEUTRAL")
        move = r.get("move_1h", 0)
        if sent not in stats:
            stats[sent] = {"n": 0, "correct": 0, "total_move": 0}
        stats[sent]["n"] += 1
        stats[sent]["total_move"] += move
        if (sent == "BULLISH" and move > 0) or (sent == "BEARISH" and move < 0):
            stats[sent]["correct"] += 1

    for sent, s in stats.items():
        if s["n"] > 0:
            s["accuracy"] = round(s["correct"] / s["n"] * 100, 1)
            s["avg_move"] = round(s["total_move"] / s["n"], 4)

    return stats