#!/usr/bin/env python3
"""
PAIR MANAGEMENT — Karantina bersyarat + New pair discovery.

1. QUARANTINE: LLM bisa karantina pair yang berulang rugi
   - Maks 3 pair di karantina
   - Auto-release setelah 3 hari
   - LLM bisa override kalau ada alasan kuat
   - Tidak pernah blokir total — hanya warning

2. NEW PAIR DISCOVERY: LLM bisa lihat pair baru di Bybit
   - Pair dengan volume tinggi + tidak di universe
   - LLM bisa suggest masuk universe
"""
import json
import time
import logging
from pathlib import Path
from core.exchange import wilayah

log = logging.getLogger(__name__)

DATA_DIR = Path("data/brain")
QUARANTINE_FILE = DATA_DIR / "quarantine.json"
DISCOVERY_FILE = DATA_DIR / "new_pair_discovery.json"

MAX_QUARANTINE = 3
QUARANTINE_DAYS = 3


def _load_quarantine() -> dict:
    try:
        if QUARANTINE_FILE.exists():
            return json.loads(QUARANTINE_FILE.read_text())
    except Exception:
        pass
    return {"pairs": {}, "last_updated": 0}


def _save_quarantine(data: dict):
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        data["last_updated"] = time.time()
        QUARANTINE_FILE.write_text(json.dumps(data, indent=2))
    except Exception as e:
        log.warning("[QUARANTINE] save error: %s", e)


def quarantine_pair(pair: str, reason: str, llm_override: bool = False) -> dict:
    """Quarantine a repeat loser pair.
    
    Args:
        pair: e.g. "AAVE/USDT"
        reason: why quarantine
        llm_override: if True, LLM can force quarantine even if full
    
    Returns:
        {ok: bool, message: str, quarantine: {...}}
    """
    data = _load_quarantine()
    pairs = data.get("pairs", {})

    # Check if already quarantined
    if pair in pairs:
        entry = pairs[pair]
        entry["reason"] = reason  # Update reason
        entry["updated_at"] = time.time()
        _save_quarantine(data)
        return {"ok": True, "message": f"{pair} sudah di karantina", "quarantine": entry}

    # Check max
    if len(pairs) >= MAX_QUARANTINE and not llm_override:
        oldest = min(pairs.items(), key=lambda x: x[1].get("quarantined_at", 0))
        return {
            "ok": False,
            "message": f"Karantina penuh ({len(pairs)}/{MAX_QUARANTINE}). Hapus {oldest[0]} dulu atau gunakan override.",
            "quarantine": {}
        }

    # Add to quarantine
    entry = {
        "pair": pair,
        "reason": reason,
        "quarantined_at": time.time(),
        "expires_at": time.time() + (QUARANTINE_DAYS * 86400),
        "llm_override": llm_override,
    }
    pairs[pair] = entry
    data["pairs"] = pairs
    _save_quarantine(data)

    log.info("[QUARANTINE] %s ditambahkan: %s", pair, reason)
    return {"ok": True, "message": f"{pair} masuk karantina ({QUARANTINE_DAYS} hari)", "quarantine": entry}


def release_pair(pair: str) -> dict:
    """Release a pair from quarantine."""
    data = _load_quarantine()
    pairs = data.get("pairs", {})

    if pair not in pairs:
        return {"ok": False, "message": f"{pair} tidak di karantina"}

    del pairs[pair]
    data["pairs"] = pairs
    _save_quarantine(data)

    log.info("[QUARANTINE] %s dilepas", pair)
    return {"ok": True, "message": f"{pair} dilepas dari karantina"}


def is_quarantined(pair: str) -> bool:
    """Check if pair is currently quarantined."""
    data = _load_quarantine()
    pairs = data.get("pairs", {})

    if pair not in pairs:
        return False

    entry = pairs[pair]
    # Auto-release expired
    if time.time() > entry.get("expires_at", 0):
        release_pair(pair)
        return False

    return True


def get_quarantine_context() -> str:
    """Get quarantine context for LLM prompt."""
    data = _load_quarantine()
    pairs = data.get("pairs", {})

    if not pairs:
        return ""

    # Auto-release expired
    now = time.time()
    expired = [p for p, e in pairs.items() if now > e.get("expires_at", 0)]
    for p in expired:
        release_pair(p)
        pairs.pop(p, None)

    if not pairs:
        return ""

    lines = [f"KARANTINA ({len(pairs)}/{MAX_QUARANTINE}):"]
    for pair, entry in pairs.items():
        reason = entry.get("reason", "?")
        expires = entry.get("expires_at", 0)
        days_left = (expires - now) / 86400
        lines.append(f"  {pair}: {reason} (sisa {days_left:.1f} hari)")

    lines.append(f"  → Maks {MAX_QUARANTINE} pair. Override: quarantine_pair(pair, reason, llm_override=True)")
    return "\n".join(lines)


# === NEW PAIR DISCOVERY ===

def discover_new_pairs(min_volume: float = 500000, min_change: float = 3.0) -> list[dict]:
    """Find interesting pairs on Bybit not in current universe."""
    try:
        import ccxt
        from core.analysis.market_scanner import get_tradeable_pairs

        universe = set(get_tradeable_pairs())

        ex = ccxt.bybit(wilayah.opsi_ccxt())
        markets = ex.load_markets()
        usdt_pairs = [s for s in markets if s.endswith("/USDT") and markets[s].get("active")]

        new_pairs = [p for p in usdt_pairs if p not in universe]

        # Fetch tickers
        tickers = ex.fetch_tickers(new_pairs[:150])

        interesting = []
        for p in new_pairs[:150]:
            t = tickers.get(p, {})
            vol = t.get("quoteVolume", 0) or 0
            change = t.get("percentage", 0) or 0
            price = t.get("last", 0) or 0

            if vol >= min_volume and abs(change) >= min_change:
                interesting.append({
                    "pair": p,
                    "volume_24h": vol,
                    "change_24h": change,
                    "price": price,
                    "discovered_at": time.time(),
                })

        interesting.sort(key=lambda x: x["volume_24h"], reverse=True)

        # Save
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        DISCOVERY_FILE.write_text(json.dumps({
            "updated_at": time.time(),
            "pairs": interesting[:20],
        }, indent=2))

        return interesting[:20]

    except Exception as e:
        log.warning("[DISCOVERY] error: %s", e)
        return []


def get_discovery_context(max_age_hours: float = 24) -> str:
    """Get new pair discovery context for LLM prompt."""
    try:
        if not DISCOVERY_FILE.exists():
            return ""

        data = json.loads(DISCOVERY_FILE.read_text())
        age_h = (time.time() - data.get("updated_at", 0)) / 3600

        if age_h > max_age_hours:
            return ""

        pairs = data.get("pairs", [])
        if not pairs:
            return ""

        lines = [f"PAIR BARU DI BYBIT ({len(pairs)} ditemukan, {age_h:.0f}j lalu):"]
        for p in pairs[:10]:
            vol = p.get("volume_24h", 0)
            ch = p.get("change_24h", 0)
            symbol = "+" if ch > 0 else ""
            lines.append(f"  {p['pair']}: vol=${vol:,.0f} change={symbol}{ch:.1f}% price={p.get('price',0)}")
        lines.append("  → Tidak di universe bot. LLM bisa suggest masuk jika potensial.")
        return "\n".join(lines)
    except Exception:
        return ""