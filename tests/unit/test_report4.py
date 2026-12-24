"""Findings of the last hands-on test before 3.0.0."""

import httpx
import pytest
from test_backtest import candles, walk
from test_everyday import held, set_back  # noqa: F401
from test_findings import BTC, center  # noqa: F401
from test_journal import Prices
from test_server import call, connect  # noqa: F401
from test_trading import make

from cryptointel.analytics import backtest as bt
from cryptointel.analytics.anomalies import Anomaly
from cryptointel.config import Settings
from cryptointel.errors import InvalidInput, OrderRejected, ProviderError
from cryptointel.journal.formats import parse
from cryptointel.journal.journal import Journal
from cryptointel.models import utcnow
from cryptointel.providers.reference import Reference
from cryptointel.storage import Storage

# --- The stop checker shows that it runs ---


async def test_a_stop_shows_when_it_was_last_checked_and_why_not(held, monkeypatch):  # noqa: F811
    keeper, broker, moves = held
    assert (await keeper.protect("BTC", 45_000, None, None)).last_checked_at is None
    await keeper.check()  # no finished candle yet, but the checker did run
    first = keeper.active()["BTC"]
    assert first.last_checked_at is not None and first.last_error is None

    async def down(*args):
        raise ProviderError("binance could not be reached")

    set_back(keeper, minutes=30)
    working = broker.market.candles
    monkeypatch.setattr(broker.market, "candles", down)
    assert await keeper.check() == []
    failed = keeper.active()["BTC"]
    assert failed.last_error == "binance could not be reached" and failed.checked_until < first.checked_until
    monkeypatch.setattr(broker.market, "candles", working)
    moves += [(20, 50_000, 50_000, 44_000, 44_500)]
    assert len(await keeper.check()) == 1  # nothing was missed


async def test_one_broken_stop_does_not_hold_up_the_others(held, monkeypatch):  # noqa: F811
    keeper, broker, moves = held
    await broker.order("ETH", "buy", quantity=1)
    await keeper.protect("BTC", 45_000, None, None)
    await keeper.protect("ETH", 1_000, None, None)
    set_back(keeper, minutes=30)
    working = broker.market.candles

    async def candles_(pair, *args):
        if pair.base == "BTC":
            raise RuntimeError("surprise")
        return await working(pair, *args)

    monkeypatch.setattr(broker.market, "candles", candles_)
    await keeper.check()
    assert "server log" in keeper.active()["BTC"].last_error
    assert "ETH" not in keeper.active() or keeper.active()["ETH"].last_checked_at is not None


async def test_a_reset_says_that_stops_are_gone(connect):  # noqa: F811
    async with connect() as client:
        await call(client, "place_paper_order", symbol="BTC", side="buy", usd_amount=100)
        await call(client, "protect_paper_position", symbol="BTC", trail_pct=50)
        done = await call(client, "reset_paper_account", confirm=True)
        assert "stops on BTC were deleted" in done["message"]


# --- Selling too much names the requested amount ---


@pytest.mark.parametrize("owned", [0, 0.002, 0.4])
async def test_selling_too_much_names_what_was_asked(tmp_path, owned):
    broker, _ = make(tmp_path)
    if owned:
        await broker.order("BTC", "buy", quantity=owned)
    with pytest.raises(OrderRejected, match=rf"Cannot sell 999 BTC: the account holds {owned}"):
        await broker.order("BTC", "sell", quantity=999)
    broker.ledger.storage.close()


async def test_a_thin_book_does_not_turn_an_impossible_sale_into_a_smaller_one(tmp_path):
    broker, market = make(tmp_path)
    await broker.order("BTC", "buy", quantity=0.4)
    market.depth = 1
    original = market.book

    async def thin(*args):
        book = await original(*args)
        return book.model_copy(update={"bids": [book.bids[0].model_copy(update={"quantity": 0.1})]})

    market.book = thin
    with pytest.raises(OrderRejected, match="Cannot sell 5"):
        await broker.order("BTC", "sell", quantity=5)
    assert float(broker.ledger.account().positions["BTC"].quantity) == 0.4
    broker.ledger.storage.close()


# --- The same trades from two files ---

KRAKEN = """"txid","ordertxid","pair","time","type","ordertype","price","cost","fee","vol","margin","misc","ledgers"
"T1","O1","XXBTZUSD","2026-01-05 10:00:00.9234","buy","limit",40000.0,4000.0,10.4,0.10000000,0.0,"","L1"
"T2","O2","XXBTZUSD","2026-01-05 10:00:00.9234","buy","limit",40000.0,4000.0,10.4,0.10000000,0.0,"","L2"
"T3","O3","XXBTZUSD","2026-02-05 10:00:00","sell","limit",50000.0,2500.0,6.5,0.05,0.0,"","L3"
"""
GENERIC = """time,pair,side,quantity,price,fee,fee_asset
2026-01-05 10:00:00,BTC/USD,buy,0.1,40000,10.4,USD
2026-02-05 10:00:00,BTC/USDT,sell,0.05,50000,6.5,USD
2026-02-05 10:00:00,BTC/USD,sell,0.02,50000,2.6,USD
2026-02-06 10:00:00,BTC/USD,sell,0.05,50000,6.5,USD
"""


async def test_trades_from_two_files_count_once(tmp_path):
    storage = Storage(tmp_path / "t.db")
    journal, one, two = Journal(storage, Prices()), tmp_path / "kraken.csv", tmp_path / "generic.csv"
    one.write_text(KRAKEN)
    two.write_text(GENERIC)
    first = await journal.load(str(one), confirm=True)
    assert (first.new_trades, first.possible_duplicates) == (3, 0)  # equal fills within one file are separate trades
    preview = await journal.load(str(two), confirm=False)
    # The first two are known. Another quantity or another day is another trade
    assert (preview.format, preview.new_trades, preview.possible_duplicates) == ("Generic CSV", 2, 2)
    assert any("another file" in n and "keep_possible_duplicates" in n for n in preview.notes)
    await journal.load(str(two), confirm=True)
    again = await journal.load(str(two), confirm=True)
    assert len(journal.trades()) == 5 and (again.new_trades, again.already_imported) == (0, 2)
    kept = await journal.load(str(two), confirm=True, keep_possible_duplicates=True)
    assert (kept.new_trades, len(journal.trades())) == (2, 7)
    storage.close()


def test_every_bad_line_is_named():
    head, good = "time,pair,side,quantity,price\n", "2026-01-31,BTC/USDT,buy,1,1\n"
    with pytest.raises(InvalidInput) as error:
        parse(head + good + "x,BTC/USDT,buy,1,1\n" + good + "2026-01-31,BTC/USDT,hold,1,1\n")
    text = str(error.value)
    assert "Line 3: a time" in text and "Line 5: the side" in text and text.endswith("Nothing was imported.")
    with pytest.raises(InvalidInput, match="Line 11: .* 15 more lines have problems. Nothing"):
        parse(head + "x,BTC/USDT,buy,1,1\n" * 25)


# --- The backtest tests the rule the other tools describe ---


def test_the_trend_backtest_uses_the_fifty_day_rule():
    report = bt.backtest(candles(walk(1500, seed=2)), "trend")
    assert {tuple(f.parameters.items()) for f in report.folds} == {(("length", 50),)}
    assert (
        "rule is fixed" in report.caveats[0] and report.candles_used == report.training_candles + report.tested_candles
    )
    assert "choose parameters" in bt.backtest(candles(walk(1500, seed=2)), "ema_cross").caveats[0]


async def test_the_scan_names_its_price_a_close(connect):  # noqa: F811
    async with connect() as client:
        tool = next(t for t in (await client.list_tools()).tools if t.name == "scan_market")
        row = tool.output_schema["$defs"]["ScanRow"]["properties"]
        assert "price" not in row and "not the live price" in row["last_close"]["description"]


# --- Streams that an alert started end with it ---


async def test_a_stream_ends_with_the_last_alert_that_needs_it(center):  # noqa: F811
    one, two = await center.create("BTC", "anomaly"), await center.create("BTC", "anomaly")
    assert await center.delete(one.id) == [] and BTC in center.streams.streams
    assert await center.delete(two.id) == ["BTC/USDT"] and center.streams.streams == {}


async def test_a_stream_the_user_started_stays(center):  # noqa: F811
    (await center.streams.start(BTC)).watched = True
    rule = await center.create("BTC", "anomaly")
    assert await center.delete(rule.id) == []
    await center.check()
    assert BTC in center.streams.streams


async def test_a_stream_ends_after_a_one_time_alert_fired(center):  # noqa: F811
    await center.create("BTC", "anomaly")
    center.streams.get(BTC).anomalies.append(Anomaly(kind="spread_shock", time=utcnow(), message="wide", ratio=9))
    assert len(await center.check()) == 1 and center.streams.streams == {}


# --- DefiLlama has a second source ---


async def test_chains_come_from_the_list_when_the_page_is_slow(make_http):
    asked = []
    rows = [
        {"slug": "aave-v3", "name": "Aave V3", "category": "Lending", "parentProtocol": "parent#aave",
         "chainTvls": {"Ethereum": 90, "Base": 20, "Ethereum-borrowed": 500, "borrowed": 500}},
        {"slug": "aave-v2", "name": "Aave V2", "category": "Lending", "parentProtocol": "parent#aave",
         "chainTvls": {"Polygon": 5, "Base": None}},
        {"slug": "lido", "name": "Lido", "category": "Liquid Staking", "parentProtocol": None, "chainTvls": {"Ethereum": 7}},
    ]  # fmt: skip

    def handler(request):
        asked.append(request.url.path)
        if request.url.path.startswith("/tvl/"):
            return httpx.Response(200, json=115)
        if request.url.path == "/protocols":
            return httpx.Response(200, json=rows)
        raise httpx.ReadTimeout("slow")

    reference = Reference(make_http(handler), Settings())
    r = await reference.protocol("aave")
    assert (r.name, r.category, r.chains, r.notes) == ("Aave", "Lending", ["Ethereum", "Base", "Polygon"], [])
    assert (await reference.protocol("lido")).chains == ["Ethereum"]
    assert asked.count("/protocols") == 1  # ten megabytes, so once is enough
    unknown = await reference.protocol("brand-new")
    assert unknown.chains == [] and "in time" in unknown.notes[0]
