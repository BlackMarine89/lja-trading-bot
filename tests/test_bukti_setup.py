from core.brain import bukti_setup as bs


def test_skor_disusutkan_dan_poin_juri_dibatasi(monkeypatch):
    data = {"skenario|short|SHORT_BALIK": {"n": 40, "rata": 0.61, "menang": 0.5, "skor": round(0.61 * 40 / 55, 2)},
            "skenario|short|SHORT_LANJUT": {"n": 150, "rata": -2.77, "menang": 0.29, "skor": round(-2.77 * 150 / 165, 2)},
            "skenario|long|LONG_PANTUL": {"n": 5, "rata": 3.0, "menang": 0.8, "skor": 0.75}}
    monkeypatch.setattr(bs, "hitung", lambda hari=7.0: data)
    menang = bs.untuk_kandidat({"arah": "short", "skenario": "SHORT_BALIK"})
    kalah = bs.untuk_kandidat({"arah": "short", "skenario": "SHORT_LANJUT"})
    assert menang["skor"] > 0 > kalah["skor"]
    assert bs.untuk_kandidat({"skenario": "LONG_PANTUL"})["cocok"] == []          # n < 8: belum dipakai
    assert bs.penyesuaian_juri({"arah": "short", "skenario": "SHORT_LANJUT"}) == -15.0
    assert "TERBUKTI KALAH" in bs.teks({"arah": "short", "skenario": "SHORT_LANJUT"})
    assert "setup terbaik" in bs.blok_ketua()
