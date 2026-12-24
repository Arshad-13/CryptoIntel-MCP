"""Technical indicators on closed candles."""

import math

import numpy as np
from numpy.typing import NDArray
from pydantic import BaseModel, Field

from ..errors import ProviderError
from ..models import Candles
from ..providers.exchanges import INTERVALS

Series = NDArray[np.float64]
MIN_CANDLES = 60


def ema(values: Series, span: int) -> Series:
    """Exponential average, seeded with the simple average of the first `span` values (NaN before that)."""
    out = np.full(len(values), np.nan)
    if len(values) >= span:
        out[span - 1] = values[:span].mean()
        k = 2 / (span + 1)
        for i in range(span, len(values)):
            out[i] = values[i] * k + out[i - 1] * (1 - k)
    return out


def _wilder(values: Series, period: int) -> Series:
    out = np.full(len(values), np.nan)
    if len(values) >= period:
        out[period - 1] = values[:period].mean()
        for i in range(period, len(values)):
            out[i] = (out[i - 1] * (period - 1) + values[i]) / period
    return out


def rsi(close: Series, period: int = 14) -> Series:
    change = np.diff(close)
    gain, loss = _wilder(np.maximum(change, 0), period), _wilder(np.maximum(-change, 0), period)
    total = gain + loss
    # No movement at all is neutral, not oversold
    value = np.where(total > 0, 100 * gain / np.where(total > 0, total, 1), np.where(np.isnan(total), np.nan, 50.0))
    return np.concatenate([[np.nan], value])


def macd_histogram(close: Series) -> Series:
    line = ema(close, 12) - ema(close, 26)
    out = np.full(len(close), np.nan)
    out[25:] = line[25:] - ema(line[25:], 9)
    return out


def atr(high: Series, low: Series, close: Series, period: int = 14) -> Series:
    previous = close[:-1]
    true_range = np.maximum(high[1:], previous) - np.minimum(low[1:], previous)
    return np.concatenate([[np.nan], _wilder(true_range, period)])


def annualized_volatility(close: Series, seconds: int) -> float:
    returns = np.diff(np.log(close))
    return float(returns.std(ddof=1) * math.sqrt(365 * 86_400 / seconds))


class TechnicalReport(BaseModel):
    pair: str
    venue: str
    interval: str
    candles_used: int
    last_close: float
    ema_20: float = Field(description="Exponential averages of this interval's closes, which weigh recent candles more")
    ema_50: float
    ema_200: float | None
    trend: str = Field(description="up if EMA 20 > 50 > 200, down if 20 < 50 < 200, otherwise mixed")
    price_vs_ema_20_pct: float = Field(
        description="Above 0 in a downtrend means a bounce; below 0 in an uptrend, a pullback"
    )
    rsi_14: float
    macd_histogram: float
    atr_14: float
    atr_pct: float
    bollinger_position: float = Field(description="0 = lower band, 1 = upper band (20 candles, 2 deviations)")
    volatility_annualized_pct: float
    volume_vs_average: float = Field(description="Last candle's volume over the previous 20-candle average")
    range_low: float = Field(description="Lowest low of the last 50 candles")
    range_high: float = Field(description="Highest high of the last 50 candles")
    notes: list[str] = Field(default_factory=list)


def technical_report(data: Candles) -> TechnicalReport:
    rows = data.candles
    if len(rows) < MIN_CANDLES:
        raise ProviderError(f"{data.venue} has only {len(rows)} candles for {data.pair}; {MIN_CANDLES} are needed.")
    close, high, low = (np.array([getattr(c, k) for c in rows]) for k in ("close", "high", "low"))
    volume = np.array([c.volume for c in rows])
    e20, e50, e200 = (float(ema(close, n)[-1]) for n in (20, 50, 200))
    last, range_ = float(close[-1]), float(atr(high, low, close)[-1])
    mean, deviation = close[-20:].mean(), close[-20:].std()
    average_volume = volume[-21:-1].mean()
    averages = [e for e in (e20, e50, e200) if not math.isnan(e)]
    falling, rising = sorted(averages), sorted(averages, reverse=True)
    trend = "mixed" if falling == rising else "up" if averages == rising else "down" if averages == falling else "mixed"
    return TechnicalReport(
        pair=data.pair, venue=data.venue, interval=data.interval, candles_used=len(rows), last_close=last,
        ema_20=e20, ema_50=e50, ema_200=None if math.isnan(e200) else e200, trend=trend,
        price_vs_ema_20_pct=(last / e20 - 1) * 100,
        rsi_14=float(rsi(close)[-1]), macd_histogram=float(macd_histogram(close)[-1]), atr_14=range_,
        atr_pct=range_ / last * 100,
        bollinger_position=float((last - mean + 2 * deviation) / (4 * deviation)) if deviation else 0.5,
        volatility_annualized_pct=annualized_volatility(close, INTERVALS[data.interval]) * 100,
        volume_vs_average=float(volume[-1] / average_volume) if average_volume else 0.0,
        range_low=float(low[-50:].min()), range_high=float(high[-50:].max()), notes=data.notes,
    )  # fmt: skip
