import importlib

from core.brain import filosofi, orchestrator_v2 as o2, v2_office


def test_filosofi_ada_di_semua_peran_dan_ketua():
    for n in ("SYSTEM_ANALIS_PASAR", "SYSTEM_PENANTANG", "SYSTEM_RISK", "SYSTEM_JURI", "SYSTEM_POSISI",
              "SYSTEM_POSISI_PENANTANG", "SYSTEM_POSISI_RISK", "SYSTEM_AUDIT"):
        assert "Marcus" in getattr(o2, n), n
    assert "Marcus" in v2_office.SYSTEM_RAPAT
    b = filosofi.blok_ketua()
    for kunci in ("Potong rugi saat tesis batal", "Biarkan untung berjalan", "Hormati tren, jangan mengejar", "Jangan overtrading", "bukan perintah eksekusi"):
        assert kunci in b
    assert "overtrading" in filosofi.blok_pertanggungjawaban()


def test_filosofi_bisa_dimatikan_dan_tidak_mengubah_format_json(monkeypatch):
    monkeypatch.setenv("FILOSOFI_MARCUS", "0")
    assert filosofi.untuk("analis") == "" and filosofi.blok_ketua() == "" and filosofi.blok_pertanggungjawaban() == ""
    importlib.reload(o2)
    try:
        assert "Marcus" not in o2.SYSTEM_ANALIS_PASAR and o2.SYSTEM_ANALIS_PASAR.rstrip().endswith("}]}')") is False
        assert '"pairs"' in o2.SYSTEM_ANALIS_PASAR            # instruksi JSON tetap utuh
    finally:
        monkeypatch.delenv("FILOSOFI_MARCUS", raising=False)
        importlib.reload(o2)
    assert "Marcus" in o2.SYSTEM_ANALIS_PASAR
