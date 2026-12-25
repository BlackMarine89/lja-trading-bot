import io
import json
import urllib.error

from core.brain import gemini_cadangan as gc


def _siap(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMINI_MODE", "on")
    monkeypatch.setenv("GEMINI_API_KEY", "uji")
    monkeypatch.setenv("GEMINI_POOL_KETUA", "m1,m2")
    monkeypatch.setenv("GEMINI_MAKS_PER_MODEL", "2")
    monkeypatch.setenv("GEMINI_RPM", "6000")
    monkeypatch.setattr(gc, "BERKAS", tmp_path / "k.json")
    monkeypatch.setattr(gc, "_JEJAK", {})


def test_rotasi_saat_429_dan_batas_harian(monkeypatch, tmp_path):
    _siap(monkeypatch, tmp_path)
    dipanggil = []

    def palsu(req, timeout=0):
        m = req.full_url.split("/models/")[1].split(":")[0]
        dipanggil.append(m)
        if m == "m1":
            raise urllib.error.HTTPError(req.full_url, 429, "kuota", {}, io.BytesIO(b"{}"))
        return io.BytesIO(json.dumps({"candidates": [{"content": {"parts": [{"text": '{"ok":1}'}]}}], "usageMetadata": {"totalTokenCount": 9}}).encode())

    monkeypatch.setattr(gc.urllib.request, "urlopen", palsu)
    assert gc.panggil("p", "s", "ketua") == '{"ok":1}'
    assert dipanggil == ["m1", "m2"]                               # m1 kena 429 -> ditandai habis -> m2
    assert gc.pilih_model("ketua") == "m2"
    gc.panggil("p", "s", "ketua")                                  # m2 mencapai batas 2/hari
    assert gc.pilih_model("ketua") is None and gc.panggil("p", "s", "ketua") is None
    st = gc.status()
    assert st["ketua"]["tersedia"] == 0 and st["ketua"]["dipakai"] == 3


def test_mati_tanpa_kunci(monkeypatch, tmp_path):
    _siap(monkeypatch, tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "")
    assert not gc.aktif() and gc.panggil("p") is None


def test_batas_per_jenis_model(monkeypatch):
    monkeypatch.delenv("GEMINI_MAKS_PER_MODEL", raising=False)
    assert gc.batas("gemini-3.8-flash") == (20, 5.0)
    assert gc.batas("gemini-3.1-flash-lite") == (500, 15.0)
    assert gc.batas("gemma-4-31b-it") == (14400, 30.0)


def test_429_per_menit_hanya_jeda(monkeypatch, tmp_path):
    _siap(monkeypatch, tmp_path)
    monkeypatch.delenv("GEMINI_MAKS_PER_MODEL", raising=False)

    def palsu(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 429, "kuota", {}, io.BytesIO(b'{"error":{"details":[{"violations":[{"quotaId":"GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}]}]}}'))

    monkeypatch.setattr(gc.urllib.request, "urlopen", palsu)
    assert gc.panggil("p", "s", "ketua") is None
    st = gc._baca()["model"]["m1"]
    assert not st.get("habis") and st.get("jeda_sampai", 0) > 0     # per menit: jeda, BUKAN habis seharian
