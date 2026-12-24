"""One test for every item of the 3.0.0 release checklist that was not covered before."""

import asyncio
import json
import re
import tomllib
from datetime import timedelta
from pathlib import Path

import pytest
from test_backtest import candles, walk
from test_everyday import held, set_back  # noqa: F401
from test_journal import COINBASE, KRAKEN, Prices
from test_live import AnalystMarket, FakeReference
from test_server import call, connect  # noqa: F401
from test_trading import make

from cryptointel.analytics import backtest as bt
from cryptointel.analytics.signals import SOURCE, Analyst
from cryptointel.analytics.trend import EVIDENCE
from cryptointel.app import App
from cryptointel.config import Settings
from cryptointel.errors import InvalidInput, OrderRejected
from cryptointel.journal.formats import read_file
from cryptointel.journal.journal import Journal
from cryptointel.models import utcnow
from cryptointel.storage import Storage
from cryptointel.trading.autopilot import Autopilot
from cryptointel.trading.exits import ExitKeeper
from cryptointel.trading.sizing import position_size

ROOT = Path(__file__).resolve().parents[2]


# --- 1. Bugs ---


@pytest.mark.parametrize("already", [0, 0.2, 0.4])
@pytest.mark.parametrize("risk", [0.1, 1, 5])
async def test_the_account_accepts_every_size_the_calculator_recommends(tmp_path, already, risk):
    broker, _ = make(tmp_path)
    if already:
        await broker.order("BTC", "buy", quantity=already)
    cap, equity = await broker.buying_room("BTC"), (await broker.portfolio()).equity_usd
    size = position_size("BTC/USDT", 50_005, 48_500, equity, risk, 10, None, cap)
    order = await broker.order("BTC", "buy", quantity=size.quantity)
    assert order.status == "filled"
    capped = size.risk_usd < equity * risk / 100 * 0.999
    assert capped == any("Reduced to what the paper account allows" in n for n in size.notes)
    broker.ledger.storage.close()


async def test_no_room_left_is_an_error_not_a_zero_size(tmp_path):
    broker, market = make(tmp_path)
    await broker.order("BTC", "buy", quantity=0.49)
    market.prices["BTC"] = 60_000.0
    with pytest.raises(InvalidInput, match="no further buying"):
        position_size("BTC/USDT", 60_000, 50_000, 100_000, 1, 10, None, await broker.buying_room("BTC"))
    broker.ledger.storage.close()


async def test_closing_a_position_says_that_its_stops_are_gone(held):  # noqa: F811
    keeper, broker, _ = held
    await keeper.protect("BTC", 45_000, None, 5)
    partial = await broker.order("BTC", "sell", quantity=0.1)
    assert not any("stop" in n for n in partial.notes) and "BTC" in keeper.active()
    closing = await broker.order("BTC", "sell", quantity=0.3)
    assert any("stop and take-profit were removed" in n for n in closing.notes) and keeper.active() == {}
    await broker.order("BTC", "buy", quantity=0.1)
    assert not any("stop" in n for n in (await broker.order("BTC", "sell", quantity=0.1)).notes)


async def test_the_higher_stop_counts_and_is_shown(held):  # noqa: F811
    keeper, _, moves = held
    p = await keeper.protect("BTC", 40_000, 70_000, 5)
    assert (p.stop_price, p.trailing_stop_price, p.effective_stop_price) == (40_000, 47_500, 47_500)
    p = await keeper.protect("BTC", 49_000, 70_000, 5)
    assert p.effective_stop_price == 49_000 and "stop counts" in p.note
    set_back(keeper, minutes=30)
    moves += [(20, 50_000, 50_000, 48_900, 49_500)]
    (message,) = await keeper.check()
    assert "(stop reached" in message  # the fixed one, not the trailing one


async def test_streams_answer_alike_when_nothing_runs(connect):  # noqa: F811
    async with connect() as client:
        for name in ("stop_watching", "short_term_signal", "live_metrics"):
            result = await client.call_tool(name, {"symbol": "SOL"})
            assert result.is_error and "No stream is running for SOL/USDT" in result.content[0].text


async def test_the_two_fifty_day_averages_have_different_names(connect):  # noqa: F811
    async with connect() as client:
        tool = next(t for t in (await client.list_tools()).tools if t.name == "analyze_market")
        fields = tool.output_schema["$defs"]
        assert "Simple average" in fields["Trend"]["properties"]["sma_50d"]["description"]
        assert "Exponential" in fields["TechnicalReport"]["properties"]["ema_20"]["description"]


def test_claims_in_the_output_match_the_evidence_page():
    page = (ROOT / "docs/EVIDENCE.md").read_text(encoding="utf-8")
    assert "docs/EVIDENCE.md" in EVIDENCE and "318" in EVIDENCE and "318 listings" in page
    assert "+21.2% a year, 95% interval +1.2% to +43.1%" in page and "| Worst fall from a high | 72% | 99% |" in page


def test_random_timing_is_explained_where_it_is_reported():
    report = bt.backtest(candles(walk(1500, seed=2)), "ema_cross")
    assert report.beats_random_timing_pct is not None
    assert any(c.startswith("beats_random_timing_pct:") and "luck" in c for c in report.caveats)


def test_import_paths_are_shown_for_every_system(tmp_path):
    with pytest.raises(InvalidInput) as error:
        read_file(str(tmp_path / "none.csv"))
    assert all(p in str(error.value) for p in ("C:\\Users\\you", "/Users/you", "/home/you"))


def test_removed_fields_are_not_documented():
    for path in [ROOT / "README.md", *(ROOT / "docs").glob("*.md"), *(ROOT / "src").rglob("*.py")]:
        if path.name != "CHANGELOG.md":
            assert not re.search(r"\bbook_imbalance\b|\baverage_50d\b", path.read_text(encoding="utf-8")), path


async def test_the_halt_stops_automated_sales_but_not_manual_ones(held):  # noqa: F811
    keeper, broker, _ = held
    pilot = Autopilot(broker, Analyst(AnalystMarket(), FakeReference(), broker.ledger.storage))
    pilot.analyst.market.closes = AnalystMarket.closes[::-1]  # below its average, so the rule would sell
    broker.ledger.set_halted(True)
    report = await pilot.run("BTC", execute=True)
    assert (
        report.outcome == "rejected" and "halted" in report.explanation and "BTC" in broker.ledger.account().positions
    )
    assert "Not financial advice" in report.disclaimer and pilot.decisions(1)[0].outcome == "rejected"
    assert (await broker.order("BTC", "sell", quantity=0.4)).status == "filled"


# --- 2. Scoring ---


async def test_more_than_a_thousand_views_of_each_source_are_scored(tmp_path):
    broker, _ = make(tmp_path)
    analyst = Analyst(AnalystMarket(), FakeReference(), broker.ledger.storage)
    old = utcnow() - timedelta(days=9)
    for source, up, down in ((SOURCE, "up", "down"), ("checklist-v1", "buy", "sell")):
        broker.ledger.storage.db.executemany(
            "INSERT INTO signals (time, pair, source, direction, strength, price, horizon_seconds, return_pct) "
            "VALUES (?, 'BTC/USDT', ?, ?, 0, 100, 604800, ?)",
            # 700 rises called right, 200 rises called wrong, 100 falls called right, 200 falls called wrong
            [(old.isoformat(), source, side, move) for side, move, n in
             ((up, 2.0, 700), (down, 1.0, 200), (down, -3.0, 100), (up, -1.0, 200)) for _ in range(n)],
        )  # fmt: skip
    records = {r.source: r for r in await analyst.track_record()}
    for r in records.values():
        assert r.scored == 1200 and r.hit_rate_pct == pytest.approx(800 / 12)
        assert r.baseline_up_rate_pct == pytest.approx(900 / 12)
        assert r.average_return_pct == pytest.approx((1400 - 200 + 300 - 200) / 1200)
    assert "Compare the hit rate" in records[SOURCE].verdict and "removed" in records["checklist-v1"].verdict
    broker.ledger.storage.close()


# --- 3. Imports from start to finish ---

BINANCE = """Date(UTC),Pair,Side,Price,Executed,Amount,Fee
2026-10-01 10:00:00,BTCUSDT,BUY,40000,0.1BTC,4000USDT,0.0001BTC
2026-10-02 10:00:00,BTCUSDT,SELL,50000,0.0999BTC,4995USDT,5USDT
"""
GENERIC = (
    "time,pair,side,quantity,price,fee\n2026-10-01,BTC/USDT,buy,0.1,40000,4\n2026-10-02,BTC/USDT,sell,0.1,50000,5\n"
)


@pytest.mark.parametrize("name,text,trades,realized,open_quantity", [
    ("Binance", BINANCE, 2, 4995 - 5 - 4000, {}),
    ("Generic CSV", GENERIC, 2, 5000 - 5 - 4004, {}),
    # Sold 0.05 of 0.1 BTC bought for 4,060, then swapped 1 ETH of unknown cost into 0.05 BTC
    ("Coinbase", COINBASE, 3, 2490 - 2030, {"BTC": 0.1}),
    # DOGE was sold without a purchase, so there is no profit to report
    ("Kraken", KRAKEN, 3, 0, {"BTC": 0.1, "ETH": 0.1}),
])  # fmt: skip
async def test_every_format_from_file_to_report(tmp_path, name, text, trades, realized, open_quantity):
    storage, path = Storage(tmp_path / "t.db"), tmp_path / "export.csv"
    journal = Journal(storage, Prices())
    path.write_text(text, encoding="utf-8")
    first = await journal.load(str(path), confirm=True)
    again = await journal.load(str(path), confirm=True)
    assert (first.format, first.new_trades, again.new_trades, again.already_imported) == (name, trades, 0, trades)
    report = await journal.report()
    assert report.realized_pnl_usd == pytest.approx(realized)
    assert {h.asset: pytest.approx(h.quantity) for h in report.holdings} == open_quantity
    if name == "Kraken":
        assert report.unknown_cost == {"DOGE": 100}
    journal.forget()
    assert path.read_text(encoding="utf-8") == text and journal.trades() == []  # the file itself stays
    storage.close()


# --- 4. Restarts and several servers at once ---


async def test_everything_survives_a_restart(tmp_path, make_http):
    cfg = Settings(data_dir=tmp_path, max_order_usd=2_000)
    app = App(cfg, make_http())
    await app.broker.order("BTC", "buy", usd_amount=500)
    await app.exits.protect("BTC", 1, None, 20)
    rule = await app.alerts.create("ETH", "price_above", 1_000_000)
    before = app.ledger.account(), app.exits.active()
    app.storage.close()  # as after a crash: no orderly shutdown
    app = App(cfg, make_http())
    assert (app.ledger.account(), app.exits.active()) == before
    assert [r.id for r in app.alerts.rules()] == [rule.id]
    await app.close()


async def test_two_servers_never_spend_the_same_money(tmp_path):
    first, _ = make(tmp_path, max_order_usd=1e9, max_asset_fraction=1, max_daily_loss_fraction=1)
    second, _ = make(tmp_path, max_order_usd=1e9, max_asset_fraction=1, max_daily_loss_fraction=1)

    async def trade(i):
        broker = (first, second)[i % 2]
        try:
            await broker.order("BTC", "sell" if i % 5 == 4 else "buy", quantity=0.05)
        except OrderRejected:
            return 0
        return 1

    filled = sum(await asyncio.gather(*(trade(i) for i in range(200))))
    account = second.ledger.account()
    assert filled > 20 and account.cash >= 0 and first.ledger.account() == account
    cost = sum(p.cost_basis for p in account.positions.values())
    assert float(account.cash + cost - account.deposits - account.realized_pnl) == pytest.approx(0, abs=1e-9)
    for broker in (first, second):
        broker.ledger.storage.close()


@pytest.mark.parametrize("step", ["book", "ticker"])
async def test_a_holding_opened_meanwhile_does_not_block_other_orders(tmp_path, monkeypatch, step):
    """Found by the load test: buys were refused because a holding opened by a parallel order had no price yet."""
    broker, market = make(tmp_path)
    await broker.order("ETH", "buy", usd_amount=100)
    original, done = getattr(market, step), []

    async def meanwhile(pair, *args):
        result = await original(pair, *args)
        if not done:
            done.append(True)
            await broker.order("BTC", "buy", usd_amount=100)
        return result

    monkeypatch.setattr(market, step, meanwhile)
    if step == "book":
        assert (await broker.order("ETH", "buy", usd_amount=100)).status == "filled"
    report = await broker.portfolio()
    assert report.equity_usd is not None and {h.asset for h in report.holdings} == {"BTC", "ETH"}
    broker.ledger.storage.close()


async def test_a_stop_still_works_after_a_restart(tmp_path, held):  # noqa: F811
    keeper, broker, moves = held
    await keeper.protect("BTC", 45_000, None, None)
    set_back(keeper, hours=3)
    moves += [(60, 46_000, 46_000, 44_000, 44_500)]
    assert len(await ExitKeeper(broker).check()) == 1


# --- 5. Package ---


def test_package_metadata_and_registry_entry_agree():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    server = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert server["version"] == server["packages"][0]["version"] == project["version"]
    assert f"<!-- mcp-name: {server['name']} -->" in readme and len(server["description"]) <= 100
    assert any("Python :: 3.11" in c for c in project["classifiers"]) and "cryptointel" in project["scripts"]
    assert all(link in readme for link in ("docs/EVIDENCE.md", "docs/MODEL.md", "PRIVACY.md", "Not financial advice"))
