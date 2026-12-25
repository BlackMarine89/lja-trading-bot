"""
News aggregation — RSS / public feeds (macro, institutional, sector, narrative).

News is collected for context only; never emits trade signals.
"""

from __future__ import annotations

import logging
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from typing import Any, Optional

import config

log = logging.getLogger(__name__)

_COLLECT_CACHE: dict[str, Any] = {"ts": 0.0, "items": []}

_USER_AGENT = "JarvisTradingBot/1.0 (+news-intelligence)"


def _enabled() -> bool:
    return bool(getattr(config, "NEWS_INTELLIGENCE_ENABLED", True))


def _collect_interval_s() -> float:
    return float(getattr(config, "NEWS_INTELLIGENCE_COLLECT_INTERVAL_S", 300) or 300)


def _http_get(url: str, *, timeout: float = 8.0) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _parse_rss(xml_text: str, *, source_id: str, source_tier: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return out
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = (item.findtext("pubDate") or item.findtext("published") or "").strip()
        desc = (item.findtext("description") or "").strip()
        if not title:
            continue
        pub_ts = 0.0
        if pub:
            try:
                pub_ts = parsedate_to_datetime(pub).timestamp()
            except (TypeError, ValueError, OSError):
                pub_ts = 0.0
        out.append(
            {
                "id": f"{source_id}:{hash(title) & 0xFFFFFFFF:08x}",
                "title": title,
                "link": link,
                "summary": re.sub(r"<[^>]+>", " ", desc)[:400],
                "source_id": source_id,
                "source_tier": source_tier,
                "published_at": pub_ts,
                "collected_at": time.time(),
            }
        )
    return out


def _google_news_rss(query: str, *, source_id: str, tier: int, limit: int = 25) -> list[dict[str, Any]]:
    q = urllib.parse.quote(query)
    url = f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
    try:
        raw = _http_get(url, timeout=float(getattr(config, "NEWS_RSS_TIMEOUT_S", 7) or 7))
        items = _parse_rss(raw, source_id=source_id, source_tier=tier)
        return items[:limit]
    except Exception as exc:
        log.debug("[NEWS_COLLECT] google RSS %s failed: %s", source_id, exc)
        return []


def _direct_rss(url: str, *, source_id: str, tier: int, limit: int = 30) -> list[dict[str, Any]]:
    try:
        raw = _http_get(url, timeout=float(getattr(config, "NEWS_RSS_TIMEOUT_S", 7) or 7))
        items = _parse_rss(raw, source_id=source_id, source_tier=tier)
        return items[:limit]
    except Exception as exc:
        log.debug("[NEWS_COLLECT] direct RSS %s failed: %s", source_id, exc)
        return []


def _macro_calendar_events() -> list[dict[str, Any]]:
    """Synthetic macro calendar rows from fed macro + keyword templates."""
    events: list[dict[str, Any]] = []
    try:
        from core.ops.fed_macro_calendar import macro_snapshot

        snap = macro_snapshot()
        if snap.get("enabled"):
            evt = str(snap.get("event_label") or snap.get("event_id") or "FOMC")
            events.append(
                {
                    "id": f"macro:{snap.get('event_id') or 'fomc'}",
                    "title": f"{evt} — macro calendar",
                    "source_id": "economic_calendar",
                    "source_tier": 1,
                    "macro_event": evt.upper(),
                    "event_ts": float(snap.get("event_ts") or 0),
                    "hours_until": snap.get("hours_until"),
                    "phase": snap.get("phase"),
                    "collected_at": time.time(),
                }
            )
    except Exception:
        pass
    for label, query in (
        ("CPI", "US CPI inflation report"),
        ("PPI", "US PPI producer price index"),
        ("NFP", "US nonfarm payrolls NFP jobs report"),
        ("GDP", "US GDP economic growth report"),
    ):
        for row in _google_news_rss(query, source_id=f"macro_{label.lower()}", tier=1, limit=12):
            row["macro_event"] = label
            events.append(row)
    return events


def collect_raw_items(*, force: bool = False) -> list[dict[str, Any]]:
    """Fetch from all configured sources (cached)."""
    if not _enabled():
        return []
    now = time.time()
    if not force and now - float(_COLLECT_CACHE.get("ts") or 0) < _collect_interval_s():
        cached = _COLLECT_CACHE.get("items")
        if isinstance(cached, list):
            return list(cached)

    items: list[dict[str, Any]] = []
    items.extend(_macro_calendar_events())

    # Priority 1 — macro institutions
    items.extend(
        _google_news_rss(
            "Federal Reserve interest rate decision FOMC",
            source_id="federal_reserve",
            tier=1,
            limit=8,
        )
    )
    items.extend(
        _google_news_rss("BLS Bureau Labor Statistics CPI NFP", source_id="bls", tier=1, limit=18)
    )
    items.extend(_google_news_rss("BEA GDP economic report", source_id="bea", tier=1, limit=15))

    # Priority 2 — institutional flow
    for q, sid in (
        ("bitcoin ETF inflow outflow spot", "etf_flow"),
        ("crypto open interest futures", "open_interest"),
        ("crypto liquidation cascade", "liquidations"),
        ("exchange netflow bitcoin ethereum", "exchange_flow"),
    ):
        items.extend(_google_news_rss(q, source_id=sid, tier=2, limit=18))

    # Priority 3 — sector / categories
    items.extend(
        _google_news_rss("CoinGecko crypto sector AI DeFi RWA", source_id="sector_intel", tier=3, limit=25)
    )

    # Priority 4 — narrative crypto media
    for url, sid in (
        ("https://www.coindesk.com/arc/outboundfeeds/rss/", "coindesk"),
        ("https://cointelegraph.com/rss", "cointelegraph"),
        ("https://www.theblock.co/rss.xml", "theblock"),
        ("https://cryptoslate.com/feed/", "cryptoslate"),
    ):
        items.extend(_direct_rss(url, source_id=sid, tier=4, limit=30))

    # ── PATCH-5: sumber tambahan (17 Sep 2026) ──────────────────────
    # Alasan: 689 berita UNIK dalam 357 hari (1,93/hari) -> join ke trade
    # hanya 1,2%. Sumber berikut menambah aliran SEGAR tiap siklus
    # (bukan item sama berulang dari Google News).
    _EXTRA_DIRECT = (
        ("https://decrypt.co/feed", "decrypt"),
        ("https://www.dlnews.com/arc/outboundfeeds/rss/", "dlnews"),
        ("https://bitcoinmagazine.com/feed", "bitcoinmag"),
        ("https://ambcrypto.com/feed/", "ambcrypto"),
        ("https://beincrypto.com/feed/", "beincrypto"),
        ("https://u.today/rss", "utoday"),
        ("https://coinjournal.net/feed/", "coinjournal"),
        ("https://cryptobriefing.com/feed/", "cryptobriefing"),
        ("https://blockworks.co/feed", "blockworks"),
        ("https://cryptonews.com/news/feed/", "cryptonews"),
        ("https://finance.yahoo.com/news/rssindex", "yahoo_finance"),
        ("https://www.investing.com/rss/news_301.rss", "investing_commodities"),
    )
    for _u, _sid in _EXTRA_DIRECT:
        try:
            items.extend(_direct_rss(_u, source_id=_sid, tier=4, limit=25))
        except Exception as exc:
            log.debug("[NEWS_COLLECT] extra source %s failed: %s", _sid, exc)

    # Query sektor spesifik — memetakan ke pair yang benar-benar ditradingkan
    _SECTOR_QUERIES = (
        ("Solana SOL ecosystem news", "sol_eco"),
        ("Ethereum ETH upgrade news", "eth_eco"),
        ("Bitcoin BTC ETF flows news", "btc_etf"),
        ("DeFi protocol TVL news", "defi_news"),
        ("Arbitrum Optimism Layer 2 news", "l2_news"),
        ("AI crypto token news", "ai_news"),
        ("RWA tokenization news", "rwa_news"),
        ("memecoin crypto news", "meme_news"),
        ("crypto exchange listing delisting news", "listing_news"),
        ("crypto whale on-chain movement news", "whale_news"),
        ("crypto liquidation cascade news", "liq_news"),
        ("stablecoin regulation news", "stab_news"),
    )
    for _q, _sid in _SECTOR_QUERIES:
        try:
            items.extend(_google_news_rss(_q, source_id=_sid, tier=3, limit=15))
        except Exception as exc:
            log.debug("[NEWS_COLLECT] sector query %s failed: %s", _sid, exc)
    # Dedupe by title
    seen: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for row in items:
        key = re.sub(r"\s+", " ", str(row.get("title") or "").lower()).strip()
        if not key or key in seen:
            continue
        seen.add(key)
        deduped.append(row)

    _COLLECT_CACHE["ts"] = now
    _COLLECT_CACHE["items"] = deduped
    log.info("[NEWS_COLLECT] items=%d sources=macro+etf+sector+narrative", len(deduped))
    return deduped


def _engine_context(engine: Any) -> dict[str, Any]:
    ms = getattr(engine, "_market_sentiment", {}) or {}
    sr = getattr(engine, "_sector_rotation", {}) or {}
    return {
        "btc_bias": str(getattr(engine, "_last_btc_bias", None) or "neutral"),
        "breadth_ratio": float(ms.get("breadth_ratio") or 0.0),
        "sector_rotation": dict(sr) if isinstance(sr, dict) else {},
        "market_sentiment": dict(ms) if isinstance(ms, dict) else {},
    }


def tick_news_intelligence(engine: Any, *, force: bool = False) -> dict[str, Any]:
    """
    Full news intelligence cycle — collect, classify, score, brief, persist.
    Called from main loop (slow cadence).
    """
    if not _enabled():
        return {"enabled": False}

    from core.news_intelligence.news_cache import (
        append_brief_history,
        append_classified_items,
        load_state,
        save_state,
    )
    from core.news_intelligence.news_classifier import classify_items
    from core.news_intelligence.news_dashboard import build_intelligence_brief, build_ticker_items
    from core.news_intelligence.news_scoring import (
        compute_institutional_flow,
        compute_macro_risk,
        compute_narrative_momentum,
        compute_sector_scores,
    )

    state = load_state(force=True)
    now = time.time()
    last_collect = float(state.get("last_collect_at") or 0)
    if not force and now - last_collect < _collect_interval_s():
        return state

    raw = collect_raw_items(force=force)
    classified = classify_items(raw)
    if not raw:
        log.warning("[NEWS] collect_raw_items() mengembalikan 0 item "
                    "(sumber RSS gagal / diblokir?)")
    ctx = _engine_context(engine)

    macro = compute_macro_risk(classified, ctx)
    sectors = compute_sector_scores(classified, ctx)
    narratives = compute_narrative_momentum(classified, state)
    institutional = compute_institutional_flow(classified, ctx)

    brief_interval = float(getattr(config, "NEWS_INTELLIGENCE_BRIEF_INTERVAL_S", 1800) or 1800)
    last_brief = float(state.get("last_brief_at") or 0)
    brief = state.get("brief") if isinstance(state.get("brief"), dict) else {}
    if now - last_brief >= brief_interval or force:
        brief = build_intelligence_brief(
            macro=macro,
            sectors=sectors,
            narratives=narratives,
            institutional=institutional,
        )
        state["last_brief_at"] = now
        append_brief_history(brief)

    ticker = build_ticker_items(classified, macro=macro, sectors=sectors, narratives=narratives)

    state.update(
        {
            "enabled": True,
            "last_collect_at": now,
            "updated_at": now,
            "items": classified[-400:],
            "macro_risk": macro,
            "sector_scores": sectors.get("scores") or {},
            "sector_trends": sectors.get("trends") or {},
            "sector_heatmap": sectors.get("heatmap") or [],
            "narrative_momentum": narratives,
            "institutional_flow": institutional,
            "ticker": ticker,
            "brief": brief,
            "flags": {
                "HIGH_IMPACT_EVENT": bool(macro.get("high_impact_event")),
                "EVENT_WINDOW_ACTIVE": bool(macro.get("event_window_active")),
                "MACRO_RISK_LEVEL": str(macro.get("risk_level") or "GREEN"),
            },
        }
    )
    save_state(state)
    if classified:
        try:
            _written = append_classified_items(classified, max_keep=5000)
            if _written:
                log.info(
                    "[NEWS] %d item baru ditulis ke items.jsonl "
                    "(dari %d classified di siklus ini)",
                    _written, len(classified),
                )
        except Exception:
            log.warning("[NEWS] gagal menulis items.jsonl", exc_info=True)
    setattr(engine, "_news_intelligence", state)
    return state