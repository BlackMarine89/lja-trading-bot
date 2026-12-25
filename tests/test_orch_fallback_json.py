"""
Rantai fallback LLM: balasan yang TIDAK BISA DIPAKAI harus turun tier.

═══════════════════════════════════════════════════════════════════════
BUKTI DARI LOG PRODUKSI 30 Sep 2026
═══════════════════════════════════════════════════════════════════════
Dari 30 keputusan master:
    27  Fast fallback (gemma4:31b)   -> berhasil
     3  Cloud OK (deepseek-v4-pro)   -> KETIGANYA "not valid JSON"

Rantai lama turun tier hanya kalau sebuah tier tidak menjawab. Balasan
yang menjawab tapi bukan JSON tetap dikembalikan sebagai "sukses", lalu
gagal di-parse di hilir — dan siklus itu berakhir dengan
entries=0 exits=0 holds=0: tidak ada penilaian apa pun atas posisi
terbuka, padahal tier di bawahnya hampir selalu berhasil.

Dua akibat yang merusak pengukuran performa:
  1. ~10% siklus keputusan hilang, dan hilangnya tidak tercatat sebagai
     kegagalan (lognya berbunyi "Cloud OK")
  2. otak yang SEBENARNYA memutuskan adalah gemma4:31b — angka performa
     mengukur model yang berbeda dari yang disangka

Tes ini menjaga ketiganya: turun tier saat balasan tak terpakai, log
"OK" hanya untuk balasan yang dipakai, dan model yang memutuskan ikut
tercatat.
"""
from __future__ import annotations

import pytest

from core.brain import orchestrator as O


VALID = '{"entries":[],"exits":[{"pair":"A/USDT","action":"EXIT"}],"holds":[],"analysis":"ok"}'
SAMPAH = "Tentu! Berikut analisis saya:\n\n1. Pasar sedang lemah\n2. Sebaiknya tahan"
KOSONG = ""


@pytest.fixture(autouse=True)
def _bersih():
    O._cache.clear()
    O._cache_ts.clear()
    O._MODEL_TERPAKAI["nama"] = ""
    yield
    O._cache.clear()
    O._cache_ts.clear()


# ── ekstrak_json: definisi tunggal "bisa dipakai" ────────────────────
@pytest.mark.parametrize("teks,harus_dapat", [
    (VALID, True),
    ('```json\n{"entries":[],"analysis":"x"}\n```', True),        # markdown
    ('Ini dia: {"entries":[],"analysis":"x"} — semoga membantu', True),
    ('{"entries":[],"holds":[],}', True),                          # koma gantung
    ('{"entries":[],\n"analysis":"a\nb"}', True),                  # baris baru
    (SAMPAH, False),
    (KOSONG, False),
    (None, False),
    ("[1,2,3]", False),                                            # list, bukan objek
    ("{tidak json sama sekali", False),
])
def test_ekstrak_json(teks, harus_dapat):
    hasil = O.ekstrak_json(teks)
    assert (hasil is not None) is harus_dapat, f"gagal untuk: {str(teks)[:60]!r}"
    if harus_dapat:
        assert isinstance(hasil, dict)


# ── inti: tier yang menjawab sampah harus DILEWATI ───────────────────
def test_tier_pro_jawab_sampah_turun_ke_fast(monkeypatch):
    """Skenario persis dari log 30 Sep."""
    dipanggil = []

    def _fake(url, model, prompt, system="", timeout=None, api_key=""):
        dipanggil.append(model)
        return SAMPAH if model == O.OLLAMA_CLOUD_MODEL else VALID

    monkeypatch.setattr(O, "OLLAMA_CLOUD_KEY", "kunci-uji")
    monkeypatch.setattr(O, "_call_llm", _fake)

    resp = O._call_with_fallback("p", "s")
    assert resp == VALID, (
        "balasan sampah dari tier Pro dikembalikan sebagai sukses — "
        "siklus ini akan berakhir tanpa keputusan"
    )
    assert dipanggil == [O.OLLAMA_CLOUD_MODEL, O.OLLAMA_FAST_MODEL], (
        f"tier tidak diturunkan dengan benar: {dipanggil}"
    )


def test_model_terpakai_dicatat_bukan_yang_dicoba(monkeypatch):
    """Atribusi: yang dicatat harus gemma, bukan Pro yang gagal."""
    monkeypatch.setattr(O, "OLLAMA_CLOUD_KEY", "kunci-uji")
    monkeypatch.setattr(O, "_call_llm",
                        lambda url, model, prompt, system="", timeout=None, api_key="":
                        SAMPAH if model == O.OLLAMA_CLOUD_MODEL else VALID)
    O._call_with_fallback("p", "s")
    assert O.OLLAMA_FAST_MODEL in O._MODEL_TERPAKAI["nama"], (
        f"model terpakai salah dicatat: {O._MODEL_TERPAKAI['nama']!r} — "
        f"analisis performa akan mengatribusikan keputusan ke otak yang salah"
    )
    assert O.OLLAMA_CLOUD_MODEL not in O._MODEL_TERPAKAI["nama"]


def test_semua_tier_sampah_dianggap_gagal_total(monkeypatch):
    """
    Tiga tier menjawab, tidak ada yang bisa dipakai -> None, BUKAN sampah.
    Mengembalikan sampah akan membuat hilir mengira ada keputusan.
    """
    monkeypatch.setattr(O, "OLLAMA_CLOUD_KEY", "kunci-uji")
    monkeypatch.setattr(O, "_call_llm",
                        lambda url, model, prompt, system="", timeout=None, api_key="": SAMPAH)
    monkeypatch.setattr(O, "_call_local_openai",
                        lambda prompt, system="", timeout=None: SAMPAH)
    assert O._call_with_fallback("p", "s") is None
    assert O._MODEL_TERPAKAI["nama"] == "", "model tercatat padahal semua gagal"


def test_tier_pertama_valid_tidak_memanggil_tier_lain(monkeypatch):
    """Perbaikan tidak boleh jadi pemborosan: yang berhasil langsung dipakai."""
    dipanggil = []

    def _fake(url, model, prompt, system="", timeout=None, api_key=""):
        dipanggil.append(model)
        return VALID

    monkeypatch.setattr(O, "OLLAMA_CLOUD_KEY", "kunci-uji")
    monkeypatch.setattr(O, "_call_llm", _fake)
    O._call_with_fallback("p", "s")
    assert dipanggil == [O.OLLAMA_CLOUD_MODEL], (
        f"tier tambahan dipanggil padahal tier pertama sudah sah: {dipanggil}"
    )


def test_tier_melempar_tidak_menghentikan_rantai(monkeypatch):
    """Satu tier error tidak boleh menjatuhkan tier di bawahnya."""
    def _fake(url, model, prompt, system="", timeout=None, api_key=""):
        if model == O.OLLAMA_CLOUD_MODEL:
            raise RuntimeError("koneksi putus")
        return VALID

    monkeypatch.setattr(O, "OLLAMA_CLOUD_KEY", "kunci-uji")
    monkeypatch.setattr(O, "_call_llm", _fake)
    assert O._call_with_fallback("p", "s") == VALID


def test_tanpa_kunci_cloud_langsung_ke_lokal(monkeypatch):
    dipanggil = []
    monkeypatch.setattr(O, "OLLAMA_CLOUD_KEY", "")
    monkeypatch.setattr(O, "_call_llm",
                        lambda *a, **k: dipanggil.append("cloud") or VALID)
    monkeypatch.setattr(O, "_call_local_openai",
                        lambda prompt, system="", timeout=None: VALID)
    assert O._call_with_fallback("p", "s") == VALID
    assert dipanggil == [], "tier cloud dicoba padahal tidak ada kunci"


# ── keputusan membawa identitas model ────────────────────────────────
def test_keputusan_membawa_field_model(monkeypatch):
    monkeypatch.setattr(O, "OLLAMA_CLOUD_KEY", "kunci-uji")
    monkeypatch.setattr(O, "_call_llm",
                        lambda url, model, prompt, system="", timeout=None, api_key="": VALID)
    import sys
    monkeypatch.setitem(sys.modules, "core.brain.llm_self_review", None)

    d = O.evaluate_master_decision(
        [], {"label": "Neutral"}, {"pair_scores": {}},
        [{"pair": "A/USDT", "pnl_pct": -1.0}], 10000.0,
    )
    assert d.get("model"), "keputusan tidak membawa identitas model"
    assert len(d["exits"]) == 1, "exit dari balasan sah tidak terbaca"
