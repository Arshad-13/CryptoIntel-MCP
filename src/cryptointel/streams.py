"""Live Binance order books and trades, with rolling metrics per pair."""

import asyncio
import json
import logging
import time
from collections import deque
from datetime import UTC, datetime
from typing import Any

import websockets
from pydantic import BaseModel

from .analytics.anomalies import Anomaly, AnomalyDetector
from .analytics.microstructure import BookMetrics, FlowMetrics, FlowTracker, book_metrics
from .errors import InvalidInput
from .models import Book, Level, Trade
from .providers.exchanges import MarketData
from .symbols import Pair

log = logging.getLogger(__name__)
URL = "wss://stream.binance.com:9443/stream?streams={s}@depth20@100ms/{s}@aggTrade"
MAX_STREAMS = 10
SILENCE_LIMIT = 30.0
MODEL_CADENCE = 0.25  # seconds between the snapshots DeepLOB was trained on
MODEL_WINDOW = 100


class StreamReport(BaseModel):
    pair: str
    venue: str = "binance"
    connected: bool
    running_seconds: float
    last_update_age_seconds: float | None
    book: BookMetrics | None
    flow: FlowMetrics | None
    anomalies: list[Anomaly]
    anomaly_status: str
    last_error: str | None


class PairStream:
    def __init__(self, pair: Pair, daily_volume: float):
        self.pair = pair
        self.started = time.time()
        self.connected = False
        self.watched = False  # started by the user, not only by an anomaly alert
        self.last_error: str | None = None
        self.book: Book | None = None
        self.book_time = 0.0
        self.flow = FlowTracker(daily_volume)
        self.detector = AnomalyDetector()
        self.anomalies: deque[Anomaly] = deque(maxlen=50)
        self.snapshots: deque[Book] = deque(maxlen=MODEL_WINDOW)
        self._next_snapshot = 0.0
        self.task: asyncio.Task[None] | None = None

    async def run(self) -> None:
        delay = 1.0
        while True:
            try:
                async with websockets.connect(URL.format(s=f"{self.pair.base}{self.pair.quote}".lower())) as socket:
                    while True:
                        message = await asyncio.wait_for(socket.recv(), SILENCE_LIMIT)
                        self.handle(json.loads(message), time.time())
                        self.connected, delay, self.last_error = True, 1.0, None
            except (OSError, TimeoutError, ValueError, KeyError, websockets.WebSocketException) as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                log.warning("Stream %s dropped, retrying in %.0fs: %s", self.pair, delay, self.last_error)
            finally:
                self.connected = False
                # A gap would corrupt anything that assumes consecutive snapshots
                self.snapshots.clear()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    def handle(self, frame: dict[str, Any], now: float) -> None:
        data = frame["data"]
        if frame["stream"].endswith("@aggTrade"):
            trade = Trade(time=datetime.fromtimestamp(data["T"] / 1000, UTC), price=data["p"], quantity=data["q"],
                          taker_buy=not data["m"])  # fmt: skip
            self.flow.on_trade(now, trade)
            self.detector.on_trade(now, trade)
            return
        if not data["bids"] or not data["asks"]:
            return
        # model_construct skips validation: these arrive ten times a second per pair
        book = Book.model_construct(
            venue="binance", pair=str(self.pair), fetched_at=datetime.fromtimestamp(now, UTC), notes=[],
            bids=[Level.model_construct(price=float(p), quantity=float(q)) for p, q in data["bids"]],
            asks=[Level.model_construct(price=float(p), quantity=float(q)) for p, q in data["asks"]],
        )  # fmt: skip
        self.book, self.book_time = book, now
        self.flow.on_book(now, book)
        self.anomalies.extend(self.detector.on_book(now, book))
        if now >= self._next_snapshot:
            self._next_snapshot = max(self._next_snapshot + MODEL_CADENCE, now + MODEL_CADENCE / 2)
            self.snapshots.append(book)

    def report(self) -> StreamReport:
        left = self.detector.warmup_left_seconds
        status = "watching" if self.detector.ready else f"learning normal behaviour, about {left:.0f}s left"
        return StreamReport(
            pair=str(self.pair), connected=self.connected, running_seconds=round(time.time() - self.started, 1),
            last_update_age_seconds=round(time.time() - self.book_time, 2) if self.book else None,
            book=book_metrics(self.book) if self.book else None, flow=self.flow.metrics() if self.book else None,
            anomalies=list(self.anomalies)[-10:], anomaly_status=status, last_error=self.last_error,
        )  # fmt: skip


class StreamHub:
    def __init__(self, market: MarketData):
        self.market = market
        self.streams: dict[Pair, PairStream] = {}

    async def start(self, pair: Pair) -> PairStream:
        if existing := self.streams.get(pair):
            return existing
        # Binance accepts unknown symbols and then stays silent, so check the listing first
        ticker = await self.market.ticker(pair, "binance")
        if existing := self.streams.get(pair):  # another call may have started it meanwhile
            return existing
        if len(self.streams) >= MAX_STREAMS:
            raise InvalidInput(f"At most {MAX_STREAMS} streams can run at once. Stop one first.")
        stream = self.streams[pair] = PairStream(pair, ticker.volume_24h_base or 0)
        stream.task = asyncio.create_task(stream.run(), name=f"stream {pair}")
        return stream

    def get(self, pair: Pair) -> PairStream:
        if pair not in self.streams:
            raise InvalidInput(f"No stream is running for {pair}. Start one with watch_market.")
        return self.streams[pair]

    async def stop(self, pair: Pair) -> None:
        task = self.get(pair).task
        del self.streams[pair]
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def close(self) -> None:
        for pair in list(self.streams):
            await self.stop(pair)
