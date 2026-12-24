import asyncio
import json
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from test_trading import FakeMarket, make

import cryptointel.streams as streams
from cryptointel.alerts import AlertCenter
from cryptointel.analytics import indicators as ind
from cryptointel.analytics.anomalies import AnomalyDetector
from cryptointel.analytics.microstructure import FlowTracker, Vpin, book_metrics
from cryptointel.analytics.signals import Analyst
from cryptointel.config import Settings
from cryptointel.errors import InvalidInput, ProviderError
from cryptointel.models import Book, Candle, Candles, Level, Trade, utcnow
from cryptointel.notify import Notifier
from cryptointel.providers.exchanges import INTERVALS
from cryptointel.providers.reference import Sentiment
from cryptointel.storage import Storage
from cryptointel.symbols import Pair
from cryptointel.trading.autopilot import Autopilot

BTC = Pair("BTC", "USDT")


def book(price=100.0, spread=0.01, size=1.0, levels=20, bids=None):
    def side(sign):
        return [Level(price=round(price + sign * (spread / 2 + 0.01 * i), 4), quantity=size) for i in range(levels)]

    b = Book(venue="binance", pair="X/USDT", fetched_at=utcnow(), bids=side(-1), asks=side(1))
    for p, q in (bids or {}).items():
        b.bids = [Level(price=x.price, quantity=q if x.price == p else x.quantity) for x in b.bids]
    return b


def trade(price=100.0, quantity=1.0, buy=True):
    return Trade(time=utcnow(), price=price, quantity=quantity, taker_buy=buy)


# --- Metrics ---


def test_book_metrics_do_not_depend_on_the_coins_price():
    cheap, dear = book_metrics(book(100, 0.01)), book_metrics(book(100_000, 10))
    assert (
        cheap.spread_bps == pytest.approx(dear.spread_bps)
        and cheap.top_5_weighted_imbalance == dear.top_5_weighted_imbalance == 0
    )


def test_order_flow_and_taker_share():
    flow = FlowTracker(daily_volume=2880)
    flow.on_book(0, book(size=1))
    flow.on_book(1, book(size=1, bids={99.995: 3}))  # two units join the best bid
    flow.on_trade(1, trade(quantity=3))
    flow.on_trade(1, trade(quantity=1, buy=False))
    m = flow.metrics()
    assert m.order_flow_imbalance == pytest.approx(1.0) and m.taker_buy_share == 0.75 and m.vpin is None


def test_vpin_extremes():
    one_sided, balanced = Vpin(1), Vpin(2)
    one_sided.add(trade(quantity=50))
    for i in range(80):
        balanced.add(trade(buy=bool(i % 2)))
    assert one_sided.value == 1 and balanced.value == 0


# --- Anomalies ---


def warmed_up():
    d, t = AnomalyDetector(), 0.0
    while not d.ready:
        d.on_trade(t, trade(quantity=0.1))
        assert d.on_book(t, book()) == []
        t += 0.5
    return d, t


def test_detector_is_silent_while_learning_and_on_a_normal_market():
    d, t = warmed_up()
    for i in range(200):
        d.on_trade(t + i / 2, trade(quantity=0.1))
        assert d.on_book(t + i / 2, book()) == []


def test_detector_finds_each_kind():
    d, t = warmed_up()
    assert d.on_book(t, book(spread=1.0)) == []  # one odd snapshot is noise
    assert [a.kind for a in d.on_book(t + 1, book(spread=1.0))] == ["spread_shock"]
    assert d.on_book(t + 2, book(spread=1.0)) == []  # reported once per minute
    d.on_book(t + 2.1, book(size=0.1))
    assert [a.kind for a in d.on_book(t + 3.1, book(size=0.1))] == ["depth_collapse"]
    d.on_trade(t + 4, trade(quantity=1000))
    assert "volume_burst" in [a.kind for a in d.on_book(t + 4, book())]


@pytest.mark.parametrize("traded,expected", [(0, True), (50, False)])
def test_vanishing_orders_must_be_cancelled_not_traded(traded, expected):
    d, t = warmed_up()
    kinds = []
    for i in range(6):
        d.on_book(t + 2 * i, book(bids={99.985: 50}))
        if traded:
            d.on_trade(t + 2 * i + 0.5, trade(99.985, 0.0, buy=False).model_copy(update={"quantity": traded}))
        kinds += [a.kind for a in d.on_book(t + 2 * i + 1, book())]
    assert ("vanishing_orders" in kinds) is expected


def test_constant_flicker_is_normal_for_a_busy_pair():
    d, reports = AnomalyDetector(), []
    for i in range(1200):  # a large bid appears and is cancelled every second, for ten minutes
        reports += d.on_book(i / 2, book(bids={99.985: 50} if i % 2 else None))
    assert d.ready and reports == []


# --- Streams ---

DEPTH = {"stream": "btcusdt@depth20@100ms", "data": {"lastUpdateId": 1, "bids": [["100", "1"]], "asks": [["101", "2"]]}}
TRADE = {"stream": "btcusdt@aggTrade", "data": {"T": 1798126696545, "p": "101", "q": "0.5", "m": False}}


class Socket:
    def __init__(self, frames):
        self.frames = list(frames)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def recv(self):
        if self.frames:
            return json.dumps(self.frames.pop(0))
        await asyncio.Event().wait()


async def test_stream_reads_reconnects_and_stops(monkeypatch):
    attempts = []

    def connect(url):
        attempts.append(url)
        if len(attempts) == 1:
            raise OSError("network down")
        return Socket([DEPTH, TRADE])

    monkeypatch.setattr(streams.websockets, "connect", connect)
    real_sleep = asyncio.sleep
    monkeypatch.setattr(streams.asyncio, "sleep", lambda _: real_sleep(0))
    before = asyncio.all_tasks()
    hub = streams.StreamHub(FakeMarket())
    first, second = await asyncio.gather(hub.start(BTC), hub.start(BTC))
    assert first is second
    await real_sleep(0.05)
    report = first.report()
    assert report.connected and report.book.mid == 100.5 and report.flow.taker_buy_share == 1
    assert len(attempts) == 2 and "learning" in report.anomaly_status
    await hub.stop(BTC)
    await real_sleep(0.05)
    assert asyncio.all_tasks() == before and len(attempts) == 2
    with pytest.raises(InvalidInput):
        hub.get(BTC)


async def test_unlisted_pairs_cannot_be_streamed():
    with pytest.raises(ProviderError):
        await streams.StreamHub(FakeMarket()).start(Pair("NOPE", "USDT"))


# --- Alerts ---


class FakeHttp:
    def __init__(self):
        self.posts = []

    async def post_json(self, url, body):
        self.posts.append((url, body["text"]))


@pytest.fixture
def alerts(tmp_path):
    cfg = Settings(data_dir=tmp_path, alert_webhook_url="https://hooks.example/x")
    storage, market, http = Storage(cfg.database_path), FakeMarket(), FakeHttp()
    center = AlertCenter(storage, market, None, streams.StreamHub(market), Notifier(http, cfg), cfg)
    yield center, market, http
    storage.close()


async def test_price_alert_fires_once_and_notifies(alerts):
    center, market, http = alerts
    await center.create("btc", "price_above", 60_000)
    assert await center.check() == []
    market.prices["BTC"] = 61_000.0
    assert await center.check() == ["BTC/USDT is at 61000, above 60000."]
    assert await center.check() == [] and center.rules() == []
    assert len(http.posts) == 1
    assert [e.message for e in center.events()] == ["BTC/USDT is at 61000, above 60000."]
    assert center.events() == [] and len(center.events(unread_only=False)) == 1


async def test_repeating_alert_waits_for_its_cooldown(alerts):
    center, _, _ = alerts
    rule = await center.create("BTC", "price_below", 60_000, repeat_minutes=60)
    assert len(await center.check()) == 1 and await center.check() == []
    past = (utcnow() - timedelta(minutes=61)).isoformat()
    center.storage.db.execute("UPDATE alert_rules SET last_fired_at = ? WHERE id = ?", (past, rule.id))
    assert len(await center.check()) == 1


async def test_two_processes_fire_an_alert_once(alerts):
    center, _, _ = alerts
    rule = await center.create("BTC", "price_below", 60_000)
    assert center._fire(rule, "x", utcnow()) and not center._fire(rule, "x", utcnow())


async def test_failing_data_is_visible_on_the_rule(alerts):
    center, market, _ = alerts
    await center.create("ETH", "price_below", 1)
    del market.prices["ETH"]
    await center.check()
    assert center.rules()[0].last_error == "no price"


@pytest.mark.parametrize("args", [("BTC", "price_above", None), ("BTC", "price_above", -1), ("BTC", "nonsense", 1),
                                  ("BTC", "price_above", 1, 0)])  # fmt: skip
async def test_bad_alerts_are_refused(alerts, args):
    with pytest.raises(InvalidInput):
        await alerts[0].create(*args)


# --- Indicators and signals ---


def candles(closes, interval="1h", end=None):
    step = timedelta(seconds=INTERVALS[interval])
    end = end or datetime(2026, 1, 1, tzinfo=UTC)
    rows = [Candle(open_time=end - step * (len(closes) - i), open=c, high=c * 1.01, low=c * 0.99, close=c, volume=1)
            for i, c in enumerate(closes)]  # fmt: skip
    return Candles(venue="binance", pair="BTC/USDT", fetched_at=utcnow(), interval=interval, candles=rows)


def test_rsi_matches_wilders_published_example():
    closes = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28, 46.28]
    assert ind.rsi(np.array(closes))[-1] == pytest.approx(70.46, abs=0.1)
    assert ind.rsi(np.full(30, 5.0))[-1] == 50 and ind.rsi(np.arange(1.0, 30))[-1] == 100


def test_indicators_never_use_future_candles():
    rng = np.random.default_rng(1)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, 300)))
    changed = close.copy()
    changed[200:] *= 3
    for f in (lambda c: ind.ema(c, 20), ind.rsi, ind.macd_histogram, lambda c: ind.atr(c * 1.01, c * 0.99, c)):
        np.testing.assert_array_equal(f(close)[:200], f(changed)[:200])


def test_technical_report():
    up = ind.technical_report(candles(np.linspace(100, 200, 250)))
    assert up.trend == "up" and up.rsi_14 == 100 and up.ema_200 < up.ema_50 < up.ema_20 < up.last_close
    with pytest.raises(ProviderError):
        ind.technical_report(candles([1.0] * 10))


class AnalystMarket(FakeMarket):
    closes = np.linspace(40_000, 50_000, 300) + np.linspace(0, 10, 300) ** 3

    async def candles(self, pair, interval="1h", limit=200, venue=None):
        return candles(self.closes, interval, end=utcnow().replace(minute=0, second=0, microsecond=0))


class FakeReference:
    async def derivatives(self, pair):
        raise ProviderError("no futures")

    async def sentiment(self):
        return Sentiment(value=50, label="Neutral", updated_at=utcnow())


@pytest.fixture
def desk(tmp_path):
    broker, _ = make(tmp_path)
    broker.market = AnalystMarket()
    analyst = Analyst(broker.market, FakeReference(), broker.ledger.storage)
    yield Autopilot(broker, analyst), analyst, broker
    broker.ledger.storage.close()


async def test_autopilot_proposes_by_default_and_trades_on_request(desk):
    pilot, analyst, broker = desk
    report = await pilot.run("BTC", 0.02)
    assert report.outcome == "proposed" and broker.ledger.orders(5) == []
    assert report.view.unavailable == ["derivatives: no futures"]
    report = await pilot.run("BTC", 0.02, execute=True)
    assert report.outcome == "traded" and report.order.value_usd <= 2_000.01
    assert (await pilot.run("BTC", 0.02, execute=True)).outcome == "no_trade"  # already held, so the rule keeps it
    broker.market.closes = AnalystMarket.closes[::-1]  # now below the average
    assert (await pilot.run("BTC", 0.02)).outcome == "proposed"
    assert (await pilot.run("BTC", 0.02, execute=True)).order.side == "sell"
    assert (await pilot.run("BTC", 0.02, execute=True)).outcome == "no_trade"  # nothing left to sell, never short
    del broker.market.closes
    broker.ledger.set_halted(True)
    assert (await pilot.run("BTC", 0.02, execute=True)).outcome == "rejected"
    log = pilot.decisions()
    assert [d.outcome for d in log] == ["rejected", "no_trade", "traded", "proposed", "no_trade", "traded", "proposed"]
    assert log[2].trend == "below" and log[2].order_id and "50-day average" in log[2].explanation
    with pytest.raises(InvalidInput):
        await pilot.run("BTC", 0.9)


async def test_track_record_scores_each_signal_once(desk):
    _, analyst, broker = desk
    await analyst.view(BTC)
    await analyst.view(BTC)
    db = broker.ledger.storage.db
    assert db.execute("SELECT count(*) FROM signals").fetchone()[0] == 1
    made = utcnow().replace(minute=2, second=0, microsecond=0) - timedelta(days=7, hours=2)
    db.execute("UPDATE signals SET time = ?, direction = 'sell', price = 100000", (made.isoformat(),))
    (record,) = await analyst.track_record()
    assert record.scored == 1 and record.hit_rate_pct == 100 and record.baseline_up_rate_pct == 0
    assert "Too few" in record.verdict
