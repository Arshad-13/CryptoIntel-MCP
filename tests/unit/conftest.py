"""Serves responses recorded from the real APIs on 2026-12-24."""

import json
from pathlib import Path

import httpx
import pytest

from cryptointel.providers.exchanges import MarketData
from cryptointel.providers.http import Http

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def fixture(name: str):
    return json.loads((FIXTURES / f"{name}.json").read_text())


def recorded(request: httpx.Request) -> httpx.Response:
    host, path, query = request.url.host, request.url.path, str(request.url.query)
    if host == "api.binance.com":
        if "NOPE" in query:
            return httpx.Response(400, json=fixture("binance_bad"))
        kind = {"24hr": "ticker", "depth": "book", "klines": "candles", "aggTrades": "trades"}[path.rsplit("/", 1)[1]]
        return httpx.Response(200, json=fixture(f"binance_{kind}"))
    if host == "api.kraken.com":
        kind = {"Ticker": "ticker", "Depth": "book", "OHLC": "candles", "Trades": "trades"}[path.rsplit("/", 1)[1]]
        return httpx.Response(200, json=fixture("kraken_bad" if "NOPE" in query else f"kraken_{kind}"))
    if host == "api.exchange.coinbase.com":
        if "NOPE" in path:
            return httpx.Response(404, json=fixture("coinbase_bad"))
        return httpx.Response(200, json=fixture(f"coinbase_{path.rsplit('/', 1)[1]}"))
    if host == "fapi.binance.com":
        kind = {"premiumIndex": "premium", "openInterest": "oi", "fundingRate": "fund",
                "globalLongShortAccountRatio": "ls"}[path.rsplit("/", 1)[1]]  # fmt: skip
        return httpx.Response(200, json=fixture(f"fut_{kind}"))
    if host == "api.alternative.me":
        row = {"value": "31", "value_classification": "Fear", "timestamp": "1798070400"}
        return httpx.Response(200, json={"data": [row]})
    raise AssertionError(f"Unexpected request: {request.url}")


@pytest.fixture
async def make_http():
    """Build Http clients around a handler. `client.calls` lists the requests made."""
    clients = []

    def make(handler=recorded):
        calls = []

        def record(request):
            calls.append(request)
            return handler(request)

        client = Http(transport=httpx.MockTransport(record), pacing={})
        client.backoff, client.calls = 0, calls
        clients.append(client)
        return client

    yield make
    for client in clients:
        await client.close()


@pytest.fixture
def market(make_http):
    return MarketData(make_http(), ["binance", "kraken", "coinbase"])
