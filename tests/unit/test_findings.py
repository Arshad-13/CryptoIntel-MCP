"""Regressions for problems found while using 2.0.0 through Claude, and coverage for what was verified by hand."""

import asyncio
import json
from datetime import timedelta

import httpx
import numpy as np
import pytest
from conftest import recorded
from mcp import Client
from test_live import AnalystMarket, FakeHttp, FakeReference, candles
from test_trading import FakeMarket, make

import cryptointel.config as config
from cryptointel.alerts import AlertCenter
from cryptointel.analytics.anomalies import Anomaly
from cryptointel.analytics.backtest import backtest
from cryptointel.analytics.indicators import technical_report
from cryptointel.analytics.signals import Analyst
from cryptointel.app import App
from cryptointel.config import Settings
from cryptointel.errors import InvalidInput, NotListed, OrderRejected
from cryptointel.models import utcnow
from cryptointel.providers.reference import Derivatives, Reference
from cryptointel.server import create_server
from cryptointel.storage import Storage
from cryptointel.streams import PairStream, StreamHub
from cryptointel.symbols import Pair
from cryptointel.trading.autopilot import Autopilot
from cryptointel.trading.ledger import Ledger

BTC = Pair("BTC", "USDT")


@pytest.fixture
def connect(tmp_path, make_http):
    return lambda handler=recorded: Client(create_server(App(Settings(data_dir=tmp_path), make_http(handler))))


async def call(client, name, **args):
    result = await client.call_tool(name, args)
    assert not result.is_error, result.content[0].text
    data = result.structured_content
    return data["result"] if set(data) == {"result"} else data


# --- 1. The backtest did not say that part of the history only chooses parameters ---


@pytest.mark.parametrize("count", [500, 1000, 3000])
def test_backtest_accounts_for_every_candle(count):
    close = 100 * np.exp(np.cumsum(np.random.default_rng(0).normal(0, 0.01, count)))
    data = candles(close)
    r = backtest(data, "ema_cross")
    assert r.candles_used == count and r.history_start == data.candles[0].open_time
    assert r.training_candles + r.tested_candles == count
    assert r.history_start + timedelta(hours=r.training_candles) == r.start
    assert r.end - r.history_start == timedelta(hours=count - 1)
    assert any(str(r.training_candles) in c and str(r.tested_candles) in c for c in r.caveats)


def test_backtest_says_when_the_venue_returned_less_than_requested():
    data = candles(100 + np.sin(np.arange(700.0)))
    assert any("700 of the 3000" in c for c in backtest(data, "breakout", requested=3000).caveats)
    assert not any("requested" in c for c in backtest(data, "breakout", requested=700).caveats)


# --- 2. The risk sentence was a fixed string ---


@pytest.mark.parametrize("fraction", [0.02, 0.05])
@pytest.mark.parametrize("execute", [False, True])
async def test_autopilot_states_the_risk_of_the_actual_position(tmp_path, monkeypatch, fraction, execute):
    broker, _ = make(tmp_path)
    broker.market = AnalystMarket()
    monkeypatch.setattr("cryptointel.analytics.signals.combine", lambda factors: ("buy", 0.5))
    r = await Autopilot(broker, Analyst(broker.market, FakeReference(), broker.ledger.storage)).run(
        "BTC", fraction, execute
    )
    usd = r.order.value_usd if execute else r.proposed_usd
    loss = usd * 2 * r.view.technicals.atr_pct / 100
    assert f"${loss:,.2f}" in r.explanation and f"{loss / 100_000:.2%} of equity" in r.explanation
    broker.ledger.storage.close()


# --- 3. The description promised a cancellation, the order was rejected ---


async def test_unfilled_limit_orders_behave_as_described(connect):
    async with connect() as client:
        tool = next(t for t in (await client.list_tools()).tools if t.name == "place_paper_order")
        assert "rejected" in tool.input_schema["properties"]["limit_price"]["description"]
        result = await client.call_tool(
            "place_paper_order", {"symbol": "BTC", "side": "buy", "quantity": 0.01, "limit_price": 1}
        )
        assert result.is_error
        assert (await call(client, "order_history"))[0]["status"] == "rejected"


# --- 4. The reported imbalance could not be reproduced from the reported depths ---


async def test_depth_imbalance_matches_the_reported_depths(connect):
    async with connect() as client:
        b = (await call(client, "market_snapshot", symbol="BTC"))["book"]
        bid, ask = b["bid_depth_usd"], b["ask_depth_usd"]
        assert b["depth_imbalance"] == pytest.approx((bid - ask) / (bid + ask))
        tool = next(t for t in (await client.list_tools()).tools if t.name == "market_snapshot")
        assert "top_5_weighted_imbalance" in tool.description and "depth_imbalance" in tool.description


# --- 5. Kraken's gaps were silent ---


async def test_missing_and_odd_ticker_fields_are_explained(connect):
    def stale(request):
        response = recorded(request)
        if request.url.host == "api.kraken.com" and "Ticker" in request.url.path:
            body = response.json()
            ticker = next(iter(body["result"].values()))
            ticker["c"][0] = str(float(ticker["b"][0]) * 0.999)
            return httpx.Response(200, json=body)
        return response

    async with connect(stale) as client:
        notes = (await call(client, "market_snapshot", symbol="BTC", venue="kraken"))["ticker"]["notes"]
        assert any("change_24h_pct" in n for n in notes) and any("last trade" in n for n in notes)
        assert (await call(client, "market_snapshot", symbol="BTC", venue="binance"))["ticker"]["notes"] == []


# --- 6. A falling average stack was called mixed whenever price bounced ---


@pytest.mark.parametrize("sign,trend", [(-1, "down"), (1, "up")])
def test_a_bounce_does_not_change_the_trend_label(sign, trend):
    close = 1000 + sign * np.linspace(0, 400, 250)
    close[-1] -= sign * 100  # one candle back across the 20 EMA
    t = technical_report(candles(close))
    assert t.trend == trend and np.sign(t.price_vs_ema_20_pct) == -sign


def test_disagreeing_averages_are_mixed():
    close = np.concatenate([np.linspace(1000, 500, 200), np.linspace(500, 600, 60)])
    t = technical_report(candles(close))
    assert t.ema_20 > t.ema_50 and t.ema_50 < t.ema_200 and t.trend == "mixed"


# --- 7. An anomaly alert silently restarted a stopped stream ---


@pytest.fixture
def center(tmp_path, monkeypatch):
    async def idle(self):
        await asyncio.Event().wait()

    monkeypatch.setattr(PairStream, "run", idle)
    cfg = Settings(data_dir=tmp_path)
    storage, market = Storage(cfg.database_path), FakeMarket()
    yield AlertCenter(storage, market, FakeReference(), StreamHub(market), FakeHttp(), cfg)
    storage.close()


async def test_a_stream_an_alert_needs_cannot_be_stopped_by_surprise(center):
    rule = await center.create("BTC", "anomaly")
    with pytest.raises(InvalidInput, match=f"alert {rule.id}"):
        await center.stop_stream(BTC)
    assert BTC in center.streams.streams
    center.delete(rule.id)
    await center.stop_stream(BTC)
    await center.check()
    assert center.streams.streams == {}
    with pytest.raises(InvalidInput, match="No stream"):
        await center.stop_stream(BTC)


# --- 8. One oversized order was reported as two limits ---


@pytest.mark.parametrize("usd,limits,expected", [
    (90_000, {}, "25% of equity"),
    (20_000, {"max_order_usd": 10_000}, "now, because of the $10,000 limit per order."),
])  # fmt: skip
async def test_oversized_orders_name_one_limit(tmp_path, usd, limits, expected):
    broker, _ = make(tmp_path, **limits)
    await broker.order("BTC", "buy", usd_amount=1_000)
    with pytest.raises(OrderRejected) as exc:
        await broker.order("BTC", "buy", usd_amount=usd)
    assert expected in str(exc.value) and str(exc.value).count("At most") == 1
    broker.ledger.storage.close()


async def test_the_limit_message_gives_an_amount_that_works(tmp_path):
    broker, _ = make(tmp_path)
    await broker.order("BTC", "buy", usd_amount=20_000)
    with pytest.raises(OrderRejected) as exc:
        await broker.order("BTC", "buy", usd_amount=20_000)
    room = float(str(exc.value).split("At most $")[1].split()[0].replace(",", ""))
    assert (await broker.order("BTC", "buy", usd_amount=room * 0.999)).status == "filled"
    broker.ledger.storage.close()


# --- DefiLlama sends megabytes per protocol and often stalls ---


async def test_protocol_total_survives_a_slow_breakdown(make_http):
    def handler(request):
        if request.url.path == "/tvl/uniswap":
            return httpx.Response(200, json=2.5e9)
        raise httpx.ReadTimeout("slow")

    r = await Reference(make_http(handler), Settings()).protocol("uniswap")
    assert r.tvl_usd == 2.5e9 and r.chains == [] and "in time" in r.notes[0]


@pytest.mark.parametrize("head,category,chains", [
    ('"name":"Curve DEX","chains":["Moonbeam","Ethereum"],"category":"Dexs"', "Dexs", ["Moonbeam", "Ethereum"]),
    ('"name":"Aave","chains":[],"currentChainTvls":{"Base":4,"Ethereum":9,"Ethereum-borrowed":8,"staking":2}', None, ["Ethereum", "Base"]),
])  # fmt: skip
async def test_protocol_history_is_not_downloaded(make_http, head, category, chains):
    async def body():
        text = "{" + head + ',"chainTvls":{"Ethereum":{"tvl":['
        for i in range(0, len(text), 7):  # the marker arrives split over chunks
            yield text[i : i + 7].encode()
        raise AssertionError("kept reading into the history")

    def handler(request):
        return httpx.Response(200, json=15) if "/tvl/" in request.url.path else httpx.Response(200, content=body())

    r = await Reference(make_http(handler), Settings()).protocol("x")
    assert (r.tvl_usd, r.category, r.chains, r.notes) == (15, category, chains, [])


async def test_unknown_protocol(make_http):
    http = make_http(lambda r: httpx.Response(400, text="Protocol not found"))
    with pytest.raises(NotListed, match="nonsense"):
        await Reference(http, Settings()).protocol("nonsense")


# --- The Store version of Claude Desktop redirects AppData, so the dashboard saw another account ---


@pytest.fixture
def folders(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LEGACY_DATA_DIR", tmp_path / "old")
    monkeypatch.setattr(config, "DEFAULT_DATA_DIR", tmp_path / "new")
    opened = []

    def ledger(folder, cash=100_000):
        opened.append(Storage(tmp_path / folder / "cryptointel.db"))
        return Ledger(opened[-1], cash)

    yield ledger, Settings(data_dir=tmp_path / "new"), tmp_path
    for storage in opened:
        storage.close()


@pytest.mark.parametrize("dashboard_first", [False, True])
def test_the_account_moves_to_the_new_folder_once(folders, dashboard_first):
    ledger, settings, _ = folders
    if dashboard_first:  # it cannot see the redirected folder, so it starts an empty account
        ledger("new")
    ledger("old", 777)  # left open, as a second running server would
    config.adopt_legacy_data(settings)
    moved = ledger("new")
    assert moved.account().cash == 777
    moved.reset(None)
    config.adopt_legacy_data(settings)
    assert ledger("new").account().cash == 100_000  # a reset account must not come back


def test_an_account_in_use_is_never_replaced(folders):
    ledger, settings, tmp_path = folders
    ledger("old", 777)
    ledger("new").record_order(pair="BTC/USDT", side="buy", status="rejected", requested=1, filled=0, fee=0)
    config.adopt_legacy_data(settings)
    assert ledger("new").account().cash == 100_000
    config.adopt_legacy_data(Settings(data_dir=tmp_path / "custom"))
    assert not (tmp_path / "custom").exists()


def test_an_unreadable_old_account_does_not_stop_the_server(folders):
    ledger, settings, tmp_path = folders
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / "cryptointel.db").write_text("not a database, but long enough to be rejected as one" * 20)
    config.adopt_legacy_data(settings)
    assert ledger("new").account().cash == 100_000


# --- Coverage for behaviour that was only checked by hand ---


async def test_every_alert_condition_fires(center, monkeypatch):
    async def derivatives(pair):
        return Derivatives.model_construct(funding_rate_pct=-0.2)

    async def ticker(pair, venue=None):
        t = await FakeMarket().ticker(pair)
        return t.model_copy(update={"change_24h_pct": -6.0})

    monkeypatch.setattr(center.reference, "derivatives", derivatives)
    monkeypatch.setattr(center.market, "ticker", ticker)
    for condition, threshold in (
        ("price_above", 49_000),
        ("price_below", 51_000),
        ("move_24h_pct", 5),
        ("funding_pct", 0.1),
    ):
        await center.create("BTC", condition, threshold)
    await center.create("BTC", "anomaly")
    assert len(await center.check()) == 4  # nothing unusual on the stream yet
    center.streams.get(BTC).anomalies.append(Anomaly(kind="spread_shock", time=utcnow(), message="wide", ratio=9))
    assert await center.check() == ["BTC/USDT: wide"] and center.rules() == []


async def test_track_record_with_a_long_history(tmp_path):
    broker, _ = make(tmp_path)
    analyst = Analyst(AnalystMarket(), FakeReference(), broker.ledger.storage)
    rows = [((utcnow() - timedelta(days=9, hours=i)).isoformat(), "BTC/USDT", "checklist-v1",
             "buy" if i % 2 else "sell", 0.5, 100.0, 14_400, 1.0 if i < 90 else -1.0) for i in range(120)]  # fmt: skip
    broker.ledger.storage.db.executemany(
        "INSERT INTO signals (time, pair, source, direction, strength, price, horizon_seconds, return_pct) VALUES (?,?,?,?,?,?,?,?)",
        rows,
    )
    (r,) = await analyst.track_record()
    # Rises: 45 buys right, 45 sells wrong. Falls: 15 sells right, 15 buys wrong.
    assert (r.scored, r.waiting, r.hit_rate_pct, r.baseline_up_rate_pct) == (120, 0, 50, 75)
    assert r.average_return_pct == 0 and "Too few" not in r.verdict
    broker.ledger.storage.close()


async def test_partial_sell_uses_the_cost_basis_with_fees(tmp_path):
    broker, market = make(tmp_path)
    bought = await broker.order("BTC", "buy", quantity=0.4)
    market.prices["BTC"] = 55_000.0
    sold = await broker.order("BTC", "sell", quantity=0.1)
    basis = (bought.value_usd + bought.fee_usd) / 4
    assert sold.realized_pnl_usd == pytest.approx(sold.value_usd - sold.fee_usd - basis)
    p = await broker.portfolio()
    assert p.fees_paid_usd == pytest.approx(bought.fee_usd + sold.fee_usd)
    assert p.equity_usd == pytest.approx(p.cash_usd + p.holdings[0].value_usd)
    assert p.realized_pnl_usd + p.unrealized_pnl_usd == pytest.approx(p.equity_usd - 100_000)
    broker.ledger.storage.close()


async def test_venue_gap(connect):
    async with connect() as client:
        venues = await call(client, "compare_venues", symbol="BTC/USD")
        prices = [q["last"] for q in venues["quotes"]]
        assert len(prices) >= 2 and venues["widest_gap_bps"] == pytest.approx((max(prices) / min(prices) - 1) * 10_000)


async def test_partial_scan_reports_the_failure(tmp_path, make_http):
    class Market(AnalystMarket):
        async def candles(self, pair, *args, **kwargs):
            if pair.base == "NOPE":
                raise NotListed("not listed")
            return await super().candles(pair, *args, **kwargs)

    app = App(Settings(data_dir=tmp_path), make_http())
    app.market = Market()
    async with Client(create_server(app)) as client:
        scan = await call(client, "scan_market", symbols=["BTC", "NOPE"], interval="1h")
    assert [r["pair"] for r in scan["rows"]] == ["BTC/USDT"] and scan["failed"] == {"NOPE/USDT": "not listed"}


@pytest.mark.parametrize("tool,args", [
    ("market_snapshot", {"symbol": "BTC", "venue": "mtgox"}), ("price_history", {"symbol": "BTC", "interval": "7m"}),
    ("place_paper_order", {"symbol": "BTC", "side": "buy", "quantity": -1}),
    ("place_paper_order", {"symbol": "BTC", "side": "buy", "quantity": 1, "usd_amount": 1}),
    ("place_paper_order", {"symbol": "BTC", "side": "sell", "quantity": 1}), ("delete_alert", {"alert_id": 99}),
    ("auto_paper_trade", {"symbol": "BTC", "max_equity_fraction": 2}), ("stop_watching", {"symbol": "BTC"}),
    ("live_metrics", {"symbol": "BTC"}), ("portfolio_risk_report", {}), ("backtest_strategy", {"symbol": "BTC", "strategy": "magic"}),
])  # fmt: skip
async def test_error_paths_are_errors(connect, tool, args):
    async with connect() as client:
        result = await client.call_tool(tool, args)
        assert result.is_error and "Internal error" not in result.content[0].text


async def test_strength_is_the_weighted_sum_of_the_factors(tmp_path):
    broker, _ = make(tmp_path)
    view = await Analyst(AnalystMarket(), FakeReference(), broker.ledger.storage).view(BTC)
    total = sum(f.weight for f in view.factors)
    assert view.strength == pytest.approx(sum(f.score * f.weight for f in view.factors) / total, abs=1e-3)
    json.dumps(view.model_dump(mode="json"))
    broker.ledger.storage.close()
