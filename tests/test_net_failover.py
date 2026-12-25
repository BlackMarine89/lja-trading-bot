"""Jaringan cadangan lewat VPS: pindah hanya bila jalur Mac buruk DAN proxy sehat, kembali setelah pulih stabil, hanya host bursa yang dialihkan."""
import importlib

import pytest


@pytest.fixture()
def nf(monkeypatch, tmp_path):
    monkeypatch.setenv("NET_BACKUP_PROXY_URL", "http://100.64.0.10:3128")
    monkeypatch.setenv("NET_MIN_PROXY_S", "300")
    import core.net.failover as m
    m = importlib.reload(m)
    m.STATE_PATH = str(tmp_path / "state.json")
    return m


def test_nonaktif_tanpa_url(monkeypatch):
    monkeypatch.setenv("NET_BACKUP_PROXY_URL", "")
    import core.net.failover as m
    m = importlib.reload(m)
    assert m.aktif() is False and m.pasang() is False


def test_pindah_bila_buruk_dan_proxy_sehat(nf):
    assert nf.evaluasi(0.5, None, now=1000) is None                   # sehat
    assert nf.evaluasi(9.0, 0.6, now=1030) is None                     # baru satu buruk dari dua sampel
    assert nf.evaluasi(None, 0.6, now=1060) == "pindah"               # 2 dari 3 buruk + proxy sehat
    assert nf.proxy_aktif() is True


def test_tidak_pindah_bila_proxy_juga_buruk(nf):
    for t, d in enumerate((9.0, None, 8.0)):
        r = nf.evaluasi(d, 7.0, now=1000 + t * 30)                     # proxy 7 dtk > batas 4 dtk
    assert r is None and nf.proxy_aktif() is False


def test_kembali_setelah_pulih_stabil_dan_cukup_lama(nf):
    for t, d in enumerate((9.0, None, 8.0)):
        nf.evaluasi(d, 0.6, now=1000 + t * 30)
    assert nf.proxy_aktif()
    assert nf.evaluasi(0.8, 0.6, now=1100) is None and nf.evaluasi(0.9, 0.6, now=1130) is None
    assert nf.evaluasi(1.0, 0.6, now=1160) is None                     # sehat 3x tetapi belum 300 dtk di proxy
    assert nf.evaluasi(1.0, 0.6, now=1400) == "kembali" and not nf.proxy_aktif()
    assert nf.evaluasi(5.0, 0.6, now=1430) is None                     # satu sampel buruk tidak langsung memindah lagi


def test_hanya_host_bursa_dialihkan(nf, monkeypatch):
    import requests
    dilihat = []
    monkeypatch.setattr(requests.Session, "request", lambda self, method, url, *a, **kw: dilihat.append((url, kw.get("proxies"))) or None)
    asli_sebelum = requests.Session.request
    nf._PASANG.update(ok=False, asli=None)
    monkeypatch.setattr(nf.threading, "Thread", lambda *a, **k: type("T", (), {"start": lambda s: None})())
    assert nf.pasang() is True
    s = requests.Session()
    nf._ST["proxy_on"] = False
    s.request("GET", "https://api.bybit.com/v5/market/time")
    nf._ST["proxy_on"] = True
    s.request("GET", "https://api.bybit.com/v5/market/time")
    s.request("GET", "https://example.com/x")
    s.request("GET", "https://api.binance.com/api/v3/ping", proxies={"https": "http://lain:1"})
    assert dilihat[0][1] is None                                      # jalur Mac aktif: tidak dialihkan
    assert dilihat[1][1] == {"http": "http://100.64.0.10:3128", "https": "http://100.64.0.10:3128"}
    assert dilihat[2][1] is None                                      # host non-bursa tidak disentuh
    assert dilihat[3][1] == {"https": "http://lain:1"}                # proxy yang diminta pemanggil dihormati
