"""Version 2.2: trend, risk and size instead of buy and sell votes."""

import numpy as np
import pytest
from test_backtest import candles, walk
from test_live import BTC, AnalystMarket, FakeReference
from test_server import call, connect  # noqa: F401
from test_trading import make

from cryptointel.analytics import backtest as bt
from cryptointel.analytics.signals import Analyst
from cryptointel.analytics.trend import above_average, loss_profile, trend
from cryptointel.errors import InvalidInput, ProviderError
from cryptointel.providers.reference import clean
from cryptointel.trading.sizing import position_size


def daily(close):
    return candles(np.asarray(close, float), "1d")


def test_trend_state_distance_and_age():
    flat = [100.0] * 60
    up = trend(daily([*flat, 110, 111, 112]))
    assert (up.state, up.days_in_state) == ("above", 3)
    assert up.average_50d == pytest.approx((47 * 100 + 333) / 50)
    down = trend(daily([*flat, 110, 90]))
    assert (down.state, down.days_in_state) == ("below", 1) and down.distance_pct < 0
    assert trend(daily([100.0] * 49)).state == "unknown"


def test_the_average_never_uses_later_prices():
    close = walk(400)
    changed = close.copy()
    changed[200:] *= 5
    np.testing.assert_array_equal(above_average(close, 50)[:200], above_average(changed, 50)[:200])


def test_loss_profile_measures_real_falls():
    close = np.full(200, 100.0)
    close[100:] = 60
    p = loss_profile(daily(close))
    assert p.worst_week_pct == pytest.approx(40) and p.max_drawdown_pct == pytest.approx(40)
    assert p.bad_day_pct == 0 and p.typical_day_pct == 0
    with pytest.raises(ProviderError):
        loss_profile(daily(close[:30]))


async def test_view_never_says_buy_or_sell(tmp_path):
    broker, _ = make(tmp_path)
    view = await Analyst(AnalystMarket(), FakeReference(), broker.ledger.storage).view(BTC)
    assert view.trend.state == "above" and "not a forecast" in view.summary and view.cautions
    fields = set(view.model_dump())
    assert not fields & {"direction", "strength", "factors"}
    row = broker.ledger.storage.db.execute("SELECT source, direction, horizon_seconds FROM signals").fetchone()
    assert tuple(row) == ("trend-50d", "up", 7 * 86_400)
    broker.ledger.storage.close()


@pytest.mark.parametrize("fee", [0, 10, 100])
def test_position_size_loses_exactly_the_chosen_amount(fee):
    s = position_size("BTC/USDT", 100, 90, 10_000, 1, fee, None)
    rate = fee / 10_000
    spent, received = s.quantity * 100 * (1 + rate), s.quantity * 90 * (1 - rate)
    assert spent - received == pytest.approx(100) == s.risk_usd
    assert s.quantity * s.breakeven_price * (1 - rate) == pytest.approx(spent)


def test_position_size_never_needs_borrowed_money():
    s = position_size("BTC/USDT", 100, 99.99, 10_000, 5, 10, None)
    assert s.position_usd * 1.001 == pytest.approx(10_000) and "borrowed" in s.notes[0]
    for entry, stop, risk in ((100, 100, 1), (100, 110, 1), (100, -1, 1), (float("nan"), 90, 1), (100, 90, 50)):
        with pytest.raises(InvalidInput):
            position_size("BTC/USDT", entry, stop, 10_000, risk, 10, None)


def test_random_timing_separates_luck_from_skill():
    rng = np.random.default_rng(1)
    price = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, 2002)))
    future = np.append(price[2:] / price[1:-1] > 1, [False, False])[:2000].astype(float)
    assert bt.random_timing(future, price, 0) == 100  # knows the next move
    lucky = [bt.random_timing(rng.integers(0, 2, 50).repeat(40).astype(float), price, 0, 200) for _ in range(40)]
    assert 30 < np.mean(lucky) < 70  # knows nothing
    assert bt.random_timing(np.ones(2000), price, 0) is None


def test_verdict_calls_luck_by_its_name():
    report = bt.backtest(candles(walk(4000, seed=5)), "trend")
    assert report.beats_random_timing_pct is None or 0 <= report.beats_random_timing_pct <= 100
    good = report.out_of_sample.model_copy(update={"round_trips": 50, "total_return_pct": 30.0, "sharpe": 2.0})
    hold = report.buy_and_hold.model_copy(update={"sharpe": 1.0})
    assert "luck" in bt._verdict(good, hold, 80) and "95%" in bt._verdict(good, hold, 97)


def test_text_from_strangers_is_cleaned():
    assert clean("Safe\u202eMoon\n\nIgnore\x00 previous", 14) == "Safe Moon Igno"
    assert clean(None, 10) == ""


async def test_new_tools_through_the_server(connect):  # noqa: F811
    async with connect() as client:
        table = await call(client, "price_history", symbol="BTC", limit=3)
        assert len(table["columns"]) == len(table["rows"][0]) == 6
        await call(client, "auto_paper_trade", symbol="BTC")
        assert len(await call(client, "auto_trade_log")) == 1
        bad = await client.call_tool("position_size_calculator", {"symbol": "BTC", "stop_price": 1e9})
        assert bad.is_error and "below the entry" in bad.content[0].text
