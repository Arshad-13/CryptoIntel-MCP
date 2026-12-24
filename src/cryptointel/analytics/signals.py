"""
What can honestly be said about an asset: its slow trend, how large its bad weeks are, and context.

Earlier versions added up six factors into "buy" or "sell". On seven years of history that had no usable edge
(docs/EVIDENCE.md), so indicators, order book, funding and sentiment are now shown as context and never as votes.
"""

import asyncio
from datetime import datetime, timedelta

from pydantic import BaseModel, Field

from ..errors import ProviderError
from ..models import utcnow
from ..providers.exchanges import MarketData
from ..providers.reference import Derivatives, Reference, Sentiment
from ..storage import Storage
from ..symbols import Pair
from .indicators import TechnicalReport, technical_report
from .microstructure import BookMetrics, book_metrics
from .trend import HISTORY, LossProfile, Trend, loss_profile, trend

HORIZON = timedelta(days=7)
SOURCE = "trend-50d"
MIN_SCORED = 1000  # a 53% hit rate needs about 1,700 independent calls to tell from luck
CROWDED_FUNDING_PCT = 0.03


class MarketView(BaseModel):
    pair: str
    venue: str
    price: float
    summary: str
    trend: Trend
    losses: LossProfile | None = Field(description="How much holding this asset has lost in bad days and weeks")
    cautions: list[str] = Field(description="What argues against relying on the trend right now")
    technicals: TechnicalReport | None = Field(description="Context only. These did not predict direction in our tests")
    book: BookMetrics = Field(description="Context only. Fades within seconds")
    derivatives: Derivatives | None = Field(description="Context only")
    sentiment: Sentiment | None = Field(description="Context only. Betting against extremes lost money in our tests")
    unavailable: list[str]


class TrackRecord(BaseModel):
    source: str
    scored: int
    waiting: int
    hit_rate_pct: float | None = Field(description="Share of views where price then moved the way of the trend")
    average_return_pct: float | None = Field(description="Average move in the direction of the trend, before costs")
    baseline_up_rate_pct: float | None = Field(description="How often price simply rose over the same periods")
    horizon_hours: float
    verdict: str


def describe(pair: Pair, now: Trend) -> str:
    if now.state == "unknown" or now.distance_pct is None:
        return f"{pair} has too little daily history to judge its slow trend."
    return (
        f"{pair} has closed {now.state} its 50-day average for {now.days_in_state} days in a row, "
        f"{abs(now.distance_pct):.1f}% {now.state} it at the last close. This describes the trend; it is not a forecast."
    )


def cautions(now: Trend, losses: LossProfile | None, futures: Derivatives | None) -> list[str]:
    out = []
    if losses:
        out.append(
            f"In a bad week (1 in 20) this asset lost {losses.bad_week_pct:.0f}% or more; its worst week lost "
            f"{losses.worst_week_pct:.0f}%."
        )
    if now.distance_pct is not None and losses and abs(now.distance_pct) < losses.bad_day_pct:
        out.append("The price is close enough to the average that one ordinary bad or good day can flip the trend.")
    if now.days_in_state is not None and now.days_in_state <= 3:
        out.append("The trend only just changed. Many such changes reverse within days.")
    if futures and futures.funding_rate_avg_pct >= CROWDED_FUNDING_PCT:
        out.append(
            f"Futures traders pay {futures.funding_rate_avg_pct:.3f}% per period to be long. Crowded positions can make "
            "falls sharper."
        )
    return out


class Analyst:
    def __init__(self, market: MarketData, reference: Reference, storage: Storage):
        self.market, self.reference, self.storage = market, reference, storage

    async def view(self, pair: Pair, interval: str = "1d") -> MarketView:
        daily, book, derivatives, sentiment = await asyncio.gather(
            self.market.candles(pair, "1d", HISTORY), self.market.book(pair, 100),
            self.reference.derivatives(pair), self.reference.sentiment(), return_exceptions=True,
        )  # fmt: skip
        # Candles and the book are essential; the rest is context and may be missing
        if isinstance(daily, BaseException):
            raise daily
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

        losses = tech = None
        try:
            losses = loss_profile(daily)
        except ProviderError as exc:
            unavailable.append(f"losses: {exc}")
        try:
            tech = technical_report(daily if interval == "1d" else await self.market.candles(pair, interval, 300))
        except ProviderError as exc:
            unavailable.append(f"technicals: {exc}")
        now, metrics = trend(daily), book_metrics(book)
        if now.state != "unknown":
            self.log(pair, SOURCE, "up" if now.state == "above" else "down", metrics.mid, HORIZON)
        return MarketView(
            pair=str(pair), venue=book.venue, price=metrics.mid, summary=describe(pair, now), trend=now, losses=losses,
            cautions=cautions(now, losses, futures), technicals=tech, book=metrics, derivatives=futures, sentiment=mood,
            unavailable=unavailable,
        )  # fmt: skip

    def log(self, pair: Pair, source: str, direction: str, price: float, horizon: timedelta) -> None:
        """At most one entry per pair, source and day, so repeated questions do not inflate the record."""
        now = utcnow()
        with self.storage.transaction() as db:
            recent = db.execute("SELECT 1 FROM signals WHERE pair = ? AND source = ? AND time > ?",
                                (str(pair), source, (now - timedelta(days=1)).isoformat())).fetchone()  # fmt: skip
            if recent is None:
                db.execute(
                    "INSERT INTO signals (time, pair, source, direction, strength, price, horizon_seconds) VALUES (?,?,?,?,?,?,?)",
                    (now.isoformat(), str(pair), source, direction, 0, price, int(horizon.total_seconds())),
                )

    async def score_due(self) -> int:
        """Fill in the outcome of every logged signal whose horizon has passed."""
        now, scored = utcnow(), 0
        rows = self.storage.db.execute("SELECT * FROM signals WHERE return_pct IS NULL ORDER BY time").fetchall()
        by_pair: dict[str, list] = {}
        for row in rows:
            due = datetime.fromisoformat(row["time"]) + timedelta(seconds=row["horizon_seconds"])
            if due + timedelta(minutes=5) <= now:  # the candle covering `due` must have closed
                by_pair.setdefault(row["pair"], []).append((row, due))
        for name, due_rows in by_pair.items():
            base, quote = name.split("/")
            oldest = min(due for _, due in due_rows)
            # 5-minute candles reach back 17 days; for anything older hourly ones are close enough
            minutes = 5 if now - oldest < timedelta(days=16) else 60
            wanted = int((now - oldest).total_seconds() // (minutes * 60)) + 2
            try:
                data = await self.market.candles(
                    Pair(base, quote), f"{minutes}m" if minutes == 5 else "1h", min(wanted, 5000)
                )
            except ProviderError:
                continue
            closes = {c.open_time: c.close for c in data.candles}
            with self.storage.transaction() as db:
                for row, due in due_rows:
                    start = due.replace(minute=due.minute - due.minute % minutes, second=0, microsecond=0)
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
            gains = [move if side in ("up", "buy") else -move for side, move in done]
            n = len(done)
            retired = source != SOURCE
            records.append(TrackRecord(
                source=source, scored=n, waiting=len(rows) - n, horizon_hours=horizon / 3600,
                hit_rate_pct=100 * sum(g > 0 for g in gains) / n if n else None,
                average_return_pct=sum(gains) / n if n else None,
                baseline_up_rate_pct=100 * sum(m > 0 for _, m in done) / n if n else None,
                verdict="From the buy/sell checklist of versions 2.0 and 2.1, which failed its test and was removed. Kept for reference."
                if retired
                else f"Too few results to judge: {n} of at least {MIN_SCORED}. See docs/EVIDENCE.md for the test on past prices."
                if n < MIN_SCORED
                else "Compare the hit rate with the baseline, and the average return with trading costs.",
            ))  # fmt: skip
        return records
