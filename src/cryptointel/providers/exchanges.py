"""Public market data from Binance, Kraken and Coinbase behind one interface."""

import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, TypeVar

from ..config import Venue
from ..errors import InvalidInput, NotListed, ProviderError
from ..models import Book, Candle, Candles, Level, Sourced, Ticker, Trade, Trades
from ..symbols import Pair
from .http import Http, HttpStatusError

INTERVALS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14_400, "1d": 86_400}
MAX_CANDLES = 20_000
T = TypeVar("T", bound=Sourced)


def _time(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def _levels(rows: list, limit: int) -> list[Level]:
    # Rows can carry extra fields (order count, timestamp) after price and quantity
    return [Level(price=float(r[0]), quantity=float(r[1])) for r in rows[:limit]]


class Exchange(ABC):
    venue: Venue

    def __init__(self, http: Http):
        self.http = http

    @abstractmethod
    async def ticker(self, pair: Pair) -> Ticker: ...

    @abstractmethod
    async def book(self, pair: Pair, limit: int) -> Book: ...

    @abstractmethod
    async def candles(self, pair: Pair, interval: str, limit: int) -> Candles:
        """Closed candles only, oldest first."""

    @abstractmethod
    async def trades(self, pair: Pair, limit: int) -> Trades:
        """Most recent trades, oldest first."""

    def _book(self, pair: Pair, bids: list, asks: list, limit: int, at: datetime) -> Book:
        if not bids or not asks:
            raise ProviderError(f"{self.venue} returned an empty order book for {pair}")
        return Book(
            venue=self.venue, pair=str(pair), fetched_at=at, bids=_levels(bids, limit), asks=_levels(asks, limit)
        )

    def _candles(self, pair: Pair, interval: str, rows: list[Candle], limit: int, at: datetime) -> Candles:
        closed = [c for c in rows if c.open_time.timestamp() + INTERVALS[interval] <= at.timestamp()]
        return Candles(venue=self.venue, pair=str(pair), fetched_at=at, interval=interval, candles=closed[-limit:])


class Binance(Exchange):
    venue = "binance"
    base = "https://api.binance.com/api/v3"

    async def _get(self, path: str, pair: Pair, ttl: float, **params: Any) -> tuple[Any, datetime]:
        try:
            return await self.http.get_json(
                f"{self.base}/{path}", {"symbol": pair.base + pair.quote, **params}, ttl=ttl
            )
        except HttpStatusError as exc:
            if isinstance(exc.body, dict) and exc.body.get("code") == -1121:
                raise NotListed(f"binance does not list {pair}") from None
            if exc.status == 451:
                raise ProviderError("binance is not available from this location") from None
            raise

    async def ticker(self, pair: Pair) -> Ticker:
        d, at = await self._get("ticker/24hr", pair, ttl=2)
        return Ticker(
            venue=self.venue, pair=str(pair), fetched_at=at, last=d["lastPrice"], bid=d["bidPrice"],
            ask=d["askPrice"], change_24h_pct=d["priceChangePercent"], high_24h=d["highPrice"],
            low_24h=d["lowPrice"], volume_24h_base=d["volume"],
        )  # fmt: skip

    async def book(self, pair: Pair, limit: int) -> Book:
        d, at = await self._get("depth", pair, ttl=0, limit=limit)
        return self._book(pair, d["bids"], d["asks"], limit, at)

    async def candles(self, pair: Pair, interval: str, limit: int) -> Candles:
        rows: list = []
        params: dict[str, Any] = {}
        while len(rows) <= limit:  # one extra, because the newest candle is still open
            page, at = await self._get("klines", pair, ttl=20, interval=interval, limit=1000, **params)
            rows = page + rows
            if len(page) < 1000:
                break
            params["endTime"] = page[0][0] - 1
        parsed = [
            Candle(open_time=_time(r[0] / 1000), open=r[1], high=r[2], low=r[3], close=r[4], volume=r[5]) for r in rows
        ]
        return self._candles(pair, interval, parsed, limit, at)

    async def trades(self, pair: Pair, limit: int) -> Trades:
        rows, at = await self._get("aggTrades", pair, ttl=0, limit=min(limit, 1000))
        trades = [Trade(time=_time(r["T"] / 1000), price=r["p"], quantity=r["q"], taker_buy=not r["m"]) for r in rows]
        return Trades(venue=self.venue, pair=str(pair), fetched_at=at, trades=trades)


class Kraken(Exchange):
    venue = "kraken"
    base = "https://api.kraken.com/0/public"
    renamed = {"BTC": "XBT", "DOGE": "XDG"}

    async def _get(self, path: str, pair: Pair, ttl: float, **params: Any) -> tuple[Any, datetime]:
        name = self.renamed.get(pair.base, pair.base) + self.renamed.get(pair.quote, pair.quote)
        data, at = await self.http.get_json(f"{self.base}/{path}", {"pair": name, **params}, ttl=ttl)
        if errors := data.get("error"):
            if any("Unknown asset pair" in e for e in errors):
                raise NotListed(f"kraken does not list {pair}")
            raise ProviderError(f"kraken error: {'; '.join(errors)}")
        # The payload sits under Kraken's own pair name; OHLC and Trades add a 'last' cursor beside it
        return next(v for k, v in data["result"].items() if k != "last"), at

    async def ticker(self, pair: Pair) -> Ticker:
        d, at = await self._get("Ticker", pair, ttl=2)
        # Index 1 is the rolling 24 h value. 'o' is today's open, not the price 24 h ago, so no 24 h change.
        return Ticker(
            venue=self.venue, pair=str(pair), fetched_at=at, last=d["c"][0], bid=d["b"][0], ask=d["a"][0],
            high_24h=d["h"][1], low_24h=d["l"][1], volume_24h_base=d["v"][1],
        )  # fmt: skip

    async def book(self, pair: Pair, limit: int) -> Book:
        d, at = await self._get("Depth", pair, ttl=0, count=min(limit, 500))
        return self._book(pair, d["bids"], d["asks"], limit, at)

    async def candles(self, pair: Pair, interval: str, limit: int) -> Candles:
        rows, at = await self._get("OHLC", pair, ttl=20, interval=INTERVALS[interval] // 60)
        parsed = [Candle(open_time=_time(r[0]), open=r[1], high=r[2], low=r[3], close=r[4], volume=r[6]) for r in rows]
        return self._candles(pair, interval, parsed, limit, at)

    async def trades(self, pair: Pair, limit: int) -> Trades:
        rows, at = await self._get("Trades", pair, ttl=0, count=min(limit, 1000))
        trades = [Trade(time=_time(r[2]), price=r[0], quantity=r[1], taker_buy=r[3] == "b") for r in rows]
        return Trades(venue=self.venue, pair=str(pair), fetched_at=at, trades=trades)


class Coinbase(Exchange):
    venue = "coinbase"
    base = "https://api.exchange.coinbase.com/products"

    async def _get(self, path: str, pair: Pair, ttl: float, **params: Any) -> tuple[Any, datetime]:
        try:
            return await self.http.get_json(f"{self.base}/{pair.base}-{pair.quote}/{path}", params, ttl=ttl)
        except HttpStatusError as exc:
            if exc.status == 404:
                raise NotListed(f"coinbase does not list {pair}") from None
            raise

    async def ticker(self, pair: Pair) -> Ticker:
        d, at = await self._get("ticker", pair, ttl=2)
        stats, _ = await self._get("stats", pair, ttl=30)
        last, opened = float(d["price"]), float(stats["open"])
        return Ticker(
            venue=self.venue, pair=str(pair), fetched_at=at, last=last, bid=d["bid"], ask=d["ask"],
            change_24h_pct=(last / opened - 1) * 100 if opened else None, high_24h=stats["high"],
            low_24h=stats["low"], volume_24h_base=stats["volume"],
        )  # fmt: skip

    async def book(self, pair: Pair, limit: int) -> Book:
        d, at = await self._get("book", pair, ttl=0, level=2)
        return self._book(pair, d["bids"], d["asks"], limit, at)

    async def candles(self, pair: Pair, interval: str, limit: int) -> Candles:
        if interval == "4h":
            raise NotListed("coinbase does not offer 4h candles")
        # Newest first, and ordered time, low, high, open, close, volume
        rows, at = await self._get("candles", pair, ttl=20, granularity=INTERVALS[interval])
        parsed = [
            Candle(open_time=_time(r[0]), low=r[1], high=r[2], open=r[3], close=r[4], volume=r[5])
            for r in reversed(rows)
        ]
        return self._candles(pair, interval, parsed, limit, at)

    async def trades(self, pair: Pair, limit: int) -> Trades:
        rows, at = await self._get("trades", pair, ttl=0, limit=min(limit, 1000))
        # 'side' is the resting order's side, so a resting sell means the taker bought
        trades = [
            Trade(time=r["time"], price=r["price"], quantity=r["size"], taker_buy=r["side"] == "sell")
            for r in reversed(rows)
        ]
        return Trades(venue=self.venue, pair=str(pair), fetched_at=at, trades=trades)


VENUES: dict[str, type[Exchange]] = {"binance": Binance, "kraken": Kraken, "coinbase": Coinbase}


class MarketData:
    """
    Tries venues in order until one can serve the exact pair.

    The quote currency is never changed: if nobody lists BTC/EUR the answer is an error, not BTC/USD.
    Naming a venue disables fallback.
    """

    COOLDOWN = 60.0

    def __init__(self, http: Http, order: list[Venue]):
        self.exchanges: dict[str, Exchange] = {name: VENUES[name](http) for name in order}
        self._down_until: dict[str, float] = {}

    async def ticker(self, pair: Pair, venue: str | None = None) -> Ticker:
        ticker = await self._first(venue, lambda ex: ex.ticker(pair), pair)
        missing = [
            k for k in ("change_24h_pct", "high_24h", "low_24h", "volume_24h_base") if getattr(ticker, k) is None
        ]
        if missing:
            ticker.notes.append(f"{ticker.venue} does not publish: {', '.join(missing)}.")
        # Venues report the last trade that happened, which in a quiet market can predate the current quotes
        if not ticker.bid * 0.9999 <= ticker.last <= ticker.ask * 1.0001:
            ticker.notes.append("The last trade is outside the current bid and ask, so it is probably out of date. "
                                "Use the bid and ask instead.")  # fmt: skip
        return ticker

    async def book(self, pair: Pair, limit: int = 20, venue: str | None = None) -> Book:
        if not 1 <= limit <= 5000:
            raise InvalidInput("Order book depth must be between 1 and 5000 levels.")
        return await self._first(venue, lambda ex: ex.book(pair, limit), pair)

    async def candles(self, pair: Pair, interval: str = "1h", limit: int = 200, venue: str | None = None) -> Candles:
        if interval not in INTERVALS:
            raise InvalidInput(f"Unknown interval '{interval}'. Use one of: {', '.join(INTERVALS)}.")
        if not 1 <= limit <= MAX_CANDLES:
            raise InvalidInput(f"Candle count must be between 1 and {MAX_CANDLES}.")
        return await self._first(venue, lambda ex: ex.candles(pair, interval, limit), pair)

    async def trades(self, pair: Pair, limit: int = 500, venue: str | None = None) -> Trades:
        return await self._first(venue, lambda ex: ex.trades(pair, limit), pair)

    async def _first(self, venue: str | None, call: Callable[[Exchange], Awaitable[T]], pair: Pair) -> T:
        if venue is not None:
            if venue.lower() not in self.exchanges:
                raise InvalidInput(f"Unknown venue '{venue}'. Use one of: {', '.join(self.exchanges)}.")
            return await call(self.exchanges[venue.lower()])

        # Venues that failed in the last minute go last, so an outage does not slow every request
        now = time.monotonic()
        order = sorted(self.exchanges, key=lambda name: self._down_until.get(name, 0) > now)
        failures: list[ProviderError] = []
        for name in order:
            try:
                result = await call(self.exchanges[name])
            except NotListed as exc:
                failures.append(exc)
            except ProviderError as exc:
                self._down_until[name] = now + self.COOLDOWN
                failures.append(exc)
            else:
                if failures:
                    result.notes.append(f"Used {name} because: {'; '.join(map(str, failures))}")
                return result
        if all(isinstance(f, NotListed) for f in failures):
            raise NotListed(f"No venue lists {pair}. Checked: {', '.join(order)}.")
        raise ProviderError(f"No venue could serve {pair}: {'; '.join(map(str, failures))}")
