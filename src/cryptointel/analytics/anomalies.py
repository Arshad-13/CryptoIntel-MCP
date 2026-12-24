"""
Flags unusual order book behaviour against the pair's own recent normal.

Nothing is reported until enough history exists. A value must then be far from the pair's typical level and
also well beyond its recent extremes, because in busy books thin moments and flickering orders are normal. A flag means "unusual", never "proven manipulation":
public data does not show who placed an order.
"""

from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import numpy as np
from pydantic import BaseModel

from ..models import Book, Trade

Kind = Literal["spread_shock", "depth_collapse", "volume_burst", "vanishing_orders"]


class Anomaly(BaseModel):
    kind: Kind
    time: datetime
    message: str
    ratio: float


@dataclass(frozen=True)
class _Normal:
    spread: float
    depth: float
    size: float
    volume: float
    spread_high: float
    depth_low: float
    volume_high: float
    cancels_high: float


@dataclass
class _Wall:
    quantity: float
    since: float
    traded: float = 0.0


class AnomalyDetector:
    SAMPLE_SECONDS = 0.5
    WARMUP = 360  # samples, three minutes
    HISTORY = 2400  # samples, twenty minutes
    PERSIST = 1.0  # seconds a spread or depth reading must last; single snapshots are noise
    COOLDOWN = 60.0  # seconds between two reports of the same kind

    EXTREME = 2.0  # how far beyond the 1st or 99th percentile of recent history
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
        self._cancels: deque[float] = deque(maxlen=self.HISTORY)
        self._recent: deque[tuple[float, float]] = deque()
        self._recent_value = 0.0
        self._next_sample = 0.0
        self._normal: _Normal | None = None
        self._walls: dict[tuple[str, float], _Wall] = {}
        self._vanished: dict[str, deque[float]] = {"bid": deque(), "ask": deque()}
        self._last: dict[str, float] = {}
        self._since: dict[str, float] = {}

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

        size = self._normal.size if self._normal else self._sizes[-1] if self._sizes else float("inf")
        self._track_walls(now, book, size * self.WALL_RATIO)
        found = self._check(now, spread, depth) if self._normal else []
        if now >= self._next_sample:
            self._next_sample = now + self.SAMPLE_SECONDS
            self._spreads.append(spread)
            self._depths.append(depth)
            self._sizes.append(float(np.median([x.quantity for x in (*book.bids, *book.asks)])))
            self._volumes.append(self._recent_value)
            self._cancels.append(max(len(v) for v in self._vanished.values()))
            if self.ready and (
                self._normal is None or len(self._spreads) % 20 == 0 or len(self._spreads) == self.HISTORY
            ):
                self._normal = _Normal(
                    spread=float(np.median(self._spreads)), spread_high=float(np.quantile(self._spreads, 0.99)),
                    depth=float(np.median(self._depths)), depth_low=float(np.quantile(self._depths, 0.01)),
                    volume=float(np.median(self._volumes)), volume_high=float(np.quantile(self._volumes, 0.99)),
                    size=float(np.median(self._sizes)), cancels_high=float(np.quantile(self._cancels, 0.99)),
                )  # fmt: skip
        return found

    def _check(self, now: float, spread: float, depth: float) -> list[Anomaly]:
        assert self._normal is not None
        n = self._normal
        found: list[Anomaly] = []

        def report(kind: Kind, ratio: float, message: str) -> None:
            if now - self._last.get(kind, -1e18) >= self.COOLDOWN:
                self._last[kind] = now
                found.append(Anomaly(kind=kind, time=datetime.fromtimestamp(now, UTC), message=message, ratio=ratio))

        def lasting(kind: Kind, condition: bool) -> bool:
            if not condition:
                self._since.pop(kind, None)
                return False
            return now - self._since.setdefault(kind, now) >= self.PERSIST

        if lasting(
            "spread_shock",
            spread > max(n.spread * self.SPREAD_RATIO, n.spread + self.SPREAD_MIN_BPS, n.spread_high * self.EXTREME),
        ):
            report(
                "spread_shock",
                spread / max(n.spread, 1e-9),
                f"Spread is {spread:.2f} bps; normally {n.spread:.2f} bps.",
            )
        if lasting("depth_collapse", depth < min(n.depth * self.DEPTH_RATIO, n.depth_low / self.EXTREME)):
            report("depth_collapse", depth / n.depth,
                   f"The thinner side of the visible book holds ${depth:,.0f}; normally ${n.depth:,.0f}.")  # fmt: skip
        volume = self._recent_value
        if n.volume > 0 and volume > max(n.volume * self.VOLUME_RATIO, n.volume_high * self.EXTREME):
            report("volume_burst", volume / n.volume,
                   f"${volume:,.0f} traded in {self.VOLUME_WINDOW:.0f}s; normally ${n.volume:,.0f}.")  # fmt: skip
        for side, gone in self._vanished.items():
            if len(gone) >= max(self.WALL_COUNT, n.cancels_high * self.EXTREME):
                report("vanishing_orders", len(gone) / max(n.cancels_high, 1),
                       f"{len(gone)} large {side} orders appeared and were cancelled within {self.WALL_MAX_LIFE:.0f}s each in "
                       f"the last minute; usually at most {n.cancels_high:.0f}. This is consistent with spoofing, but is "
                       "not proof of it.")  # fmt: skip
        return found

    def _track_walls(self, now: float, book: Book, threshold: float) -> None:
        """Count large orders that were cancelled soon after they appeared, without trading."""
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
