"""
Long-or-flat candle backtests that are hard to fool yourself with.

A decision made on a candle's close is executed at the next candle's open, every change of position pays
fees and slippage, and the headline result is walk-forward: parameters are chosen on past data only and
then judged on the data that follows.
"""

import math
from collections.abc import Callable
from datetime import datetime
from itertools import product
from typing import Literal

import numpy as np
from numpy.typing import NDArray
from pydantic import BaseModel, Field

from ..errors import InvalidInput
from ..models import Candles
from ..providers.exchanges import INTERVALS
from .indicators import Series, ema, rsi
from .trend import LENGTH, above_average

StrategyName = Literal["trend", "ema_cross", "rsi_reversion", "breakout"]
NDArrayBool = NDArray[np.bool_]
FOLDS = 4
MIN_CANDLES = 500
RANDOM_RUNS = 500
LUCK = (
    f"beats_random_timing_pct: the same trades were shifted to {RANDOM_RUNS} random moments, and this share of them had a lower "
    "Sharpe ratio. Below 95, the timing may be luck."
)


def _ema_cross(close: Series, fast: int, slow: int) -> Series:
    return np.nan_to_num(ema(close, fast) > ema(close, slow)).astype(float)


def _hold_between(enter: NDArrayBool, leave: NDArrayBool) -> Series:
    position, out = 0.0, np.zeros(len(enter))
    for i in range(len(enter)):
        position = 1.0 if enter[i] else 0.0 if leave[i] else position
        out[i] = position
    return out


def _rsi_reversion(close: Series, buy_below: int, sell_above: int) -> Series:
    value = rsi(close)
    return _hold_between(value < buy_below, value > sell_above)


def _breakout(close: Series, lookback: int) -> Series:
    """Buy a new `lookback`-candle closing high; leave on a new low of half that length."""
    high, low = np.full(len(close), np.inf), np.full(len(close), -np.inf)
    for i in range(lookback, len(close)):
        high[i] = close[i - lookback : i].max()
        low[i] = close[i - lookback // 2 : i].min()
    return _hold_between(close > high, close < low)


STRATEGIES: dict[str, tuple[Callable[..., Series], dict[str, list[int]]]] = {
    "trend": (above_average, {"length": [LENGTH]}),  # the one rule that was tested, so nothing is chosen
    "ema_cross": (_ema_cross, {"fast": [10, 20, 50], "slow": [50, 100, 200]}),
    "rsi_reversion": (_rsi_reversion, {"buy_below": [20, 25, 30, 35], "sell_above": [50, 60, 70]}),
    "breakout": (_breakout, {"lookback": [20, 50, 100, 200]}),
}


class Performance(BaseModel):
    total_return_pct: float
    sharpe: float = Field(description="Annualized, with a zero risk-free rate")
    max_drawdown_pct: float
    round_trips: int
    time_invested_pct: float


class FoldResult(BaseModel):
    start: datetime
    end: datetime
    parameters: dict[str, int]
    return_pct: float


class BacktestReport(BaseModel):
    pair: str
    venue: str
    interval: str
    strategy: str
    candles_used: int = Field(description="All candles in the test, training included")
    history_start: datetime
    training_candles: int = Field(description="The first 40%, used only to choose the first parameters. Not scored")
    tested_candles: int = Field(description="The remaining 60%, which every result below except in_sample_best covers")
    start: datetime = Field(description="Start of the tested part")
    end: datetime
    cost_per_side_bps: float
    out_of_sample: Performance = Field(description="The result that matters: parameters chosen on earlier data only")
    buy_and_hold: Performance = Field(description="Same period and costs")
    in_sample_best: Performance = Field(
        description="Best parameters in hindsight on the training data. Expect this to flatter"
    )
    beats_random_timing_pct: float | None = Field(
        description="Share of random timings, with the same trades and time invested, that had a lower Sharpe ratio. "
        "Below 95 the timing may be luck"
    )
    folds: list[FoldResult]
    verdict: str
    caveats: list[str]


def returns(position: Series, opens: Series, cost: float) -> Series:
    """
    Net return of each candle. position[i] is decided at close i, then held from open i+1 to open i+2.
    """
    held = position[:-2]
    turnover = np.abs(np.diff(held, prepend=0.0))
    turnover[-1] += held[-1]  # close out at the end
    return (1 + held * (opens[2:] / opens[1:-1] - 1)) * (1 - cost * turnover) - 1


def performance(net: Series, position: Series, seconds: int) -> Performance:
    equity = np.concatenate([[1.0], np.cumprod(1 + net)])
    deviation = net.std(ddof=1)
    return Performance(
        total_return_pct=float(equity[-1] - 1) * 100,
        sharpe=float(net.mean() / deviation * math.sqrt(365 * 86_400 / seconds)) if deviation > 0 else 0.0,
        max_drawdown_pct=float((1 - equity / np.maximum.accumulate(equity)).max()) * 100,
        round_trips=int((np.diff(position, prepend=0.0) > 0).sum()), time_invested_pct=float(position.mean()) * 100,
    )  # fmt: skip


def random_timing(position: Series, opens: Series, cost: float, runs: int = RANDOM_RUNS) -> float | None:
    """
    Percentage of random timings that the strategy beats. Each run shifts the same positions in time, which keeps the
    trades, their lengths and the time invested, and removes only the timing.
    """
    n = len(position)
    if position.min() == position.max():
        return None
    price = opens[2 : n + 2] / opens[1 : n + 1] - 1

    def ratio(held: Series) -> float:
        net = held * price - cost * np.abs(np.diff(held, prepend=0.0))
        return float(net.mean() / net.std()) if net.std() > 0 else 0.0

    shifts = np.random.default_rng(0).integers(1, n, size=runs)
    actual = ratio(position)
    return float(np.mean([ratio(np.roll(position, k)) < actual for k in shifts])) * 100


def _grid(options: dict[str, list[int]]) -> list[dict[str, int]]:
    combos = [dict(zip(options, values, strict=True)) for values in product(*options.values())]
    return [c for c in combos if c.get("fast", 0) < c.get("slow", 1)]


def backtest(
    data: Candles, strategy: str, fee_bps: float = 10, slippage_bps: float = 2, requested: int | None = None
) -> BacktestReport:
    if strategy not in STRATEGIES:
        raise InvalidInput(f"Unknown strategy. Use one of: {', '.join(STRATEGIES)}.")
    if not (0 <= fee_bps <= 1000 and 0 <= slippage_bps <= 1000):
        raise InvalidInput("Fees and slippage must be between 0 and 1000 basis points.")
    rows = data.candles
    if len(rows) < MIN_CANDLES:
        raise InvalidInput(f"A backtest needs at least {MIN_CANDLES} candles; {data.venue} returned {len(rows)}.")

    close, opens = np.array([c.close for c in rows]), np.array([c.open for c in rows])
    seconds, cost = INTERVALS[data.interval], (fee_bps + slippage_bps) / 10_000
    build, options = STRATEGIES[strategy]
    # Indicators only look back, so computing them once on the full series leaks nothing into a fold
    candidates = [(params, build(close, **params)) for params in _grid(options)]

    n = len(rows) - 2  # the last two candles only supply execution prices
    edges = np.linspace(n * 0.4, n, FOLDS + 1).astype(int)
    chosen, folds = np.zeros(n), []

    def on(position: Series, start: int, stop: int) -> Series:
        return returns(position[start : stop + 2], opens[start : stop + 2], cost)

    for start, stop in zip(edges, edges[1:], strict=False):
        params, position = max(candidates, key=lambda c: performance(on(c[1], 0, start), c[1][:start], seconds).sharpe)
        chosen[start:stop] = position[start:stop]
        folds.append(FoldResult(start=rows[start].open_time, end=rows[stop].open_time, parameters=params,
                                return_pct=performance(on(position, start, stop), position[start:stop], seconds).total_return_pct))  # fmt: skip

    first = int(edges[0])
    padded = np.concatenate([chosen, [0.0, 0.0]])
    out = performance(on(padded, first, n), chosen[first:], seconds)
    always = np.ones(n + 2)
    hold = performance(on(always, first, n), always[first:n], seconds)
    best = max((performance(on(p, 0, first), p[:first], seconds) for _, p in candidates), key=lambda x: x.sharpe)
    luck = random_timing(chosen[first:], opens[first : n + 2], cost)
    split = (
        f"Of {len(rows)} candles, the first {first} only choose parameters; results cover the other {len(rows) - first}."
        if len(candidates) > 1
        else f"The rule is fixed. Results still cover only the last {len(rows) - first} of {len(rows)} candles, to compare with other "
        "strategies."
    )
    short = (
        [f"{data.venue} returned {len(rows)} of the {requested} requested candles."]
        if len(rows) < (requested or 0)
        else []
    )
    return BacktestReport(
        candles_used=len(rows), history_start=rows[0].open_time, training_candles=first, tested_candles=len(rows) - first,
        pair=data.pair, venue=data.venue, interval=data.interval, strategy=strategy, start=rows[first].open_time,
        end=rows[-1].open_time, cost_per_side_bps=fee_bps + slippage_bps, out_of_sample=out, buy_and_hold=hold,
        in_sample_best=best, folds=folds, beats_random_timing_pct=luck, verdict=_verdict(out, hold, luck),
        caveats=[split, *short, *data.notes, *([LUCK] if luck is not None else []), "Past results do not predict future results.",
                 "One market period is one sample; try other periods, pairs and intervals before trusting it."],
    )  # fmt: skip


def _verdict(out: Performance, hold: Performance, luck: float | None) -> str:
    if out.round_trips < 20:
        return f"Inconclusive: only {out.round_trips} trades out of sample."
    if out.total_return_pct <= 0:
        return "Lost money out of sample after costs."
    if out.sharpe <= hold.sharpe:
        return "Made money, but buy-and-hold was better for the risk taken."
    if luck is None or luck < 95:
        return "Better than buy-and-hold for the risk taken, but random timing often did as well, so it may be luck."
    return "Beat buy-and-hold for the risk taken, and at least 95% of random timings, in this one period."
