"""Exchange adapters and fallback, with HTTP responses shaped like the real APIs."""

import json

import httpx
import pytest

import tools.exchange_tools as exchange

BINANCE_BOOK = {"lastUpdateId": 1, "bids": [["50000.0", "1.5"]], "asks": [["50010.0", "1.0"]]}
KRAKEN_BOOK = {"error": [], "result": {"XBTUSDT": {
    "bids": [["49990.0", "2.0", 1700000000]], "asks": [["50020.0", "1.0", 1700000000]]}}}


@pytest.fixture
def route(monkeypatch):
    """Serve each host from a dict of httpx responses."""
    hosts = {}

    def client(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: hosts.get(request.url.host, httpx.Response(503))))

    monkeypatch.setattr(exchange, "http_client", client)
    return hosts


async def test_orderbook_from_binance(route):
    route["api.binance.com"] = httpx.Response(200, json=BINANCE_BOOK)
    result = json.loads(await exchange.fetch_orderbook("BTC/USDT", "binance", 10))
    assert result["bids"] == [[50000.0, 1.5]] and result["fallback_used"] is False


async def test_orderbook_falls_back_and_says_so(route):
    route["api.kraken.com"] = httpx.Response(200, json=KRAKEN_BOOK)
    result = json.loads(await exchange.fetch_orderbook("BTC/USDT"))
    assert result["exchange"] == "kraken" and result["fallback_used"] is True


async def test_all_exchanges_down_is_an_error(route):
    assert "error" in json.loads(await exchange.fetch_orderbook("BTC/USDT"))


async def test_ticker(route):
    route["api.binance.com"] = httpx.Response(200, json={"lastPrice": "50005.0", "priceChangePercent": "1.2"})
    result = json.loads(await exchange.fetch_ticker("BTC/USDT"))
    assert result["last_price"] == 50005.0 and result["price_change_percent_24h"] == 1.2


async def test_unknown_exchange_is_an_error(route):
    assert "error" in json.loads(await exchange.fetch_orderbook("BTC/USDT", "nope", fallback=False))
