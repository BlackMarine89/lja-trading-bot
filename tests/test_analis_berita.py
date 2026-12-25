import json
import time

from core.brain import analis_berita as ab
from core.brain import gemini_cadangan as gc


def _siap(tmp_path, monkeypatch, jawaban):
    now = time.time()
    items = tmp_path / "items.jsonl"
    rows = [{"id": "a", "title": "Hackers drain $40M from Aave lending pool in exploit", "published_at": now - 3600, "category": "SECURITY", "impact": "HIGH"},
            {"id": "b", "title": "XRP ETF inflows hit record", "published_at": now - 7200, "category": "ETF", "impact": "HIGH"},
            {"id": "c", "title": "Fed holds rates steady", "published_at": now - 1800, "category": "MACRO", "impact": "HIGH"}]
    items.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(ab, "ITEMS", items)
    monkeypatch.setattr(ab, "CACHE", tmp_path / "c.json")
    monkeypatch.setattr(ab, "_IDX", {"t": 0.0, "items": []})
    monkeypatch.setattr(ab, "aktif", lambda: True)
    monkeypatch.setattr(gc, "panggil", lambda *a, **k: json.dumps(jawaban))


def test_blokir_hack_didukung_judul(tmp_path, monkeypatch):
    _siap(tmp_path, monkeypatch, {"pairs": [
        {"pair": "AAVE/USDT", "sentimen": "bearish", "risiko": "tinggi", "peristiwa": "exploit", "judul": [1], "alasan": "pool dieksploitasi"},
        {"pair": "XRP/USDT", "sentimen": "bullish", "risiko": "rendah", "peristiwa": "tidak_ada", "judul": [2], "alasan": "arus ETF"}],
        "makro": {"sentimen": "netral", "ringkas": "Fed menahan suku bunga", "judul": [3]}})
    assert ab.blokir(["AAVE/USDT", "XRP/USDT"]) == {"AAVE/USDT": "berita serius (exploit): Hackers drain $40M from Aave lending pool in exploit"}
    t = ab.blok_ketua(["AAVE/USDT", "XRP/USDT"])
    assert "ENTRY DIBLOKIR" in t and "XRP/USDT: sentimen bullish" in t and "Fed menahan" in t


def test_klaim_berat_tanpa_judul_diturunkan(tmp_path, monkeypatch):
    _siap(tmp_path, monkeypatch, {"pairs": [{"pair": "SOL/USDT", "sentimen": "bearish", "risiko": "tinggi", "peristiwa": "hack", "judul": [], "alasan": "karangan"}]})
    h = ab.nilai(["SOL/USDT"])
    assert h["SOL/USDT"]["risiko"] == "sedang" and not h["SOL/USDT"]["blokir"]   # tidak ada judul pendukung -> tidak boleh memblokir


def test_cocok_simbol():
    assert ab._cocok("AAVE", "Hackers drain Aave pool") and ab._cocok("XRP", "XRP ETF") and not ab._cocok("OP", "operators shut down")
