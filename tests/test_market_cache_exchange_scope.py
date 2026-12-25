"""Exchange-scoped market cache — hybrid collision isolation."""

from core.data import market_cache


def test_ticker_scoped_by_exchange():
    market_cache._ticker.clear()
    market_cache._ticker_by_exchange.clear()

    market_cache.set_ticker("LIT/USDT", {"last": 0.743, "bid": 0.743, "ask": 0.744}, exchange="binance")
    market_cache.set_ticker("LIT/USDT", {"last": 1.80, "bid": 1.79, "ask": 1.81}, exchange="bybit")

    bn = market_cache.get_ticker("LIT/USDT", exchange="binance")
    bb = market_cache.get_ticker("LIT/USDT", exchange="bybit")

    assert bn is not None and bn["last"] == 0.743
    assert bb is not None and bb["last"] == 1.80

    # Default read uses execution exchange (bybit in test env when EXCHANGE=bybit)
    default = market_cache.get_ticker("LIT/USDT")
    assert default is not None and default["last"] == 1.80


def test_bulk_scoped_by_exchange():
    market_cache.invalidate_bulk_tickers()
    market_cache.set_bulk_tickers({"LIT/USDT": {"last": 0.743}}, exchange="binance")
    market_cache.set_bulk_tickers({"LIT/USDT": {"last": 1.80}}, exchange="bybit")

    assert market_cache.get_bulk_tickers(exchange="binance")["LIT/USDT"]["last"] == 0.743
    assert market_cache.get_bulk_tickers(exchange="bybit")["LIT/USDT"]["last"] == 1.80


def test_bulk_binance_not_served_as_execution_price(monkeypatch):
    # 30 Okt 2026: EIGEN long ditutup 17 dtk sesudah entry karena "puncak" +0,47% = harga Binance, bukan Bybit
    monkeypatch.setattr(market_cache, "execution_exchange", lambda: "bybit")
    monkeypatch.setattr(market_cache, "market_data_exchange", lambda: "binance")
    market_cache.invalidate_bulk_tickers()
    market_cache.set_bulk_tickers({"EIGEN/USDT": {"last": 0.1719}}, exchange="binance")

    assert market_cache.get_bulk_tickers(exchange="bybit") is None
    assert market_cache.get_bulk_tickers_stale(exchange="bybit") is None
    assert market_cache.get_bulk_tickers(exchange="binance")["EIGEN/USDT"]["last"] == 0.1719
    assert market_cache.get_bulk_tickers()["EIGEN/USDT"]["last"] == 0.1719   # pemanggil tanpa bursa: perilaku lama
