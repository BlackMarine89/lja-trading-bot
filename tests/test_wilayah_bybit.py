"""Akun Bybit Indonesia: semua lalu lintas ke bybit.id, tidak ada yang bocor ke server global. Tanpa jaringan, tanpa order sungguhan."""
import re
from pathlib import Path

import pytest

from core.exchange import wilayah

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def indonesia(monkeypatch):
    monkeypatch.setenv("BYBIT_WILAYAH", "indonesia")
    monkeypatch.setenv("BYBIT_DEMO", "0")


def test_bawaan_global(monkeypatch):
    monkeypatch.delenv("BYBIT_WILAYAH", raising=False)
    assert wilayah.rest("/v5/market/time") == "https://api.bybit.com/v5/market/time"
    assert wilayah.ws("/v5/private") == "wss://stream.bybit.com/v5/private"


def test_indonesia(indonesia):
    assert wilayah.rest("/v5/market/time") == "https://api.bybit.id/v5/market/time"
    assert wilayah.ws("/v5/private") == "wss://stream.bybit.id/v5/private"


def test_nilai_salah_ditolak(monkeypatch):
    monkeypatch.setenv("BYBIT_WILAYAH", "indonesa")
    with pytest.raises(ValueError):
        wilayah.rest()


def test_demo_dengan_indonesia_ditolak(monkeypatch):
    monkeypatch.setenv("BYBIT_WILAYAH", "indonesia")
    monkeypatch.setenv("BYBIT_DEMO", "1")
    with pytest.raises(ValueError):
        wilayah.host()


def test_tidak_ada_alamat_bybit_tertulis_langsung():
    """Alamat baru yang ditulis langsung akan melewati pilihan wilayah."""
    pelanggar = []
    for p in [*REPO.glob("*.py"), *(REPO / "core").rglob("*.py"), *(REPO / "scripts").rglob("*.py"), *(REPO / "dashboard").rglob("*.py")]:
        if p.name in ("wilayah.py", "failover.py"):
            continue
        for i, ln in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if ln.lstrip().startswith("#"):
                continue
            if re.search(r"(https|wss)://(api|stream)\.(bybit|bytick)\.", ln) or re.search(r"ccxt\.bybit\((?!wilayah\.opsi_ccxt)", ln):
                pelanggar.append(f"{p.relative_to(REPO)}:{i}")
    assert not pelanggar, pelanggar


def _cegat(monkeypatch, ex):
    tujuan = []

    def fetch(url, method="GET", headers=None, body=None):
        tujuan.append((method, url))
        return {"retCode": 0, "retMsg": "OK", "result": {"list": [], "orderId": "uji"}}

    monkeypatch.setattr(ex, "fetch", fetch)
    return tujuan


@pytest.mark.parametrize("w,host", [("indonesia", "api.bybit.id"), ("global", "api.bybit.com")])
def test_order_dan_saldo_ke_server_wilayah(monkeypatch, w, host):
    """Permintaan disusun seperti aslinya, tetapi pengirimannya dicegat di sini."""
    import ccxt
    monkeypatch.setenv("BYBIT_WILAYAH", w)
    monkeypatch.setenv("BYBIT_DEMO", "0")
    ex = ccxt.bybit(wilayah.opsi_ccxt({"apiKey": "k" * 18, "secret": "s" * 36}))
    tujuan = _cegat(monkeypatch, ex)
    ex.privatePostV5OrderCreate({"category": "spot", "symbol": "BTCUSDT", "side": "Buy", "orderType": "Market", "qty": "1"})
    ex.privateGetV5AccountWalletBalance({"accountType": "UNIFIED"})
    ex.publicGetV5MarketTickers({"category": "spot"})
    assert len(tujuan) == 3 and all(u.startswith(f"https://{host}/v5/") for _, u in tujuan), tujuan


@pytest.mark.parametrize("sumber", ["data", "eksekutor"])
def test_simulasi_hanya_membaca_akun(monkeypatch, indonesia, sumber):
    """Simulasi dengan kunci akun asli tidak boleh membuat, mengubah, atau membatalkan order di bursa."""
    import bybit_executor
    import ccxt
    import config
    import data
    from core.exchange import bybit_exchange_sltp
    monkeypatch.setattr(config, "BYBIT_DEMO", False)
    monkeypatch.setattr(config, "TRADING_MODE", "paper")
    monkeypatch.setattr(config, "BYBIT_API_KEY", "k" * 18)
    monkeypatch.setattr(config, "BYBIT_SECRET_KEY", "s" * 36)
    monkeypatch.setattr(ccxt.bybit, "load_markets", lambda self, *a, **k: {})
    monkeypatch.setattr(data, "_exchange_bybit", None)
    ex = data.get_live_exchange_bybit() if sumber == "data" else bybit_executor._get_exchange()
    tujuan = _cegat(monkeypatch, ex)
    ex.privateGetV5AccountWalletBalance({"accountType": "UNIFIED"})
    with pytest.raises(ccxt.PermissionDenied):
        ex.privatePostV5OrderCreate({"category": "spot", "symbol": "BTCUSDT"})
    bybit_exchange_sltp._sweep_spot_protective_sell_orders(ex)
    assert tujuan and all(m == "GET" and u.startswith("https://api.bybit.id/") for m, u in tujuan), tujuan
    monkeypatch.setattr(data, "_exchange_bybit", None)
