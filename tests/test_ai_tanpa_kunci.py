"""Pembeli tanpa kunci AI: tidak ada data yang dikirim ke layanan AI cloud."""
from __future__ import annotations

import urllib.request

from core.brain import orchestrator as o


def test_tanpa_kunci_tidak_menghubungi_cloud(monkeypatch):
    dihubungi = []

    def palsu(req, *a, **k):
        dihubungi.append(getattr(req, "full_url", req))
        raise OSError("tanpa jaringan")

    monkeypatch.setattr(urllib.request, "urlopen", palsu)
    monkeypatch.setattr(o, "OLLAMA_CLOUD_KEY", "")
    monkeypatch.setattr(o, "OLLAMA_CLOUD_URL", "https://ollama.com")
    monkeypatch.setattr(o, "_avail_cache", {"nilai": None, "ts": 0})
    assert o._call_llm("https://ollama.com", "m", "data pasar") is None
    assert o.is_available() is False
    assert not [u for u in dihubungi if "ollama.com" in str(u)]
