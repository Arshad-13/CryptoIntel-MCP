"""Importing and reviewing the user's own trades."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from test_backtest import candles
from test_server import call, connect, fails  # noqa: F401

from cryptointel.errors import InvalidInput, ProviderError
from cryptointel.journal.book import StoredTrade, build
from cryptointel.journal.formats import parse, read_file, split_pair
from cryptointel.journal.journal import Journal
from cryptointel.models import utcnow
from cryptointel.storage import Storage

BINANCE = """Date(UTC),Pair,Side,Price,Executed,Amount,Fee
2026-01-05 10:00:00,BTCUSDT,BUY,"40,000",0.1BTC,"4,000USDT",0.0001BTC
2026-02-05 10:00:00,1INCHUSDT,BUY,0.5,101INCH,5USDT,0.00001BNB
2026-03-05 10:00:00,BTCUSDT,SELL,50000,0.05BTC,2500USDT,2.5USDT
"""
BINANCE_OLD = """Date(UTC),Market,Type,Price,Amount,Total,Fee,Fee Coin
2020-01-05 10:00:00,ETHBTC,BUY,0.02,1,0.02,0.001,ETH
"""
KRAKEN = """"txid","ordertxid","pair","time","type","ordertype","price","cost","fee","vol","margin","misc","ledgers"
"T1","O1","XXBTZUSD","2026-01-05 10:00:00.1234","buy","limit",40000.0,4000.0,10.4,0.10000000,0.0,"","L1,L2"
"T2","O2","XDGUSD","2026-01-06 10:00:00.1234","sell","limit",0.1,10.0,0.02,100,0.0,"","L3,L4"
"T3","O3","ETH/EUR","2026-01-07 10:00:00","buy","market",2000,200,0.5,0.1,0.0,"","L5"
"T4","O4","XETHZUSD","2026-01-07 11:00:00","buy","market",2000,200,0.5,0.1,40.0,"","L6"
"""
COINBASE = """
Transactions
User,Someone,abc-123
ID,Timestamp,Transaction Type,Asset,Quantity Transacted,Price Currency,Price at Transaction,Subtotal,Total (inclusive of fees and/or spread),Fees and/or Spread,Notes
1,2026-01-05 10:00:00 UTC,Buy,BTC,0.1,USD,$40000.00,$4000.00,$4060.00,$60.00,Bought 0.1 BTC for 4060 USD
2,2026-01-06 10:00:00 UTC,Advanced Trade Sell,BTC,-0.05,USD,$50000.00,$2500.00,$2490.00,$10.00,Sold
3,2026-01-07 10:00:00 UTC,Convert,ETH,-1,USD,$2000.00,$2000.00,$2020.00,$20.00,Converted 1 ETH to 0.05 BTC
4,2026-01-08 10:00:00 UTC,Staking Income,ETH,0.01,USD,$2000.00,$20.00,$20.00,$0.00,
"""


def test_binance_formats():
    f = parse(BINANCE)
    assert (f.format, len(f.trades)) == ("Binance", 3)
    first, inch, _ = f.trades
    assert (first.base, first.quote, first.side, first.quantity, first.price) == ("BTC", "USDT", "buy", D("0.1"), 40000)
    assert (first.fee, first.fee_asset, first.time) == (D("0.0001"), "BTC", datetime(2026, 1, 5, 10, tzinfo=UTC))
    assert (inch.base, inch.quantity, inch.fee_asset) == ("1INCH", 10, "BNB")  # not 101 of INCH
    (old,) = parse(BINANCE_OLD).trades
    assert (old.base, old.quote, old.fee_asset) == ("ETH", "BTC", "ETH")


def test_kraken_names_and_margin():
    f = parse(KRAKEN)
    assert [(t.base, t.quote) for t in f.trades] == [("BTC", "USD"), ("DOGE", "USD"), ("ETH", "EUR")]
    assert f.skipped == {"margin trade": 1} and f.trades[0].fee == D("10.4")


def test_coinbase_preamble_signs_and_conversions():
    f = parse(COINBASE)
    buy, sell, swap = f.trades
    assert (buy.side, buy.price, buy.fee) == ("buy", 40000, 60) and (sell.side, sell.quantity) == ("sell", D("0.05"))
    assert (swap.base, swap.quote, swap.side, swap.quantity, swap.price) == ("BTC", "ETH", "buy", D("0.05"), 20)
    assert f.skipped == {"Staking Income": 1}


def test_template_and_pairs():
    (t,) = parse("time,pair,side,quantity,price,fee,fee_asset\n2026-01-31 14:05:00,BTC/USDT,buy,0.01,43000,,\n").trades
    assert (t.fee, t.fee_asset) == (0, "USDT")
    assert split_pair("BTCFDUSD") == ("BTC", "FDUSD") and split_pair("eth-usd") == ("ETH", "USD")


def test_a_bad_row_stops_the_import_and_names_the_line():
    with pytest.raises(InvalidInput, match="Line 3.*Nothing was imported"):
        parse(BINANCE.replace("0.5,101INCH", "abc,101INCH"))
    with pytest.raises(InvalidInput, match="Line 2"):
        parse("time,pair,side,quantity,price\n2026-01-31,BTC/USDT,hold,1,1\n")


def test_other_files_are_refused_without_repeating_them(tmp_path):
    with pytest.raises(InvalidInput) as error:
        parse("user,password\nsomeone,hunter2\n")
    assert "hunter2" not in str(error.value) and "password" not in str(error.value)
    secret = tmp_path / "id.txt"
    secret.write_text("x")
    for path in (r"\\evil.example\share\a.csv", "//evil.example/share/a.csv", str(secret), str(tmp_path / "none.csv")):
        with pytest.raises(InvalidInput):
            read_file(path)


def trade(day, side, quantity, price, fee=0, base="BTC", quote="USDT", fee_asset="USDT", value=None, fee_usd=None):
    q, p, f = D(str(quantity)), D(str(price)), D(str(fee))
    return StoredTrade(datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=day), base, quote, side, q, p, f, fee_asset,
                       q * p if value is None else D(str(value)), f if fee_usd is None else D(str(fee_usd)))  # fmt: skip


def test_first_in_first_out_with_fees():
    book = build([trade(0, "buy", 1, 100, 1), trade(10, "buy", 1, 200, 2), trade(20, "sell", 1.5, 300, 3)])
    (sale,) = book.closed
    assert sale.cost == 101 + 101 and sale.proceeds == 447 and sale.profit == 245
    assert sale.days_held == pytest.approx((20 + 10 * 0.5) / 1.5)
    (lot,) = book.lots["BTC"]
    assert (lot.quantity, lot.cost) == (D("0.5"), 101)


def test_a_fee_in_the_coin_reduces_the_quantity_not_the_cost():
    book = build([trade(0, "buy", 1, 100, 0.01, fee_asset="BTC", fee_usd=1)])
    (lot,) = book.lots["BTC"]
    assert (lot.quantity, lot.cost) == (D("0.99"), 100)


def test_coin_for_coin_trades_close_one_position_and_open_another():
    book = build([
        trade(0, "buy", 1, 40_000), trade(5, "buy", 10, 0.05, base="ETH", quote="BTC", fee_asset="BTC", value=25_000),
    ])  # fmt: skip
    assert book.closed[0].asset == "BTC" and book.closed[0].profit == 5_000
    assert book.lots["ETH"][0].cost == 25_000 and book.lots["BTC"][0].quantity == D("0.5")


def test_unknown_costs_are_never_guessed():
    book = build([trade(0, "buy", 1, 100), trade(1, "sell", 3, 200)])
    assert book.unmatched["BTC"] == 2
    (sale,) = book.closed
    assert (sale.cost, sale.proceeds) == (100, 200)  # only the coin whose cost is known
    assert build([trade(0, "sell", 1, 100)]).closed == []


@settings(max_examples=200, deadline=None)
@given(st.lists(st.tuples(st.booleans(), st.integers(1, 1000), st.integers(1, 1000), st.integers(0, 50)), max_size=40))
def test_no_money_appears_or_vanishes(rows):
    trades, held = [], 0
    for i, (is_buy, quantity, price, fee) in enumerate(rows):
        if not is_buy:
            quantity = min(quantity, held)
        if quantity:
            held += quantity if is_buy else -quantity
            trades.append(trade(i, "buy" if is_buy else "sell", quantity, price, fee))
    book = build(trades)
    cash = sum((t.value_usd - t.fee_usd if t.side == "sell" else -t.value_usd - t.fee_usd for t in trades), D(0))
    open_cost = sum((x.cost for x in book.lots["BTC"]), D(0))
    assert sum((x.quantity for x in book.lots["BTC"]), D(0)) == held and not book.unmatched
    # Profit so far is the cash that came back plus what the remaining coins cost
    assert sum((c.profit for c in book.closed), D(0)) == pytest.approx(cash + open_cost, abs=D("1e-15"))


class Prices:
    """BTC rises from 40,000 by 100 a day; BNB is 500; nothing else is listed."""

    last = 60_000.0

    async def candles(self, pair, interval="1d", limit=200, venue=None):
        if pair.base not in ("BTC", "BNB"):
            raise ProviderError("not listed")
        midnight = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        closes = [self.last - 100 * (limit - i) if pair.base == "BTC" else 500.0 for i in range(limit)]
        return candles(closes, "1d", end=midnight)

    async def ticker(self, pair, venue=None):
        if pair.base != "BTC":
            raise ProviderError("not listed")
        return type("T", (), {"last": self.last})()


@pytest.fixture
def journal(tmp_path):
    storage = Storage(tmp_path / "t.db")
    yield Journal(storage, Prices())
    storage.close()


async def test_preview_saves_nothing_and_repeats_add_nothing(journal, tmp_path):
    path = tmp_path / "trades.csv"
    row = "2026-01-05 10:00:00,BTCUSDT,BUY,40000,0.1BTC,4000USDT,0.0001BTC\n"
    path.write_text("Date(UTC),Pair,Side,Price,Executed,Amount,Fee\n" + row * 2, encoding="utf-8-sig")
    preview = await journal.load(str(path), confirm=False)
    assert (preview.imported, preview.new_trades) == (False, 2) and journal.trades() == []
    assert "Preview" in preview.notes[0] and any("AI provider" in n for n in preview.notes)
    assert (await journal.load(str(path), confirm=True)).new_trades == 2  # two equal fills are two trades
    path.write_text("Date(UTC),Pair,Side,Price,Executed,Amount,Fee\n" + row * 3)
    again = await journal.load(str(path), confirm=True)
    assert (again.new_trades, again.already_imported, len(journal.trades())) == (1, 2, 3)
    assert journal.forget() == 3 and journal.trades() == []
    with pytest.raises(InvalidInput):
        await journal.report()


async def test_dollar_values_and_missing_prices(journal, tmp_path):
    path, day = tmp_path / "t.csv", (utcnow() - timedelta(days=30)).strftime("%Y-%m-%d 10:00:00")
    path.write_text(f"time,pair,side,quantity,price,fee,fee_asset\n{day},ETH/BTC,buy,1,0.05,0.001,BNB\n"
                    f"{day},ABC/XYZ,buy,1,2,0,\n")  # fmt: skip
    report = await journal.load(str(path), confirm=True)
    assert report.without_dollar_value == 1
    eth, abc = journal.trades()
    assert float(eth.value_usd) == pytest.approx(0.05 * 57_000, rel=0.01) and eth.fee_usd == D("0.5")
    assert abc.value_usd is None
    result = await journal.report()
    held = {h.asset: h for h in result.holdings}
    assert (
        held["ABC"].cost_usd is None
        and result.unrealized_pnl_usd is None
        and "no known dollar value" in result.notes[0]
    )
    assert result.review.same_money_in_bitcoin_pnl_usd is None


async def test_buying_only_bitcoin_equals_the_bitcoin_comparison(journal, tmp_path):
    path, lines = tmp_path / "t.csv", ["time,pair,side,quantity,price,fee,fee_asset"]
    for days, side, quantity in ((40, "buy", 1), (30, "buy", 1), (20, "sell", 0.5)):
        price = Prices.last - 100 * days
        lines.append(f"{utcnow() - timedelta(days=days):%Y-%m-%d} 12:00:00,BTC/USDT,{side},{quantity},{price},0,")
    path.write_text("\n".join(lines))
    await journal.load(str(path), confirm=True)
    r = await journal.report()
    assert r.total_pnl_usd == pytest.approx(4_000 + 3_000 - 1_000)
    assert r.review.same_money_in_bitcoin_pnl_usd == pytest.approx(r.total_pnl_usd)
    assert r.review.closed_sales == 1 and "mostly luck" in r.review.observations[0]


async def test_journal_through_the_server(connect, tmp_path):  # noqa: F811
    path = tmp_path / "trades.csv"
    path.write_text(
        "time,pair,side,quantity,price\n2026-12-01,BTC/USDT,buy,0.1,40000\n2026-12-02,BTC/USDT,sell,0.05,45000\n"
    )
    async with connect() as client:
        assert not (await call(client, "import_trades", path=str(path)))["imported"]
        assert "No trades" in await fails(client, "my_trades_report")
        await call(client, "import_trades", path=str(path), confirm=True)
        report = await call(client, "my_trades_report")
        assert report["realized_pnl_usd"] == 250 and report["holdings"][0]["quantity"] == 0.05
        assert "agrees" in await fails(client, "forget_my_trades", confirm=False)
        await call(client, "reset_paper_account", confirm=True)  # the paper account is separate
        assert (await call(client, "my_trades_report"))["trades"] == 2
        assert "Deleted 2" in (await call(client, "forget_my_trades", confirm=True))["message"]
