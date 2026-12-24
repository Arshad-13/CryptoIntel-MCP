"""Data types shared by providers, analytics and tools."""

from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, computed_field

from .config import Venue


def utcnow() -> datetime:
    return datetime.now(UTC)


class Sourced(BaseModel):
    """Every market result says where it came from and how old it is."""

    venue: Venue
    pair: str
    fetched_at: datetime
    notes: list[str] = Field(default_factory=list)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def age_seconds(self) -> float:
        return round((utcnow() - self.fetched_at).total_seconds(), 1)


class Ticker(Sourced):
    last: float
    bid: float
    ask: float
    change_24h_pct: float | None = None
    high_24h: float | None = None
    low_24h: float | None = None
    volume_24h_base: float | None = None


class Level(BaseModel):
    model_config = ConfigDict(frozen=True)
    price: float
    quantity: float


class Book(Sourced):
    bids: list[Level]
    asks: list[Level]

    @property
    def mid(self) -> float:
        return (self.bids[0].price + self.asks[0].price) / 2

    @property
    def spread_bps(self) -> float:
        return (self.asks[0].price - self.bids[0].price) / self.mid * 10_000


class Candle(BaseModel):
    model_config = ConfigDict(frozen=True)
    open_time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float


class Candles(Sourced):
    interval: str
    candles: list[Candle]


class CandleTable(Sourced):
    """Candles as rows, which take about a third of the space of named fields."""

    interval: str
    columns: list[str] = ["open_time_utc", "open", "high", "low", "close", "volume"]
    rows: list[list[str | float]]

    @classmethod
    def of(cls, data: Candles) -> "CandleTable":
        rows: list[list[str | float]] = [
            [f"{c.open_time:%Y-%m-%d %H:%M}", c.open, c.high, c.low, c.close, float(f"{c.volume:.5g}")]
            for c in data.candles
        ]
        return cls(venue=data.venue, pair=data.pair, fetched_at=data.fetched_at, notes=data.notes,
                   interval=data.interval, rows=rows)  # fmt: skip


class Trade(BaseModel):
    model_config = ConfigDict(frozen=True)
    time: datetime
    price: float
    quantity: float
    taker_buy: bool


class Trades(Sourced):
    trades: list[Trade]
