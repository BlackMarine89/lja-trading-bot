"""Analis Berita (Gemini, tier gratis) — 19 Okt 2026, arahan Pemilik: manfaatkan keunggulan Gemini sebagai anggota tim.

Google Search grounding tidak tersedia di tier gratis, jadi Gemini TIDAK mencari sendiri: ia membaca berita yang SUDAH dikumpulkan bot
(core/news_intelligence -> data/ops/news_intelligence_items.jsonl, ±4.700 berita unik/48 jam dari CoinDesk, Cointelegraph, The Block, dst.).
  * per kandidat: judul berita 48 jam yang menyebut koin itu (maks 6) + berita makro berdampak tinggi 12 jam;
  * SATU panggilan untuk semua kandidat yang belum di-cache (cache 2 jam per pair), kumpulan model "berita" (Flash-Lite);
  * anti-halusinasi: Gemini wajib menyebut nomor judul pendukung; risiko "tinggi" tanpa judul pendukung diturunkan ke "sedang";
  * hasil: baris "BERITA" untuk Ketua, dan BLOKIR entry bila peristiwa serius (hack/exploit/delisting/insolvensi) didukung judul.
Gagal/kuota habis -> tidak ada blokir, tidak ada baris (bot jalan seperti biasa). BERITA_MODE=off mematikan.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path

log = logging.getLogger("analis_berita")
_REPO = Path(__file__).resolve().parents[2]
ITEMS = Path(os.environ.get("BERITA_ITEMS", str(_REPO / "data/ops/news_intelligence_items.jsonl")))
CACHE = Path(os.environ.get("BERITA_CACHE", str(_REPO / "data/brain/berita_cache.json")))
_IDX: dict = {"t": 0.0, "items": []}
SERIUS = {"hack", "exploit", "delisting", "insolvensi"}
_KATA_SERIUS = {"hack": ("hack", "exploit", "breach", "stolen", "drain", "attack", "compromis"), "exploit": ("hack", "exploit", "breach", "stolen", "drain", "attack", "compromis"),
                "delisting": ("delist", "remov", "terminat"), "insolvensi": ("insolv", "bankrupt", "chapter 11")}


def judul_mendukung(peristiwa: str, judul: list) -> bool:
    """5 Nov 2026: Gemini pernah melabeli "Analyzing BNB's rebound" dan "Bitcoin slides below" sebagai hack; blokir wajib ada kata peristiwanya di judul."""
    return any(k in str(j).lower() for j in judul or [] for k in _KATA_SERIUS.get(peristiwa, ()))
NAMA = {"BTC": ["bitcoin"], "ETH": ["ethereum", "ether"], "SOL": ["solana"], "XRP": ["ripple"], "ADA": ["cardano"], "DOGE": ["dogecoin"],
        "AVAX": ["avalanche"], "LINK": ["chainlink"], "DOT": ["polkadot"], "LTC": ["litecoin"], "BCH": ["bitcoin cash"], "NEAR": ["near protocol"],
        "UNI": ["uniswap"], "AAVE": ["aave"], "ATOM": ["cosmos"], "TRX": ["tron"], "SUI": ["sui network", "sui blockchain"], "APT": ["aptos"],
        "INJ": ["injective"], "RENDER": ["render network", "render token"], "ENA": ["ethena"], "ONDO": ["ondo finance"], "HBAR": ["hedera"],
        "PEPE": ["pepe coin", "pepecoin"], "WLD": ["worldcoin", "world network"], "FIL": ["filecoin"], "ICP": ["internet computer"],
        "TIA": ["celestia"], "ARB": ["arbitrum"], "OP": ["optimism"], "TON": ["toncoin"], "HYPE": ["hyperliquid"], "TAO": ["bittensor"],
        "PENDLE": ["pendle"], "COMP": ["compound finance"], "MORPHO": ["morpho"], "STRK": ["starknet"], "ETC": ["ethereum classic"],
        "FET": ["fetch.ai", "artificial superintelligence alliance"], "RUNE": ["thorchain"], "ENS": ["ethereum name service"]}


def aktif() -> bool:
    if os.environ.get("BERITA_MODE", "on").strip().lower() == "off":
        return False
    try:
        from core.brain import gemini_cadangan as _gem
        return _gem.aktif()
    except Exception:                                              # noqa: BLE001
        return False


def _indeks() -> list[dict]:
    """Berita unik 48 jam (dibaca dari ekor berkas, disegarkan tiap 10 menit)."""
    if time.time() - _IDX["t"] < 600 and _IDX["items"]:
        return _IDX["items"]
    out, seen, t0 = [], set(), time.time() - 48 * 3600
    try:
        with ITEMS.open("rb") as f:
            f.seek(max(0, ITEMS.stat().st_size - 12 * 1024 * 1024))
            for ln in f:
                try:
                    d = json.loads(ln)
                    pub = float(d.get("published_at") or 0)
                except Exception:                                  # noqa: BLE001
                    continue
                if pub < t0 or d.get("id") in seen or not d.get("title"):
                    continue
                seen.add(d.get("id"))
                out.append({"t": pub, "judul": " ".join(str(d["title"]).split())[:160], "sumber": d.get("source_id"),
                            "kategori": d.get("category"), "dampak": d.get("impact"), "teks": (str(d["title"]) + " " + str(d.get("summary") or ""))})
    except OSError:
        return []
    out.sort(key=lambda x: -x["t"])
    _IDX.update(t=time.time(), items=out)
    return out


def _cocok(koin: str, teks: str) -> bool:
    if re.search(r"(?<![A-Za-z0-9$])\$?" + re.escape(koin) + r"(?![A-Za-z0-9])", teks) and len(koin) >= 3:
        return True                                                 # simbol huruf besar persis (BTC, XRP, AAVE); simbol 1-2 huruf tidak dipakai
    low = teks.lower()
    return any(n in low for n in NAMA.get(koin, []))


def judul_untuk(pair: str, maks: int = 6) -> list[dict]:
    koin = str(pair).split("/")[0].upper()
    resmi = []
    try:                                                           # pengumuman RESMI Bybit (delisting/listing) didahulukan
        from core.exchange import bybit_pengumuman as _bp
        resmi = [{"t": a["ts"], "judul": a["judul"], "sumber": "bybit_resmi", "kategori": "EXCHANGE", "dampak": "HIGH", "teks": a["judul"]}
                 for a in _bp.judul_untuk(pair)][:2]
    except Exception:                                              # noqa: BLE001
        pass
    return (resmi + [x for x in _indeks() if _cocok(koin, x["teks"])])[:maks]


def _makro(maks: int = 8) -> list[dict]:
    t0 = time.time() - 12 * 3600
    return [x for x in _indeks() if x["t"] >= t0 and x.get("dampak") in ("HIGH", "CRITICAL") and x.get("kategori") in ("MACRO", "REGULATION", "ETF")][:maks]


def _baca_cache() -> dict:
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _tulis_cache(c: dict) -> None:
    try:
        now = time.time()
        c = {k: v for k, v in c.items() if now - float(v.get("ts", 0)) < 6 * 3600}
        CACHE.write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


SYSTEM = ("Kamu Analis Berita di tim trading crypto. Kamu HANYA boleh memakai judul berita yang diberikan (bernomor). Jangan memakai pengetahuanmu sendiri "
          "tentang kejadian terkini dan jangan mengarang berita. Bila tidak ada judul tentang sebuah koin, sentimen='tidak_ada', risiko='rendah'. "
          "risiko='tinggi' HANYA untuk peristiwa serius yang spesifik pada koin itu dan didukung judul: hack/exploit, delisting, insolvensi/kebangkrutan, "
          "atau tindakan regulator langsung terhadap proyeknya. Unlock token besar / gugatan / masalah jaringan = 'sedang'. Rumor/opini/analisis harga = 'rendah'. "
          'Balas HANYA JSON: {"pairs":[{"pair":"X/USDT","sentimen":"bullish|bearish|netral|tidak_ada","risiko":"tinggi|sedang|rendah",'
          '"peristiwa":"hack|exploit|delisting|insolvensi|regulasi|unlock|listing|kemitraan|upgrade|lainnya|tidak_ada","judul":[nomor],"alasan":"maks 20 kata"}],'
          '"makro":{"sentimen":"bullish|bearish|netral","ringkas":"maks 25 kata","judul":[nomor]}}')


def nilai(pairs: list[str], arah: dict | None = None) -> dict[str, dict]:
    """Penilaian berita per pair (cache 2 jam). Satu panggilan Gemini untuk pair yang belum di-cache. Tidak melempar."""
    hasil: dict[str, dict] = {}
    if not aktif() or not pairs:
        return hasil
    from core.brain import gemini_cadangan as _gem
    cache, now = _baca_cache(), time.time()
    perlu = []
    for p in dict.fromkeys(str(x) for x in pairs):
        c = cache.get(p)
        if c and now - float(c.get("ts", 0)) < float(os.environ.get("BERITA_CACHE_JAM", "2") or 2) * 3600:
            hasil[p] = c
        else:
            perlu.append(p)
    if not perlu:
        return hasil
    nomor, baris, peta = 1, [], {}
    for p in perlu[:int(os.environ.get("BERITA_MAKS_PAIR", "6") or 6)]:
        js = judul_untuk(p)
        baris.append(f"\n{p}" + (f" (arah rencana: {arah.get(p)})" if arah and arah.get(p) else "") + ":")
        if not js:
            baris.append("  (tidak ada judul 48 jam)")
        for x in js:
            peta[nomor] = (p, x["judul"])
            jam = (now - x["t"]) / 3600
            baris.append(f"  [{nomor}] {jam:.0f} jam lalu, {x['sumber']}: {x['judul']}")
            nomor += 1
    mk = _makro()
    baris.append("\nMAKRO (dampak tinggi, 12 jam):")
    for x in mk:
        peta[nomor] = ("makro", x["judul"])
        baris.append(f"  [{nomor}] {x['judul']}")
        nomor += 1
    if not mk:
        baris.append("  (tidak ada)")
    prompt = "JUDUL BERITA (dikumpulkan bot dari RSS):" + "\n".join(baris) + "\n\nNilai setiap pair di atas."
    try:
        from core.brain.orchestrator import ekstrak_json
        teks = _gem.panggil(prompt, SYSTEM, "berita", float(os.environ.get("BERITA_TIMEOUT_S", "40") or 40))
        js = ekstrak_json(teks) if teks else None
    except Exception:                                              # noqa: BLE001
        log.debug("[BERITA] panggilan gagal", exc_info=True)
        js = None
    if not isinstance(js, dict):
        return hasil
    makro = js.get("makro") if isinstance(js.get("makro"), dict) else {}
    for x in js.get("pairs") or []:
        if not isinstance(x, dict) or str(x.get("pair")) not in perlu:
            continue
        p = str(x["pair"])
        dukung = [int(n) for n in (x.get("judul") or []) if str(n).isdigit() and int(n) in peta and peta[int(n)][0] == p]
        risiko = str(x.get("risiko") or "rendah").lower()
        peristiwa = str(x.get("peristiwa") or "tidak_ada").lower()
        if risiko == "tinggi" and not dukung:
            risiko = "sedang"                                       # anti-halusinasi: klaim berat wajib ada judulnya
        r = {"ts": now, "sentimen": str(x.get("sentimen") or "tidak_ada").lower(), "risiko": risiko, "peristiwa": peristiwa,
             "alasan": " ".join(str(x.get("alasan") or "").split())[:160], "judul": sorted((peta[n][1] for n in dukung), key=lambda j: not judul_mendukung(peristiwa, [j]))[:2],
             "n_judul": len([1 for v in peta.values() if v[0] == p]), "makro": str(makro.get("sentimen") or "")[:10],
             "makro_ringkas": " ".join(str(makro.get("ringkas") or "").split())[:180], "model": _gem._TERAKHIR.get("model", "")}
        r["blokir"] = r["risiko"] == "tinggi" and r["peristiwa"] in SERIUS and judul_mendukung(peristiwa, [peta[n][1] for n in dukung])
        hasil[p] = cache[p] = r
    _tulis_cache(cache)
    log.info("[BERITA] %d pair dinilai Gemini (%s): %s", len(hasil), _gem._TERAKHIR.get("model", ""),
             {p: f"{v['sentimen']}/{v['risiko']}" for p, v in hasil.items()})
    return hasil


def baris(p: str, r: dict) -> str:
    if not r:
        return ""
    if r.get("sentimen") == "tidak_ada" and r.get("risiko") == "rendah":
        return f"- {p}: tidak ada berita 48 jam"
    j = (" | judul: \"" + r["judul"][0][:110] + "\"") if r.get("judul") else ""
    return f"- {p}: sentimen {r['sentimen']}, risiko {r['risiko']} ({r['peristiwa']}) — {r['alasan']}{j}" + (" ⛔ ENTRY DIBLOKIR" if r.get("blokir") else "")


def blok_ketua(pairs: list[str], arah: dict | None = None) -> str:
    h = nilai(pairs, arah)
    if not h:
        return ""
    mk = next((v.get("makro_ringkas") for v in h.values() if v.get("makro_ringkas")), "")
    L = ["\nBERITA KANDIDAT (Analis Berita Gemini; HANYA dari judul RSS yang dikumpulkan bot, 48 jam):"] + [baris(p, h[p]) for p in pairs if p in h]
    if mk:
        L.append(f"- makro: {mk}")
    L.append("Berita adalah konteks, bukan sinyal: sentimen saja bukan alasan masuk/menolak; peristiwa serius (hack/delisting) diblokir otomatis.\n")
    return "\n".join(L)


def blokir(pairs: list[str]) -> dict[str, str]:
    """{pair: alasan} untuk entry yang harus dibatalkan karena peristiwa serius yang didukung judul berita."""
    out = {}
    for p, r in nilai(pairs).items():
        if r.get("blokir") and judul_mendukung(str(r.get("peristiwa")), r.get("judul")):   # cek ulang: isi cache lama belum memakai aturan judul
            out[p] = f"berita serius ({r['peristiwa']}): {(r.get('judul') or [''])[0][:100]}"
    return out
