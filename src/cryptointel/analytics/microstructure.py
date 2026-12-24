"""Order book and trade flow metrics. One instance per pair: state is never shared between symbols."""

import math
from collections import deque

from pydantic import BaseModel, Field

from ..models import Book, Trade


class BookMetrics(BaseModel):
    mid: float
    spread_bps: float
    microprice: float = Field(description="Mid price weighted by the size on the opposite side")
    top_5_weighted_imbalance: float = Field(
        description="(bid - ask) / (bid + ask) of the quantities on the five best levels, where level n counts exp(-n/2) "
        "and the best level is n = 0. Near-term pressure, so it often differs from depth_imbalance"
    )
    bid_depth_usd: float = Field(description="Quoted value within 0.5% of mid, as far as the snapshot reaches")
    ask_depth_usd: float
    depth_imbalance: float = Field(description="(bid - ask) / (bid + ask) of the two depths above, -1 to 1")


class FlowMetrics(BaseModel):
    window_seconds: float
    order_flow_imbalance: float = Field(description="Net top-of-book order flow over average top-of-book size")
    taker_buy_share: float | None = Field(description="Share of traded volume bought by takers, 0 to 1")
    traded_usd: float
    vpin: float | None = Field(description="Order flow toxicity, 0 to 1. Null until 20 volume buckets have filled")


def book_metrics(book: Book) -> BookMetrics:
    bid, ask, mid = book.bids[0], book.asks[0], book.mid
    top = bid.quantity + ask.quantity
    bids = sum(math.exp(-0.5 * i) * x.quantity for i, x in enumerate(book.bids[:5]))
    asks = sum(math.exp(-0.5 * i) * x.quantity for i, x in enumerate(book.asks[:5]))
    bid_depth = sum(x.price * x.quantity for x in book.bids if x.price >= mid * 0.995)
    ask_depth = sum(x.price * x.quantity for x in book.asks if x.price <= mid * 1.005)
    return BookMetrics(
        mid=mid, spread_bps=book.spread_bps,
        microprice=(bid.quantity * ask.price + ask.quantity * bid.price) / top if top else mid,
        top_5_weighted_imbalance=(bids - asks) / (bids + asks) if bids + asks else 0.0,
        bid_depth_usd=bid_depth, ask_depth_usd=ask_depth,
        depth_imbalance=(bid_depth - ask_depth) / (bid_depth + ask_depth) if bid_depth + ask_depth else 0.0,
    )  # fmt: skip


class Vpin:
    """Average absolute buy/sell imbalance over equal-volume buckets. A trade can span several buckets."""

    BUCKETS = 20

    def __init__(self, bucket_volume: float):
        self.bucket_volume = bucket_volume
        self._imbalances: deque[float] = deque(maxlen=self.BUCKETS)
        self._buys = self._total = 0.0

    def add(self, trade: Trade) -> None:
        # Volume beyond a full window would only overwrite the same buckets again
        left = min(trade.quantity, self.bucket_volume * (self.BUCKETS + 1))
        while left > 0:
            take = min(left, self.bucket_volume - self._total)
            self._total += take
            self._buys += take if trade.taker_buy else 0
            left -= take
            if self._total >= self.bucket_volume * (1 - 1e-12):
                self._imbalances.append(abs(2 * self._buys - self._total) / self._total)
                self._buys = self._total = 0.0

    @property
    def value(self) -> float | None:
        full = len(self._imbalances) == self.BUCKETS
        return sum(self._imbalances) / self.BUCKETS if full else None


class FlowTracker:
    """Rolling order flow over the last `window` seconds."""

    def __init__(self, daily_volume: float, window: float = 60):
        self.window = window
        self.vpin = Vpin(max(daily_volume / 2880, 1e-9))  # one bucket is about 30 seconds of average trading
        self._previous: Book | None = None
        self._flow: deque[tuple[float, float, float]] = deque()  # time, order flow, top-of-book size
        self._trades: deque[tuple[float, float, bool]] = deque()  # time, value, taker bought

    def on_book(self, now: float, book: Book) -> None:
        if (old := self._previous) is not None:
            b0, b1, a0, a1 = old.bids[0], book.bids[0], old.asks[0], book.asks[0]
            # Cont, Kukanov & Stoikov (2014): queue changes at the best quotes
            flow = (b1.quantity if b1.price >= b0.price else 0) - (b0.quantity if b1.price <= b0.price else 0)
            flow -= (a1.quantity if a1.price <= a0.price else 0) - (a0.quantity if a1.price >= a0.price else 0)
            self._flow.append((now, flow, (b1.quantity + a1.quantity) / 2))
        self._previous = book
        self._trim(now)

    def on_trade(self, now: float, trade: Trade) -> None:
        self._trades.append((now, trade.price * trade.quantity, trade.taker_buy))
        self.vpin.add(trade)
        self._trim(now)

    def _trim(self, now: float) -> None:
        for queue in (self._flow, self._trades):
            while queue and queue[0][0] < now - self.window:
                queue.popleft()

    def metrics(self) -> FlowMetrics:
        size = sum(s for _, _, s in self._flow) / len(self._flow) if self._flow else 0
        total = sum(v for _, v, _ in self._trades)
        return FlowMetrics(
            window_seconds=self.window,
            order_flow_imbalance=sum(f for _, f, _ in self._flow) / size if size else 0.0,
            taker_buy_share=sum(v for _, v, buy in self._trades if buy) / total if total else None,
            traded_usd=total, vpin=self.vpin.value,
        )  # fmt: skip
