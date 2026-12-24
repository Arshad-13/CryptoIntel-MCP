"""
The slow trend rule and the size of normal losses, both from daily candles.

The rule is the only signal here that passed a test whose pass marks were fixed beforehand: docs/EVIDENCE.md.
"""

from typing import Literal

import numpy as np
from pydantic import BaseModel, Field

from ..errors import ProviderError
from ..models import Candles
from .indicators import Series

LENGTH = 50
HISTORY = 400
MIN_RISK_DAYS = 60
EVIDENCE = (
    "In a test on 318 listings (2020 to 2026) with pass marks fixed in advance, holding only above the 50-day average "
    "added about 21% a year over the same exposure without timing (95% interval +1% to +43%). It still fell 72% at worst. "
    "Method and full results: https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/docs/EVIDENCE.md"
)


class Trend(BaseModel):
    state: Literal["above", "below", "unknown"] = Field(description="Last daily close against its 50-day average")
    sma_50d: float | None = Field(
        description="Simple average of the last 50 daily closes, which the rule uses. technicals.ema_50 is another kind of average"
    )
    distance_pct: float | None = Field(description="How far the last daily close is from the average")
    days_in_state: int | None = Field(description="Daily closes in a row on this side")
    evidence: str = EVIDENCE


class LossProfile(BaseModel):
    """What holding this asset has cost at bad moments. Past losses, not a limit on future ones."""

    days_used: int
    typical_day_pct: float = Field(description="Median size of a daily move, up or down")
    bad_day_pct: float = Field(description="Loss exceeded on 5% of days")
    bad_week_pct: float = Field(description="Loss exceeded in 5% of 7-day periods")
    worst_week_pct: float
    max_drawdown_pct: float = Field(description="Largest fall from a high in this period")


def above_average(close: Series, length: int) -> Series:
    """1 where the close is above the simple average of the last `length` closes, itself included."""
    out = np.zeros(len(close))
    if len(close) >= length:
        total = np.concatenate([[0.0], np.cumsum(close)])
        out[length - 1 :] = close[length - 1 :] > (total[length:] - total[:-length]) / length
    return out


def trend(daily: Candles) -> Trend:
    close = np.array([c.close for c in daily.candles])
    if len(close) < LENGTH:
        return Trend(state="unknown", sma_50d=None, distance_pct=None, days_in_state=None)
    side = above_average(close, LENGTH)[LENGTH - 1 :]
    changes = np.flatnonzero(side != side[-1])
    average = float(close[-LENGTH:].mean())
    return Trend(
        state="above" if side[-1] else "below", sma_50d=average, distance_pct=float(close[-1] / average - 1) * 100,
        days_in_state=len(side) - (int(changes[-1]) + 1 if len(changes) else 0),
    )  # fmt: skip


def loss_profile(daily: Candles) -> LossProfile:
    close = np.array([c.close for c in daily.candles])
    if len(close) < MIN_RISK_DAYS:
        raise ProviderError(
            f"{daily.pair} has only {len(close)} days of history on {daily.venue}; {MIN_RISK_DAYS} are needed."
        )
    day, week = close[1:] / close[:-1] - 1, close[7:] / close[:-7] - 1

    def loss(value: float) -> float:
        return max(0.0, -float(value)) * 100

    return LossProfile(
        days_used=len(close), typical_day_pct=float(np.median(np.abs(day))) * 100,
        bad_day_pct=loss(np.quantile(day, 0.05)), bad_week_pct=loss(np.quantile(week, 0.05)),
        worst_week_pct=loss(week.min()), max_drawdown_pct=float((1 - close / np.maximum.accumulate(close)).max()) * 100,
    )  # fmt: skip
