"""
Fetch FOMC outcomes from official Fed RSS/HTML, international news RSS, and yfinance.

Sources (config-gated):
  1. federalreserve.gov RSS + FOMC statement HTML (primary)
  2. Google News RSS (headline cross-check)
  3. yfinance BTC-USD / ^TNX (market reaction, optional)
"""

from __future__ import annotations

import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import config

log = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ET = ZoneInfo("America/New_York")
_WIB = ZoneInfo("Asia/Jakarta")

_FETCH_CACHE: dict[str, Any] = {"ts": 0.0, "event_id": "", "ok": False}
_NEWS_HEADLINES_CACHE: dict[str, Any] = {"ts": 0.0, "key": "", "items": []}
_NEWS_HEADLINES_TTL_S = 600.0
_NEWS_RSS_TIMEOUT_S = 2.5


def auto_fetch_enabled() -> bool:
    return bool(getattr(config, "FED_MACRO_AUTO_FETCH_ENABLED", True))


def _http_get(url: str, *, timeout: float = 20.0) -> tuple[int, str]:
    import urllib.error
    import urllib.request

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; JarvisTradingBot/1.0; +fed-macro)",
            "Accept": "application/rss+xml, application/xml, text/html, */*",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(getattr(resp, "status", 200) or 200), resp.read().decode(
                "utf-8", errors="replace"
            )
    except urllib.error.HTTPError as exc:
        return int(exc.code or 0), ""


def _http_get_text(url: str, *, timeout: float = 20.0) -> str:
    code, body = _http_get(url, timeout=timeout)
    return body if code == 200 else ""


def _strip_cdata(s: str) -> str:
    s = (s or "").strip()
    if s.startswith("<![CDATA[") and s.endswith("]]>"):
        return s[9:-3].strip()
    return s


def fetch_fed_rss_items(*, limit: int = 40) -> list[dict[str, Any]]:
    """Parse Fed press_all.xml; return recent items newest-first."""
    url = str(
        getattr(config, "FED_MACRO_FED_RSS_URL", "")
        or "https://www.federalreserve.gov/feeds/press_all.xml"
    )
    try:
        raw = _http_get_text(url)
    except Exception as exc:
        log.warning("[FED_FETCH] Fed RSS failed: %s", exc)
        return []
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        log.warning("[FED_FETCH] Fed RSS parse error: %s", exc)
        return []
    channel = root.find("channel")
    if channel is None:
        return []
    out: list[dict[str, Any]] = []
    for item in channel.findall("item"):
        title = _strip_cdata((item.findtext("title") or "").strip())
        link = _strip_cdata((item.findtext("link") or "").strip())
        pub = (item.findtext("pubDate") or "").strip()
        cat = (item.findtext("category") or "").strip()
        ts = 0.0
        if pub:
            try:
                ts = parsedate_to_datetime(pub).timestamp()
            except (TypeError, ValueError, IndexError):
                ts = 0.0
        out.append({"title": title, "link": link, "pub_ts": ts, "category": cat})
        if len(out) >= limit:
            break
    return out


def _parse_at_et(at_et: str) -> Optional[datetime]:
    raw = str(at_et or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_ET)
        return dt.astimezone(_ET)
    except ValueError:
        return None


def _probe_fomc_statement_urls(
    *,
    at_et: str = "",
    after_ts: float = 0.0,
) -> tuple[Optional[dict[str, Any]], list[str]]:
    """Try monetary{YYYYMMDD}a.htm for decision day ±1 day (Fed URL pattern)."""
    dt = _parse_at_et(at_et)
    tried: list[str] = []
    if dt is None:
        return None, tried
    candidates = [dt, dt - timedelta(days=1), dt + timedelta(days=1)]
    for cand in candidates:
        slug = f"monetary{cand.strftime('%Y%m%d')}a"
        url = f"https://www.federalreserve.gov/newsevents/pressreleases/{slug}.htm"
        tried.append(url)
        body = fetch_fomc_statement_html(url)
        if len(body) < 80:
            continue
        low = body.lower()
        if "federal funds rate" not in low and "target range" not in low:
            continue
        pub_ts = cand.replace(hour=14, minute=0, second=0, microsecond=0).timestamp()
        if after_ts > 0 and pub_ts + 60 < after_ts:
            continue
        return (
            {
                "title": "Federal Reserve issues FOMC statement",
                "link": url,
                "pub_ts": pub_ts,
                "category": "Monetary Policy",
                "source": "fed_url_probe",
            },
            tried,
        )
    return None, tried


def find_fomc_statement_for_event(
    *,
    event_id: str = "",
    announce_et: str = "",
    announce_ts: float = 0.0,
    after_ts: float = 0.0,
) -> tuple[Optional[dict[str, Any]], list[str]]:
    """Locate the FOMC statement for a scheduled event. Returns (item, tried_urls)."""
    tried: list[str] = []
    if announce_et:
        probed, tried = _probe_fomc_statement_urls(at_et=announce_et, after_ts=after_ts)
        if probed:
            return probed, tried
    item = find_latest_fomc_statement(after_ts=after_ts)
    if item:
        return item, tried
    return None, tried


def find_latest_fomc_statement(*, after_ts: float = 0.0) -> Optional[dict[str, Any]]:
    """Latest FOMC statement from Fed RSS, else FOMC year index page."""
    for item in fetch_fed_rss_items():
        title = str(item.get("title") or "").lower()
        if "fomc statement" not in title and "issues fomc statement" not in title:
            continue
        if "minutes" in title or "projection" in title:
            continue
        pub = float(item.get("pub_ts") or 0)
        if after_ts > 0 and pub > 0 and pub + 60 < after_ts:
            continue
        return item
    return _latest_fomc_from_year_page(after_ts=after_ts)


def _latest_fomc_from_year_page(*, after_ts: float = 0.0) -> Optional[dict[str, Any]]:
    """Fallback: scrape Fed FOMC press index for the current year."""
    year = datetime.now(tz=_ET).year
    url = f"https://www.federalreserve.gov/newsevents/pressreleases/{year}-press-fomc.htm"
    try:
        html = _http_get_text(url)
    except Exception as exc:
        log.warning("[FED_FETCH] FOMC year page failed %s: %s", url, exc)
        return None
    links = re.findall(
        r'href="(/newsevents/pressreleases/(monetary\d+a)\.htm)"[^>]*>\s*<em>Federal Reserve issues FOMC statement</em>',
        html,
        re.IGNORECASE,
    )
    if not links:
        return None
    rel, slug = links[0]
    full = f"https://www.federalreserve.gov{rel}"
    pub_ts = 0.0
    m = re.search(r"monetary(\d{4})(\d{2})(\d{2})", slug)
    if m:
        try:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            pub_ts = datetime(y, mo, d, 14, 0, tzinfo=_ET).timestamp()
        except ValueError:
            pub_ts = 0.0
    if after_ts > 0 and pub_ts > 0 and pub_ts + 60 < after_ts:
        return None
    return {
        "title": "Federal Reserve issues FOMC statement",
        "link": full,
        "pub_ts": pub_ts,
        "category": "Monetary Policy",
        "source": "fed_year_page",
    }


def _rate_token_to_float(token: str) -> Optional[float]:
    t = token.strip().lower()
    for ch in ("\u2011", "\u2010", "\u2012", "\u2013", "\u2014"):
        t = t.replace(ch, "-")
    m = re.fullmatch(r"(\d+)-(\d)/(\d)", t)
    if m:
        return int(m.group(1)) + int(m.group(2)) / int(m.group(3))
    m = re.fullmatch(r"(\d+)/(\d)", t)
    if m:
        return int(m.group(1)) / int(m.group(2))
    try:
        return float(t)
    except ValueError:
        return None


def _normalize_rate_text(raw: str) -> str:
    s = raw.strip().lower().replace("percent", "").replace("%", "").strip()
    m = re.search(r"([\d\-/]+)\s+to\s+([\d\-/]+)", s)
    if not m:
        return re.sub(r"\s+", "", s)
    lo = _rate_token_to_float(m.group(1))
    hi = _rate_token_to_float(m.group(2))
    if lo is None or hi is None:
        return s
    return f"{lo:.2f}-{hi:.2f}"


def _clean_statement_text(text: str) -> str:
    t = text or ""
    for ch in ("\u2011", "\u2010", "\u2012", "\u2013", "\u2014", "\u2212"):
        t = t.replace(ch, "-")
    return re.sub(r"\s+", " ", t).strip()


def parse_fomc_statement_text(text: str) -> dict[str, Any]:
    """Parse official FOMC statement body for action, rate range, guidance."""
    t = _clean_statement_text(text)
    low = t.lower()

    action = "hold"
    bps_change = 0
    if re.search(
        r"decided to (?:lower|reduce|decrease) the target range",
        low,
    ):
        action = "cut"
        bps_change = -25
    elif re.search(r"decided to increase the target range", low):
        action = "hike"
        bps_change = 25
    elif re.search(r"maintain the target range", low):
        action = "hold"
        bps_change = 0

    bps_m = re.search(r"(?:increase|decrease|lower|reduce)[^\d]{0,40}(\d+)\s*basis\s*point", low)
    if bps_m:
        n = int(bps_m.group(1))
        bps_change = n if action == "hike" else -n if action == "cut" else 0

    rate_range = ""
    rate_m = re.search(
        r"target range for the federal funds rate at ([^.]{5,80}?)\.",
        t,
        re.IGNORECASE,
    )
    if rate_m:
        rate_range = _normalize_rate_text(rate_m.group(1))

    hawkish_kw = (
        "inflation remains elevated",
        "inflation has moved up",
        "higher inflation",
        "upside risks to inflation",
        "restrictive",
        "not appropriate to reduce",
        "further increases",
        "higher for longer",
    )
    dovish_kw = (
        "downside risks",
        "easing of policy",
        "reduce the target range",
        "lower the target range",
        "disinflation",
        "appropriate to lower",
        "cuts in the target range",
    )
    h_score = sum(1 for k in hawkish_kw if k in low)
    d_score = sum(1 for k in dovish_kw if k in low)
    if action == "cut":
        guidance = "dovish"
    elif action == "hike":
        guidance = "hawkish"
    elif h_score > d_score:
        guidance = "hawkish"
    elif d_score > h_score:
        guidance = "dovish"
    else:
        guidance = "neutral"

    crypto_bias = _crypto_bias_from_action(action, guidance)
    return {
        "action": action,
        "bps_change": bps_change,
        "rate_range": rate_range,
        "guidance": guidance,
        "crypto_bias": crypto_bias,
        "statement_excerpt": t[:400],
    }


def _crypto_bias_from_action(action: str, guidance: str) -> str:
    if action == "cut":
        return "bullish"
    if action == "hike":
        return "bearish"
    if guidance == "hawkish":
        return "bearish"
    if guidance == "dovish":
        return "bullish"
    return "neutral"


def fetch_fomc_statement_html(url: str) -> str:
    try:
        html = _http_get_text(url)
    except Exception as exc:
        log.warning("[FED_FETCH] statement HTML failed %s: %s", url, exc)
        return ""
    if not html:
        return ""
    # Press release body is in #article or col-xs-12 col-sm-8 col-md-8
    for pat in (
        r'<div[^>]*id="article"[^>]*>(.*?)</div>\s*<div class="col[^"]*footer',
        r'<div[^>]*class="[^"]*col-sm-8[^"]*"[^>]*>(.*?)</div>\s*</div>\s*</div>',
    ):
        m = re.search(pat, html, re.DOTALL | re.IGNORECASE)
        if m:
            body = re.sub(r"<[^>]+>", " ", m.group(1))
            return re.sub(r"\s+", " ", body).strip()
    body = re.sub(r"<script[^>]*>.*?</script>", " ", html, flags=re.DOTALL | re.IGNORECASE)
    body = re.sub(r"<style[^>]*>.*?</style>", " ", body, flags=re.DOTALL | re.IGNORECASE)
    body = re.sub(r"<[^>]+>", " ", body)
    return re.sub(r"\s+", " ", body).strip()


def fetch_news_headlines(*, query: str = "FOMC Federal Reserve rate decision", limit: int = 8) -> list[dict[str, Any]]:
    """Google News RSS — international headlines (cached, short timeout)."""
    import urllib.parse

    now = time.time()
    cache_key = f"{query}|{limit}"
    if (
        _NEWS_HEADLINES_CACHE.get("key") == cache_key
        and now - float(_NEWS_HEADLINES_CACHE.get("ts") or 0) < _NEWS_HEADLINES_TTL_S
    ):
        cached = _NEWS_HEADLINES_CACHE.get("items")
        if isinstance(cached, list):
            return list(cached)

    q = urllib.parse.quote(query)
    url = str(
        getattr(config, "FED_MACRO_NEWS_RSS_URL", "")
        or f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
    )
    try:
        raw = _http_get_text(url, timeout=_NEWS_RSS_TIMEOUT_S)
        root = ET.fromstring(raw)
    except Exception as exc:
        log.warning("[FED_FETCH] news RSS failed: %s", exc)
        stale = _NEWS_HEADLINES_CACHE.get("items")
        if isinstance(stale, list) and stale:
            return list(stale)
        return []
    out: list[dict[str, Any]] = []
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        if not title:
            continue
        out.append({"title": title, "link": link, "pub": pub})
        if len(out) >= limit:
            break
    _NEWS_HEADLINES_CACHE.update({"ts": now, "key": cache_key, "items": out})
    return out


def parse_news_headline_bias(headlines: list[dict[str, Any]]) -> dict[str, Any]:
    """Infer action from English headlines (Reuters/Bloomberg/CNBC style)."""
    cuts = hikes = holds = 0
    samples: list[str] = []
    for h in headlines:
        t = str(h.get("title") or "").lower()
        if not t:
            continue
        samples.append(str(h.get("title") or "")[:120])
        if any(x in t for x in ("cuts rate", "rate cut", "lowers rate", "reduces rate", "25bp cut", "50bp cut")):
            cuts += 1
        elif any(x in t for x in ("hikes rate", "rate hike", "raises rate", "increases rate", "25bp hike")):
            hikes += 1
        elif any(
            x in t
            for x in (
                "holds rate",
                "keeps rate",
                "unchanged",
                "maintains rate",
                "leaves rate",
                "steady",
                "no change",
            )
        ):
            holds += 1
    if cuts > hikes and cuts >= holds:
        return {"action": "cut", "confidence": cuts, "headlines": samples[:5]}
    if hikes > cuts and hikes >= holds:
        return {"action": "hike", "confidence": hikes, "headlines": samples[:5]}
    if holds > 0:
        return {"action": "hold", "confidence": holds, "headlines": samples[:5]}
    return {"action": "", "confidence": 0, "headlines": samples[:5]}


def fetch_yfinance_context(*, hours: int = 6) -> dict[str, Any]:
    """BTC + 10Y move over recent hours (optional — needs yfinance)."""
    out: dict[str, Any] = {"available": False}
    try:
        import yfinance as yf
    except ImportError:
        out["error"] = "yfinance_not_installed"
        return out

    def _pct_move(symbol: str) -> Optional[float]:
        try:
            hist = yf.Ticker(symbol).history(period="2d", interval="1h")
            if hist is None or hist.empty:
                return None
            tail = hist.tail(max(2, min(len(hist), hours + 1)))
            if len(tail) < 2:
                return None
            a = float(tail["Close"].iloc[0])
            b = float(tail["Close"].iloc[-1])
            if a <= 0:
                return None
            return (b - a) / a * 100.0
        except Exception:
            return None

    btc_pct = _pct_move("BTC-USD")
    tnx_pct = _pct_move("^TNX")
    out.update(
        {
            "available": btc_pct is not None or tnx_pct is not None,
            "btc_pct": round(btc_pct, 3) if btc_pct is not None else None,
            "tnx_pct": round(tnx_pct, 3) if tnx_pct is not None else None,
            "hours": hours,
        }
    )
    if btc_pct is not None:
        if btc_pct >= 1.5:
            out["market_crypto_bias"] = "bullish"
        elif btc_pct <= -1.5:
            out["market_crypto_bias"] = "bearish"
        else:
            out["market_crypto_bias"] = "neutral"
    return out


def fetch_provisional_outcome_from_news(
    *,
    event_id: str,
    announce_et: str = "",
) -> Optional[dict[str, Any]]:
    """When Fed HTML not yet up — infer from headlines + yfinance only."""
    headlines = fetch_news_headlines(
        query="FOMC Federal Reserve rate decision today"
    )
    news = parse_news_headline_bias(headlines)
    if not news.get("action"):
        return None
    yf_ctx = fetch_yfinance_context()
    action = str(news["action"])
    guidance = "neutral"
    if action == "hold":
        guidance = "hawkish" if yf_ctx.get("market_crypto_bias") == "bearish" else "dovish" if yf_ctx.get("market_crypto_bias") == "bullish" else "neutral"
    crypto_bias = _crypto_bias_from_action(action, guidance)
    if yf_ctx.get("market_crypto_bias") and yf_ctx["market_crypto_bias"] != "neutral":
        crypto_bias = str(yf_ctx["market_crypto_bias"])
    ann = _parse_at_et(announce_et)
    return {
        "event_id": event_id,
        "recorded_at": datetime.now(tz=_WIB).isoformat(),
        "announce_et": ann.strftime("%Y-%m-%dT%H:%M:%S") if ann else "",
        "action": action,
        "bps_change": -25 if action == "cut" else 25 if action == "hike" else 0,
        "rate_range": "",
        "guidance": guidance,
        "crypto_bias": crypto_bias,
        "reaction_hours": float(getattr(config, "FED_MACRO_REACTION_HOURS", 48) or 48),
        "summary": f"PROVISIONAL from news: Fed {action.upper()}; headlines={news.get('confidence', 0)}",
        "source": "google_news+yfinance",
        "provisional": True,
        "news_headlines": news.get("headlines") or [],
        "yfinance": yf_ctx,
        "fetched_at": time.time(),
        "auto_fetched": True,
    }


def fetch_fomc_outcome(
    *,
    event_id: str = "",
    announce_after_ts: float = 0.0,
    announce_et: str = "",
    allow_provisional: bool = False,
) -> Optional[dict[str, Any]]:
    """
    Aggregate Fed statement + news + yfinance into one outcome row.

    Returns None if no fresh FOMC statement found after ``announce_after_ts``.
    """
    if not auto_fetch_enabled():
        return None

    rss_item, _tried = find_fomc_statement_for_event(
        event_id=event_id,
        announce_et=announce_et,
        after_ts=announce_after_ts,
    )
    if not rss_item or not rss_item.get("link"):
        if allow_provisional and event_id:
            return fetch_provisional_outcome_from_news(
                event_id=event_id, announce_et=announce_et
            )
        return None

    body = fetch_fomc_statement_html(str(rss_item["link"]))
    if len(body) < 80:
        log.warning("[FED_FETCH] statement body too short from %s", rss_item.get("link"))
        return None

    parsed = parse_fomc_statement_text(body)
    headlines = fetch_news_headlines()
    news = parse_news_headline_bias(headlines)
    yf_ctx = fetch_yfinance_context()

    sources = [
        str(
            rss_item.get("source")
            or ("fed_rss" if rss_item.get("source") != "fed_year_page" else "fed_year_page")
        )
    ]
    summary_parts = [
        f"Fed {parsed['action'].upper()}",
        parsed.get("rate_range") or "rate n/a",
        f"guidance={parsed.get('guidance')}",
    ]

    if news.get("action") and news["action"] != parsed["action"]:
        summary_parts.append(f"news suggests {news['action']} (headline mismatch)")
        sources.append("news_warn")
    elif news.get("action"):
        sources.append("google_news")

    crypto_bias = str(parsed.get("crypto_bias") or "neutral")
    if yf_ctx.get("available") and yf_ctx.get("market_crypto_bias"):
        mkt = str(yf_ctx["market_crypto_bias"])
        sources.append("yfinance")
        summary_parts.append(f"BTC {yf_ctx.get('btc_pct'):+.2f}% ({yf_ctx.get('hours', 6)}h)")
        if mkt != "neutral" and crypto_bias == "neutral":
            crypto_bias = mkt

    pub_ts = float(rss_item.get("pub_ts") or time.time())
    pub_et = datetime.fromtimestamp(pub_ts, tz=timezone.utc).astimezone(_ET)
    return {
        "event_id": event_id or f"fomc-{pub_et.strftime('%Y-%m')}",
        "recorded_at": datetime.now(tz=_WIB).isoformat(),
        "announce_et": pub_et.strftime("%Y-%m-%dT%H:%M:%S"),
        "action": parsed["action"],
        "bps_change": int(parsed.get("bps_change") or 0),
        "rate_range": parsed.get("rate_range") or "",
        "guidance": parsed.get("guidance") or "neutral",
        "crypto_bias": crypto_bias,
        "reaction_hours": float(getattr(config, "FED_MACRO_REACTION_HOURS", 48) or 48),
        "summary": "; ".join(summary_parts),
        "source": "+".join(sources),
        "fed_link": rss_item.get("link"),
        "fed_title": rss_item.get("title"),
        "news_headlines": news.get("headlines") or [],
        "yfinance": yf_ctx,
        "fetched_at": time.time(),
        "auto_fetched": True,
    }


def _outcomes_path() -> Path:
    rel = str(getattr(config, "FED_MACRO_OUTCOMES_PATH", "") or "data/fed_macro_outcomes.json")
    p = Path(rel)
    return p if p.is_absolute() else _REPO_ROOT / p


def _atomic_write_outcomes(data: dict[str, Any]) -> bool:
    path = _outcomes_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import tempfile

        fd, tmp = tempfile.mkstemp(prefix=".fed_outcomes_", suffix=".json", dir=str(path.parent))
        try:
            with open(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.write("\n")
            import os

            os.replace(tmp, path)
            return True
        finally:
            if Path(tmp).exists():
                try:
                    Path(tmp).unlink()
                except OSError:
                    pass
    except OSError as exc:
        log.warning("[FED_FETCH] outcomes write failed: %s", exc)
        return False


def refresh_fed_outcome(
    event_id: str,
    *,
    announce_ts: float = 0.0,
    announce_et: str = "",
    force: bool = False,
    now: Optional[float] = None,
) -> dict[str, Any]:
    """
    Fetch + persist outcome for one scheduled event.

    Always returns a status dict (never bare None) for CLI / dashboard use.
    """
    now_ts = float(now or time.time())
    ann_dt = (
        datetime.fromtimestamp(announce_ts, tz=_ET)
        if announce_ts > 0
        else _parse_at_et(announce_et)
    )
    ann_wib = (
        ann_dt.astimezone(_WIB).strftime("%Y-%m-%d %H:%M WIB") if ann_dt else ""
    )
    if not auto_fetch_enabled():
        return {
            "ok": False,
            "status": "disabled",
            "message": "FED_MACRO_AUTO_FETCH_ENABLED=0",
            "event_id": event_id,
        }
    if announce_ts > 0 and now_ts < announce_ts - 300:
        mins = round((announce_ts - now_ts) / 60.0, 1)
        return {
            "ok": False,
            "status": "too_early",
            "message": f"Pengumuman Fed belum dimulai — tunggu ~{mins} menit",
            "event_id": event_id,
            "announce_at_wib": ann_wib,
            "minutes_until": mins,
            "hint": "Gunakan --dry untuk preview statement FOMC terakhir yang sudah rilis",
        }

    row = maybe_refresh_outcome_for_event(
        event_id,
        announce_ts=announce_ts,
        announce_et=announce_et,
        now=now_ts,
        force=force,
    )
    if row:
        return {
            "ok": True,
            "status": "provisional" if row.get("provisional") else "ok",
            "message": "Outcome tersimpan" if not row.get("provisional") else "Outcome provisional (belum ada HTML Fed resmi)",
            "event_id": event_id,
            "outcome": row,
        }

    _, tried = find_fomc_statement_for_event(
        event_id=event_id,
        announce_et=announce_et,
        after_ts=max(0.0, announce_ts - 3600),
    )
    return {
        "ok": False,
        "status": "not_published",
        "message": "Statement FOMC belum tersedia di federalreserve.gov — coba lagi 5–15 menit setelah jam pengumuman",
        "event_id": event_id,
        "announce_at_wib": ann_wib,
        "tried_urls": tried[-6:],
        "hint": "Bot akan retry otomatis; atau jalankan perintah yang sama lagi dengan --force",
    }


def maybe_refresh_outcome_for_event(
    event_id: str,
    *,
    announce_ts: float,
    announce_et: str = "",
    now: Optional[float] = None,
    force: bool = False,
) -> Optional[dict[str, Any]]:
    """
    After FOMC announce time, fetch official sources and persist to outcomes JSON.

    Skips if refreshed within FED_MACRO_FETCH_MIN_INTERVAL_S unless ``force``.
    """
    if not auto_fetch_enabled():
        return None
    now_ts = float(now or time.time())
    if now_ts < announce_ts - 300:
        return None

    min_iv = float(getattr(config, "FED_MACRO_FETCH_MIN_INTERVAL_S", 900) or 900)
    cache_key = str(event_id)
    if (
        not force
        and _FETCH_CACHE.get("event_id") == cache_key
        and now_ts - float(_FETCH_CACHE.get("ts") or 0) < min_iv
        and _FETCH_CACHE.get("outcome")
    ):
        return _FETCH_CACHE.get("outcome")

    path = _outcomes_path()
    existing: dict[str, Any] = {}
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            existing = raw.get("outcomes") if isinstance(raw, dict) else {}
        except (OSError, json.JSONDecodeError):
            existing = {}
    if not isinstance(existing, dict):
        existing = {}

    row = existing.get(event_id) if isinstance(existing.get(event_id), dict) else {}
    if (
        not force
        and row.get("auto_fetched")
        and float(row.get("fetched_at") or 0) > announce_ts
        and now_ts - float(row.get("fetched_at") or 0) < min_iv
    ):
        _FETCH_CACHE.update({"ts": now_ts, "event_id": cache_key, "ok": True, "outcome": row})
        return row

  # Keep recent manual rows during the first hour after announce unless force
    if row and not row.get("auto_fetched") and not force:
        manual_at = row.get("recorded_at") or ""
        if manual_at and now_ts < announce_ts + 3600:
            return row

    if not announce_et and announce_ts > 0:
        announce_et = datetime.fromtimestamp(announce_ts, tz=_ET).strftime("%Y-%m-%dT%H:%M:%S")

    fetched = fetch_fomc_outcome(
        event_id=event_id,
        announce_after_ts=announce_ts - 3600 if announce_ts > 0 else 0.0,
        announce_et=announce_et,
        allow_provisional=now_ts >= announce_ts + 120 if announce_ts > 0 else False,
    )
    if not fetched:
        return row if row else None

    existing[event_id] = fetched
    payload = {
        "version": 1,
        "comment": "Auto + manual FOMC outcomes. auto_fetched rows refresh from Fed RSS/news/yfinance.",
        "outcomes": existing,
        "last_auto_fetch": datetime.now(tz=_WIB).isoformat(),
    }
    if _atomic_write_outcomes(payload):
        log.info(
            "[FED_FETCH] outcome saved event=%s action=%s bias=%s sources=%s",
            event_id,
            fetched.get("action"),
            fetched.get("crypto_bias"),
            fetched.get("source"),
        )
        _FETCH_CACHE.update({"ts": now_ts, "event_id": cache_key, "ok": True, "outcome": fetched})
        return fetched
    return fetched
