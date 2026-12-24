"""
Flags unusual order book behaviour against the pair's own recent normal.

Nothing is reported until enough history exists, and every threshold is relative to that history, so a
$50,000 coin and a $0.05 coin are judged alike. A flag means "unusual", never "proven manipulation":
public data does not show who placed an order.
"""

from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from statistics import median
from typing import Literal

from pydantic import BaseModel

from ..models import Book, Trade

Kind = Literal["spread_shock", "depth_collapse", "volume_burst", "vanishing_orders"]


class Anomaly(BaseModel):
    kind: Kind
    time: datetime
    message: str
    ratio: float


@dataclass
class _Wall:
    quantity: float
    since: float
    traded: float = 0.0


class AnomalyDetector:
    SAMPLE_SECONDS = 0.5
    WARMUP = 240  # samples, two minutes
    HISTORY = 2400  # samples, twenty minutes
    COOLDOWN = 60.0  # seconds between two reports of the same kind

    SPREAD_RATIO, SPREAD_MIN_BPS = 8.0, 2.0
    DEPTH_RATIO = 0.2
    VOLUME_RATIO, VOLUME_WINDOW = 15.0, 10.0
    WALL_RATIO, WALL_MAX_LIFE, WALL_MIN_LIFE = 15.0, 10.0, 0.3
    WALL_COUNT, WALL_WINDOW = 5, 60.0

    def __init__(self) -> None:
        self._spreads: deque[float] = deque(maxlen=self.HISTORY)
        self._depths: deque[float] = deque(maxlen=self.HISTORY)
        self._sizes: deque[float] = deque(maxlen=self.HISTORY)
        self._volumes: deque[float] = deque(maxlen=self.HISTORY)
        self._recent: deque[tuple[float, float]] = deque()
        self._recent_value = 0.0
        self._next_sample = 0.0
        self._normal: tuple[float, float, float, float] | None = None
        self._walls: dict[tuple[str, float], _Wall] = {}
        self._vanished: dict[str, deque[float]] = {"bid": deque(), "ask": deque()}
        self._last: dict[str, float] = {}

    @property
    def ready(self) -> bool:
        return len(self._spreads) >= self.WARMUP

    @property
    def warmup_left_seconds(self) -> float:
        return max(0, self.WARMUP - len(self._spreads)) * self.SAMPLE_SECONDS

    def on_trade(self, now: float, trade: Trade) -> None:
        value = trade.price * trade.quantity
        self._recent.append((now, value))
        self._recent_value += value
        # A taker buy consumes asks, so it explains why an ask level shrank
        wall = self._walls.get(("ask" if trade.taker_buy else "bid", trade.price))
        if wall:
            wall.traded += trade.quantity

    def on_book(self, now: float, book: Book) -> list[Anomaly]:
        while self._recent and self._recent[0][0] < now - self.VOLUME_WINDOW:
            self._recent_value -= self._recent.popleft()[1]
        spread = book.spread_bps
        depth = min(sum(x.price * x.quantity for x in side) for side in (book.bids, book.asks))

        found = self._check(now, book, spread, depth) if self._normal else []
        if now >= self._next_sample:
            self._next_sample = now + self.SAMPLE_SECONDS
            self._spreads.append(spread)
            self._depths.append(depth)
            self._sizes.append(median(x.quantity for x in (*book.bids, *book.asks)))
            self._volumes.append(self._recent_value)
            if self.ready and (
                self._normal is None or len(self._spreads) % 20 == 0 or len(self._spreads) == self.HISTORY
            ):
                self._normal = (median(self._spreads), median(self._depths), median(self._sizes), median(self._volumes))
        return found

    def _check(self, now: float, book: Book, spread: float, depth: float) -> list[Anomaly]:
        assert self._normal is not None
        normal_spread, normal_depth, normal_size, normal_volume = self._normal
        found: list[Anomaly] = []

        def report(kind: Kind, ratio: float, message: str) -> None:
            if now - self._last.get(kind, -1e18) >= self.COOLDOWN:
                self._last[kind] = now
                found.append(Anomaly(kind=kind, time=datetime.fromtimestamp(now, UTC), message=message, ratio=ratio))

        if spread > max(normal_spread * self.SPREAD_RATIO, normal_spread + self.SPREAD_MIN_BPS):
            ratio = spread / max(normal_spread, 1e-9)
            report("spread_shock", ratio, f"Spread is {spread:.2f} bps; normally {normal_spread:.2f} bps.")
        if depth < normal_depth * self.DEPTH_RATIO:
            report("depth_collapse", depth / normal_depth,
                   f"The thinner side of the visible book holds ${depth:,.0f}; normally ${normal_depth:,.0f}.")  # fmt: skip
        if normal_volume > 0 and self._recent_value > normal_volume * self.VOLUME_RATIO:
            report("volume_burst", self._recent_value / normal_volume,
                   f"${self._recent_value:,.0f} traded in {self.VOLUME_WINDOW:.0f}s; normally ${normal_volume:,.0f}.")  # fmt: skip
        for side in self._track_walls(now, book, normal_size * self.WALL_RATIO):
            count = len(self._vanished[side])
            report("vanishing_orders", count,
                   f"{count} large {side} orders appeared and were cancelled within {self.WALL_MAX_LIFE:.0f}s each "
                   f"in the last minute. This is consistent with spoofing, but is not proof of it.")  # fmt: skip
        return found

    def _track_walls(self, now: float, book: Book, threshold: float) -> list[str]:
        """Return the sides on which many large orders were recently cancelled without trading."""
        flagged = []
        for side, levels in (("bid", book.bids), ("ask", book.asks)):
            visible = {x.price: x.quantity for x in levels}
            furthest = levels[-1].price
            for key in [k for k in self._walls if k[0] == side]:
                wall, price = self._walls[key], key[1]
                if visible.get(price, 0) >= wall.quantity * 0.2:
                    continue
                del self._walls[key]
                in_view = price >= furthest if side == "bid" else price <= furthest
                life = now - wall.since
                if in_view and wall.traded < wall.quantity * 0.2 and self.WALL_MIN_LIFE <= life <= self.WALL_MAX_LIFE:
                    self._vanished[side].append(now)
            for price, quantity in visible.items():
                if quantity >= threshold and (side, price) not in self._walls:
                    self._walls[(side, price)] = _Wall(quantity, now)
            gone = self._vanished[side]
            while gone and gone[0] < now - self.WALL_WINDOW:
                gone.popleft()
            if len(gone) >= self.WALL_COUNT:
                flagged.append(side)
        return flagged
