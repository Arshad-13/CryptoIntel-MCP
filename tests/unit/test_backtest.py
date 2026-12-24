import numpy as np
import pytest
from test_live import candles

from cryptointel.analytics import backtest as bt
from cryptointel.errors import InvalidInput


def walk(n=1500, seed=0, drift=0.0):
    return 100 * np.exp(np.cumsum(np.random.default_rng(seed).normal(drift, 0.01, n)))


def test_execution_is_at_the_next_open_with_costs():
    opens = np.array([1.0, 100, 110, 121, 50])
    # Decided at close 0: in from open 1 (100) to open 2 (110), then out
    net = bt.returns(np.array([1.0, 0, 0, 0, 0]), opens, cost=0.01)
    assert net == pytest.approx([1.1 * 0.99 - 1, -0.01, 0])


@pytest.mark.parametrize("name", bt.STRATEGIES)
def test_positions_never_depend_on_the_future(name):
    build, options = bt.STRATEGIES[name]
    close = walk()
    changed = close.copy()
    changed[1000:] = changed[1000:][::-1] * 2
    for params in bt._grid(options):
        np.testing.assert_array_equal(build(close, **params)[:1000], build(changed, **params)[:1000])


@pytest.mark.parametrize("name", bt.STRATEGIES)
def test_no_strategy_profits_from_a_random_walk(name):
    """A look-ahead bug would show up here as a reliable profit on noise."""
    sharpes = [bt.backtest(candles(walk(seed=s)), name).out_of_sample.sharpe for s in range(25)]
    assert np.mean(sharpes) < 0.5


def test_trend_following_finds_a_real_trend_and_reports_hold():
    report = bt.backtest(candles(walk(drift=0.004)), "ema_cross")
    assert report.out_of_sample.total_return_pct > 0
    assert report.buy_and_hold.time_invested_pct == 100 and report.buy_and_hold.round_trips == 1
    assert len(report.folds) == bt.FOLDS and report.folds[0].start == report.start


def test_costs_reduce_returns():
    data = candles(walk(seed=3))
    cheap, dear = (bt.backtest(data, "breakout", fee_bps=f).out_of_sample.total_return_pct for f in (0, 50))
    assert dear < cheap


def test_bad_requests():
    with pytest.raises(InvalidInput):
        bt.backtest(candles(walk(100)), "ema_cross")
    with pytest.raises(InvalidInput):
        bt.backtest(candles(walk()), "magic")
