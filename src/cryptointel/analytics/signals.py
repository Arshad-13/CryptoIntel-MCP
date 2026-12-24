"""
A transparent rule-based market view, and a log that measures how such views turn out.

This is a weighted checklist, not a trained model. `strength` says how strongly the factors agree; it is
not a probability. The track record is the only evidence of whether it is any good.
"""

import asyncio
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field

from ..errors import ProviderError
from ..models import utcnow
from ..providers.exchanges import MarketData
from ..providers.reference import Derivatives, Reference, Sentiment
from ..storage import Storage
from ..symbols import Pair
from .indicators import TechnicalReport, technical_report
from .microstructure import BookMetrics, book_metrics

Direction = Literal["buy", "sell", "hold"]
THRESHOLD = 0.35
HORIZON = timedelta(hours=4)
SOURCE = "checklist-v1"


class Factor(BaseModel):
    name: str
    score: float = Field(ge=-1, le=1, description="-1 bearish to 1 bullish")
    weight: float
    reason: str


class MarketView(BaseModel):
    pair: str
    venue: str
    price: float
    direction: Direction
    strength: float = Field(description="-1 to 1 agreement between factors. Not a probability")
    method: str = "Weighted rule-based checklist; not a trained model"
    factors: list[Factor]
    technicals: TechnicalReport
    book: BookMetrics
    derivatives: Derivatives | None
    sentiment: Sentiment | None
    unavailable: list[str]


class TrackRecord(BaseModel):
    source: str
    scored: int
    waiting: int
    hit_rate_pct: float | None = Field(description="Share of buy/sell views where price moved the predicted way")
    average_return_pct: float | None = Field(description="Average move in the predicted direction, before costs")
    baseline_up_rate_pct: float | None = Field(description="How often price simply rose over the same periods")
    horizon_hours: float
    verdict: str


def _clip(value: float) -> float:
    return max(-1.0, min(1.0, value))


def score(tech: TechnicalReport, book: BookMetrics, derivatives: Derivatives | None,
          sentiment: Sentiment | None) -> list[Factor]:  # fmt: skip
    gap = (tech.ema_20 - tech.ema_50) / tech.atr_14 if tech.atr_14 else 0.0
    factors = [
        Factor(name="trend", weight=0.35, score=_clip(gap), reason=f"EMA 20 is {abs(gap):.1f} ATR {'above' if gap >= 0 else 'below'} EMA 50 on {tech.interval} candles; "
                      f"trend across all averages: {tech.trend}"),
        Factor(name="momentum", weight=0.25, score=_clip(tech.macd_histogram / tech.atr_14 * 4) if tech.atr_14 else 0,
               reason=f"MACD histogram {tech.macd_histogram:+.4g}"),
        Factor(name="stretch", weight=0.15, score=_clip((50 - tech.rsi_14) / 20) if abs(tech.rsi_14 - 50) > 20 else 0,
               reason=f"RSI {tech.rsi_14:.0f}; beyond 30 or 70 counts against the move"),
        Factor(name="order_book", weight=0.05, score=_clip(book.top_5_weighted_imbalance),
               reason=f"Weighted imbalance of the top 5 levels {book.top_5_weighted_imbalance:+.2f}; fades within seconds, so it weighs little"),
    ]  # fmt: skip
    if derivatives:
        rate = derivatives.funding_rate_avg_pct
        factors.append(Factor(name="funding", weight=0.1, score=_clip(-rate / 0.05) if abs(rate) > 0.02 else 0,
                              reason=f"Average funding {rate:+.4f}%; a crowded side counts against it"))  # fmt: skip
    if sentiment:
        value = sentiment.value
        factors.append(Factor(name="sentiment", weight=0.1, score=_clip((50 - value) / 50) if not 25 <= value <= 75 else 0,
                              reason=f"Fear & Greed {value} ({sentiment.label}); extremes are read as contrarian"))  # fmt: skip
    return factors


def combine(factors: list[Factor]) -> tuple[Direction, float]:
    strength = sum(f.score * f.weight for f in factors) / sum(f.weight for f in factors)
    return ("buy" if strength >= THRESHOLD else "sell" if strength <= -THRESHOLD else "hold"), round(strength, 3)


class Analyst:
    def __init__(self, market: MarketData, reference: Reference, storage: Storage):
        self.market, self.reference, self.storage = market, reference, storage

    async def view(self, pair: Pair, interval: str = "1h") -> MarketView:
        candles, book, derivatives, sentiment = await asyncio.gather(
            self.market.candles(pair, interval, 300), self.market.book(pair, 100),
            self.reference.derivatives(pair), self.reference.sentiment(), return_exceptions=True,
        )  # fmt: skip
        # Candles and the book are essential; the rest is context and may be missing
        if isinstance(candles, BaseException):
            raise candles
        if isinstance(book, BaseException):
            raise book
        unavailable = []
        for name, part in (("derivatives", derivatives), ("sentiment", sentiment)):
            if isinstance(part, ProviderError):
                unavailable.append(f"{name}: {part}")
            elif isinstance(part, BaseException):
                raise part
        futures = derivatives if isinstance(derivatives, Derivatives) else None
        mood = sentiment if isinstance(sentiment, Sentiment) else None

        tech, metrics = technical_report(candles), book_metrics(book)
        factors = score(tech, metrics, futures, mood)
        direction, strength = combine(factors)
        if interval == "1h":
            self.log(pair, SOURCE, direction, strength, metrics.mid, HORIZON)
        return MarketView(
            pair=str(pair), venue=book.venue, price=metrics.mid, direction=direction, strength=strength, factors=factors,
            technicals=tech, book=metrics, derivatives=futures, sentiment=mood, unavailable=unavailable,
        )  # fmt: skip

    def log(
        self, pair: Pair, source: str, direction: Direction, strength: float, price: float, horizon: timedelta
    ) -> None:
        """At most one entry per pair, source and hour, so repeated questions do not inflate the record."""
        now = utcnow()
        with self.storage.transaction() as db:
            recent = db.execute("SELECT 1 FROM signals WHERE pair = ? AND source = ? AND time > ?",
                                (str(pair), source, (now - timedelta(hours=1)).isoformat())).fetchone()  # fmt: skip
            if recent is None:
                db.execute(
                    "INSERT INTO signals (time, pair, source, direction, strength, price, horizon_seconds) VALUES (?,?,?,?,?,?,?)",
                    (now.isoformat(), str(pair), source, direction, strength, price, int(horizon.total_seconds())),
                )

    async def score_due(self) -> int:
        """Fill in the outcome of every logged signal whose horizon has passed."""
        now, scored = utcnow(), 0
        rows = self.storage.db.execute("SELECT * FROM signals WHERE return_pct IS NULL ORDER BY time").fetchall()
        by_pair: dict[str, list] = {}
        for row in rows:
            due = datetime.fromisoformat(row["time"]) + timedelta(seconds=row["horizon_seconds"])
            if due + timedelta(minutes=5) <= now:  # the 5-minute candle covering `due` must have closed
                by_pair.setdefault(row["pair"], []).append((row, due))
        for name, due_rows in by_pair.items():
            base, quote = name.split("/")
            oldest = min(due for _, due in due_rows)
            wanted = int((now - oldest).total_seconds() // 300) + 2
            try:
                data = await self.market.candles(Pair(base, quote), "5m", min(wanted, 5000))
            except ProviderError:
                continue
            closes = {c.open_time: c.close for c in data.candles}
            with self.storage.transaction() as db:
                for row, due in due_rows:
                    start = due.replace(minute=due.minute - due.minute % 5, second=0, microsecond=0)
                    if start in closes:
                        change = (closes[start] / row["price"] - 1) * 100
                        db.execute("UPDATE signals SET return_pct = ? WHERE id = ?", (change, row["id"]))
                        scored += 1
        return scored

    async def track_record(self) -> list[TrackRecord]:
        await self.score_due()
        records = []
        sources = self.storage.db.execute(
            "SELECT source, max(horizon_seconds) h FROM signals GROUP BY source"
        ).fetchall()
        for source, horizon in sources:
            rows = self.storage.db.execute(
                "SELECT direction, return_pct FROM signals WHERE source = ? AND direction != 'hold'", (source,)
            ).fetchall()
            done = [(r["direction"], r["return_pct"]) for r in rows if r["return_pct"] is not None]
            gains = [move if side == "buy" else -move for side, move in done]
            n = len(done)
            records.append(TrackRecord(
                source=source, scored=n, waiting=len(rows) - n, horizon_hours=horizon / 3600,
                hit_rate_pct=100 * sum(g > 0 for g in gains) / n if n else None,
                average_return_pct=sum(gains) / n if n else None,
                baseline_up_rate_pct=100 * sum(m > 0 for _, m in done) / n if n else None,
                verdict="Too few results to judge; at least 100 are needed." if n < 100
                else "Compare the hit rate with the baseline and the average return with trading costs.",
            ))  # fmt: skip
        return records
