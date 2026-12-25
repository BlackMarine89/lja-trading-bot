import asyncio

from core.brain import gemini_cadangan, mimo, nvidia_nim, rute_peran


def _pasang(monkeypatch, jawab: dict):
    """jawab: {'nvidia': teks, 'mimo': teks, 'gemini': teks}; '' = sumber penuh/gagal."""
    dipanggil = []

    async def nv(session, prompt, system, timeout=45.0, model_id=None, max_tokens=None):
        dipanggil.append("nvidia:" + str(model_id))
        return jawab.get("nvidia", ""), model_id

    async def mm(prompt, system, timeout=90.0, model_id=None):
        dipanggil.append("mimo:" + str(model_id))
        return jawab.get("mimo", "")

    async def gm(session, prompt, system="", peran="tim", timeout=45.0):
        dipanggil.append("gemini")
        return jawab.get("gemini", ""), "gemini-x"

    monkeypatch.setattr(nvidia_nim, "panggil_async", nv)
    monkeypatch.setattr(nvidia_nim, "aktif", lambda: True)
    monkeypatch.setattr(mimo, "panggil_async", mm)
    monkeypatch.setattr(mimo, "aktif", lambda: True)
    monkeypatch.setattr(gemini_cadangan, "panggil_async", gm)
    monkeypatch.setattr(gemini_cadangan, "aktif", lambda: True)
    return dipanggil


def test_anggota_satu_divisi_mulai_dari_sumber_berbeda(monkeypatch):
    monkeypatch.delenv("RUTE_PERAN", raising=False)
    awal = {rute_peran.rantai("analis_pasar", "x", i)[0].split(":")[0] for i in range(3)}
    assert awal == {"nvidia", "mimo", "gemini"}


def test_sumber_penuh_dilewati_ke_sumber_lain(monkeypatch):
    monkeypatch.delenv("RUTE_PERAN", raising=False)
    dipanggil = _pasang(monkeypatch, {"nvidia": "", "mimo": '{"ok": true}'})
    r = asyncio.run(rute_peran.panggil(None, "analis_pasar", "deepseek", "p", "s", 30, indeks=0))
    assert r["ok"] and r["via"] == "mimo:mimo-v2.6-pro"
    assert dipanggil[0].startswith("nvidia:")


def test_semua_gagal_kembali_ke_jalur_lama(monkeypatch):
    monkeypatch.delenv("RUTE_PERAN", raising=False)
    _pasang(monkeypatch, {})
    assert asyncio.run(rute_peran.panggil(None, "penantang", "m", "p", "s", 30, indeks=0)) is None


def test_tidak_valid_lanjut_sumber_berikutnya(monkeypatch):
    monkeypatch.delenv("RUTE_PERAN", raising=False)
    _pasang(monkeypatch, {"mimo": "bukan json", "nvidia": '{"a": 1}'})
    r = asyncio.run(rute_peran.panggil(None, "penantang", "m", "p", "s", 30, indeks=0, valid=lambda x: x["response"].startswith("{")))
    assert r["via"].startswith("nvidia:")


def test_env_menimpa_dan_mode_off(monkeypatch):
    monkeypatch.setenv("RUTE_PERAN", "panel_posisi/gemma4:31b=gemini>mimo:mimo-v2.6-flash;penantang=mimo:mimo-v2.6-pro")
    assert rute_peran.rantai("panel_posisi", "gemma4:31b") == ["gemini", "mimo:mimo-v2.6-flash"]
    assert rute_peran.rantai("penantang", "apa", 1) == ["mimo:mimo-v2.6-pro"]
    assert rute_peran.rantai("divisi_lain", "x", 0) == []
    monkeypatch.setenv("RUTE_MODE", "off")
    assert rute_peran.rantai("penantang", "apa", 0) == []


def test_anggota_sendirian_bergiliran(monkeypatch):
    monkeypatch.delenv("RUTE_PERAN", raising=False)
    monkeypatch.delenv("RUTE_MODE", raising=False)
    awal = [rute_peran.rantai("panel_posisi", n)[0].split(":")[0] for n in ("a", "b", "c")]
    assert len(set(awal)) == 3
