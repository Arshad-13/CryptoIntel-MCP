import asyncio
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from cryptointel.config import Settings
from cryptointel.errors import InvalidInput, NotListed, ProviderError
from cryptointel.providers.exchanges import MarketData
from cryptointel.providers.http import Http
from cryptointel.providers.reference import Reference
from cryptointel.symbols import Pair, coingecko_id, parse_pair

BTC = Pair("BTC", "USDT")


@pytest.fixture
def recorded_except():
    """The recorded responses, except that one host always gives a fixed answer."""
    from conftest import recorded

    def build(host, response):
        return lambda request: response if request.url.host == host else recorded(request)

    return build


@pytest.mark.parametrize("text,expected", [
    ("BTC", "BTC/USDT"), ("bitcoin", "BTC/USDT"), (" btc/usdt ", "BTC/USDT"), ("btc-usd", "BTC/USD"),
    ("ETHUSDT", "ETH/USDT"), ("ethbtc", "ETH/BTC"), ("bitcoin-cash", "BCH/USDT"), ("Avalanche", "AVAX/USDT"),
    ("WBTC", "WBTC/USDT"), ("USDT/USD", "USDT/USD"), ("1INCHUSDT", "1INCH/USDT"), ("SUSD", "SUSD/USDT"),
])  # fmt: skip
def test_symbols_resolve(text, expected):
    assert str(parse_pair(text)) == expected


@pytest.mark.parametrize("text", ["", "/", "BTC/", "BTC/USDT/X", "BTC USDT", "../etc", "BTC/BTC", "usdt"])
def test_bad_symbols_are_refused(text):
    with pytest.raises(InvalidInput):
        parse_pair(text)


def test_coingecko_ids():
    assert coingecko_id("btc") == coingecko_id("Bitcoin") == "bitcoin"
    assert coingecko_id("some-new-coin") == "some-new-coin"


def test_data_never_lives_in_the_launch_folder(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    path = Settings().database_path
    assert path.is_absolute() and Path.cwd() not in path.parents


def test_old_api_key_name_still_works(monkeypatch):
    monkeypatch.setenv("CRYPTO_API_KEY", "abc")
    settings = Settings()
    assert settings.coingecko_api_key.get_secret_value() == "abc" and "abc" not in repr(settings)


@pytest.mark.parametrize("venue,quote", [("binance", "USDT"), ("kraken", "USDT"), ("coinbase", "USD")])
async def test_every_venue_parses_every_kind_of_data(market, venue, quote):
    pair = Pair("BTC", quote)
    ticker = await market.ticker(pair, venue)
    assert ticker.venue == venue and ticker.pair == str(pair)
    assert 40_000 < ticker.bid <= ticker.ask < 60_000
    assert ticker.low_24h < ticker.last < ticker.high_24h

    book = await market.book(pair, 10, venue)
    assert len(book.bids) == len(book.asks) == 10
    assert [b.price for b in book.bids] == sorted((b.price for b in book.bids), reverse=True)
    assert [a.price for a in book.asks] == sorted(a.price for a in book.asks)
    assert book.bids[0].price < book.asks[0].price

    candles = (await market.candles(pair, "1h", 4, venue)).candles
    assert all(c.low <= min(c.open, c.close) and max(c.open, c.close) <= c.high for c in candles)
    assert all(b.open_time - a.open_time == timedelta(hours=1) for a, b in zip(candles, candles[1:], strict=False))

    trades = (await market.trades(pair, 5, venue)).trades
    assert [t.time for t in trades] == sorted(t.time for t in trades)


async def test_fallback_keeps_the_pair_and_explains_itself(make_http, recorded_except):
    http = make_http(recorded_except("api.binance.com", httpx.Response(503)))
    market = MarketData(http, ["binance", "kraken"])
    ticker = await market.ticker(BTC)
    assert ticker.venue == "kraken" and ticker.pair == "BTC/USDT" and "binance" in ticker.notes[0]

    # The failed venue is now tried last instead of slowing down every call
    before = len(http.calls)
    await market.book(BTC)
    assert [r.url.host for r in http.calls[before:]] == ["api.kraken.com"]


async def test_naming_a_venue_disables_fallback(make_http, recorded_except):
    market = MarketData(make_http(recorded_except("api.binance.com", httpx.Response(503))), ["binance", "kraken"])
    with pytest.raises(ProviderError):
        await market.ticker(BTC, "binance")


async def test_unlisted_pair_is_an_error_not_a_substitute(market):
    with pytest.raises(NotListed, match="No venue lists NOPE/USD"):
        await market.ticker(Pair("NOPE", "USD"))


@pytest.mark.parametrize("status,calls", [(503, 3), (429, 3), (400, 1), (404, 1)])
async def test_only_transient_errors_are_retried(make_http, status, calls):
    http = make_http(lambda r: httpx.Response(status))
    with pytest.raises(ProviderError):
        await http.get_json("https://example.com/x")
    assert len(http.calls) == calls


async def test_long_rate_limits_fail_fast(make_http):
    http = make_http(lambda r: httpx.Response(429, headers={"retry-after": "60"}))
    with pytest.raises(ProviderError, match="60 seconds"):
        await http.get_json("https://example.com/x")
    assert len(http.calls) == 1


async def test_cached_results_keep_their_original_time(make_http):
    http = make_http(lambda r: httpx.Response(200, json=[1]))
    _, first = await http.get_json("https://example.com/x", {"a": 1}, ttl=60)
    _, second = await http.get_json("https://example.com/x", {"a": 1}, ttl=60)
    await http.get_json("https://example.com/x", {"a": 2}, ttl=60)
    assert first == second and len(http.calls) == 2


async def test_derivatives(make_http):
    d = await Reference(make_http(), Settings()).derivatives(BTC)
    assert d.funding_rate_pct == pytest.approx(0.01)
    assert d.open_interest_usd == pytest.approx(115198.964 * 49320.5)
    assert d.long_short_account_ratio == pytest.approx(1.8114)


async def test_protocol_tvl_excludes_borrowed_and_staked(make_http):
    # Shape returned for a multi-version protocol on 2026-12-24: 'chains' is empty
    body = {
        "name": "Aave",
        "chains": [],
        "currentChainTvls": {
            "Ethereum": 100,
            "xDai": 5,
            "Ethereum-borrowed": 80,
            "Ethereum-pool2": 1,
            "staking": 9,
            "borrowed": 80,
        },
    }
    http = make_http(lambda r: httpx.Response(200, json=body))
    result = await Reference(http, Settings()).protocol("aave")
    assert result.tvl_usd == 105 and result.chains == ["Ethereum", "xDai"]


@pytest.mark.live
async def test_live_market_data():
    http = Http()
    try:
        market, ref = MarketData(http, ["binance", "kraken", "coinbase"]), Reference(http, Settings())
        eth = Pair("ETH", "USD")
        ticker, candles, kraken, coinbase, overview, futures, protocol, coin, gas, defi = await asyncio.gather(
            market.ticker(BTC), market.candles(BTC, "1h", 1500, "binance"),
            market.book(eth, 10, "kraken"), market.book(eth, 10, "coinbase"),
            ref.overview(), ref.derivatives(BTC), ref.protocol("aave"), ref.coin("ETH"), ref.gas(), ref.defi(),
        )  # fmt: skip
        assert ticker.last > 0 and len(candles.candles) == 1500 and kraken.mid > 0 and coinbase.mid > 0
        assert overview.total_market_cap_usd > 0 and futures.open_interest_usd > 0 and protocol.tvl_usd > 1e9
        assert coin.symbol == "ETH" and gas.fast_gwei > 0 and defi.total_tvl_usd > 0
    finally:
        await http.close()
