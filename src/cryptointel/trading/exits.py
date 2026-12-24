"""
Stop-loss, take-profit and trailing stops for paper positions.

They are checked against closed one-minute candles while a server or the scheduled check runs. After a break, the missed
candles are replayed in order, so a stop that was crossed in the meantime fills at the price of that moment, not at
today's. When one candle touches both prices, the worse one counts, because the order within a candle is unknown.
"""

import logging
import math
from datetime import datetime, timedelta
from decimal import Decimal

from pydantic import BaseModel, Field

from ..errors import InvalidInput, OrderRejected, ProviderError
from ..models import Candle, utcnow
from ..providers.exchanges import INTERVALS
from ..symbols import Pair, parse_pair
from .broker import Broker

log = logging.getLogger(__name__)
SLIPPAGE = 0.0005  # stops sell into a falling market


class Protection(BaseModel):
    asset: str
    stop_price: float | None
    take_profit_price: float | None
    trail_pct: float | None
    trailing_stop_price: float | None = Field(description="Where the trailing stop is now")
    effective_stop_price: float | None = Field(
        description="The stop that counts: the higher of stop_price and trailing_stop_price"
    )
    checked_until: datetime = Field(
        description="Every price up to here has been compared with the stops. Only finished one-minute candles count, so this first "
        "moves up to two and a half minutes after the stop is set"
    )
    last_checked_at: datetime | None = Field(description="When the checker last ran. Null until its first run")
    last_error: str | None = Field(description="Why the last check failed, if it did. It is repeated until it works")
    note: str = (
        "Whichever is reached first, effective_stop_price or take_profit_price, sells the whole position, also if you buy more. If one "
        "candle touches both, the stop counts. Closing the position removes these. Checked only while the server or the scheduled check runs; missed "
        "time is replayed afterwards at the prices of that moment."
    )


def stops(fixed: float | None, trail_pct: float | None, high: float) -> tuple[float | None, float | None]:
    """The trailing stop, and the one that counts: the higher of the two, because the price reaches it first."""
    trailing = high * (1 - trail_pct / 100) if trail_pct else None
    return trailing, max((s for s in (fixed, trailing) if s is not None), default=None)


def trigger(candle: Candle, stop: float | None, target: float | None) -> tuple[float, str] | None:
    """The fill price before slippage and the reason, if this candle closes the position."""
    if stop is not None and candle.low <= stop:
        return min(stop, candle.open), "stop"  # a gap fills at the open, below the stop
    if target is not None and candle.high >= target:
        return max(target, candle.open), "take-profit"
    return None


def _interval(gap: timedelta) -> str:
    return "1m" if gap <= timedelta(hours=16) else "5m" if gap <= timedelta(days=60) else "1h"


class ExitKeeper:
    def __init__(self, broker: Broker):
        self.broker, self.db = broker, broker.ledger.storage.db

    async def protect(
        self, symbol: str, stop: float | None, target: float | None, trail_pct: float | None
    ) -> Protection | None:
        """Replace a position's exits. With no values at all they are removed."""
        pair = parse_pair(symbol, self.broker.settings.default_quote)
        if pair.base not in self.broker.ledger.account().positions:
            raise InvalidInput(f"The paper account holds no {pair.base}.")
        if stop is None and target is None and trail_pct is None:
            self.db.execute("DELETE FROM exits WHERE asset = ?", (pair.base,))
            return None
        if any(v is not None and not (math.isfinite(v) and v > 0) for v in (stop, target, trail_pct)):
            raise InvalidInput("Prices and percentages must be positive numbers.")
        if trail_pct is not None and not 0.5 <= trail_pct <= 90:
            raise InvalidInput("trail_pct must be between 0.5 and 90.")
        price = (await self.broker.market.ticker(pair)).last
        if stop is not None and stop >= price:
            raise InvalidInput(f"The stop ({stop:g}) must be below the current price ({price:g}).")
        if target is not None and target <= price:
            raise InvalidInput(f"The take-profit ({target:g}) must be above the current price ({price:g}).")
        now = utcnow().isoformat()
        self.db.execute(
            "INSERT OR REPLACE INTO exits (asset, stop, target, trail_pct, high, created_at, checked_at) VALUES (?,?,?,?,?,?,?)",
            (pair.base, stop, target, trail_pct, price, now, now),
        )
        return self.active()[pair.base]

    def active(self) -> dict[str, Protection]:
        found = {}
        for r in self.db.execute("SELECT * FROM exits ORDER BY asset"):
            trailing, stop = stops(r["stop"], r["trail_pct"], r["high"])
            found[r["asset"]] = Protection(
                asset=r["asset"], stop_price=r["stop"], take_profit_price=r["target"], trail_pct=r["trail_pct"],
                trailing_stop_price=trailing, effective_stop_price=stop, checked_until=r["checked_at"],
                last_checked_at=r["looked_at"], last_error=r["error"],
            )  # fmt: skip
        return found

    async def check(self) -> list[str]:
        """Look at every candle since the last check. Returns a message for each position that was closed."""
        messages = []
        for row in self.db.execute("SELECT * FROM exits").fetchall():
            error = None
            try:
                if message := await self._check(row):
                    messages.append(message)
            except ProviderError as exc:  # nothing is lost: the next check starts from the same moment
                error = str(exc)
                log.warning("Exit check for %s failed: %s", row["asset"], exc)
            except Exception:  # the other positions still need their check
                error = "Internal error; see the server log"
                log.exception("Exit check for %s failed", row["asset"])
            self.db.execute("UPDATE exits SET looked_at = ?, error = ? WHERE asset = ? AND created_at = ?",
                            (utcnow().isoformat(), error, row["asset"], row["created_at"]))  # fmt: skip
        return messages

    async def _check(self, row) -> str | None:  # noqa: ANN001
        asset, now = row["asset"], utcnow()
        checked, created = datetime.fromisoformat(row["checked_at"]), datetime.fromisoformat(row["created_at"])
        interval = _interval(now - checked)
        step = timedelta(seconds=INTERVALS[interval])
        if now - checked < step:
            return None
        pair = Pair(asset, self.broker.settings.default_quote)
        data = await self.broker.market.candles(pair, interval, int((now - checked) / step) + 2)
        high, until = row["high"], checked
        for candle in data.candles:
            # A candle that began before the exits existed may hold prices from before them
            if candle.open_time + step <= checked or candle.open_time < created:
                continue
            trailing, stop = stops(row["stop"], row["trail_pct"], high)
            if hit := trigger(candle, stop, row["target"]):
                price, reason = hit
                if reason == "stop":
                    price *= 1 - SLIPPAGE
                    reason = "trailing stop" if stop == trailing else "stop"
                return self._close(
                    pair, row, price, f"{reason} reached at {candle.open_time:%Y-%m-%d %H:%M} UTC", data.venue
                )
            high, until = max(high, candle.high), max(until, candle.open_time + step)
        # Only if nobody changed the exits meanwhile
        self.db.execute("UPDATE exits SET high = ?, checked_at = ? WHERE asset = ? AND created_at = ? AND checked_at = ?",
                        (high, until.isoformat(), asset, row["created_at"], row["checked_at"]))  # fmt: skip
        return None

    def _close(self, pair: Pair, row, price: float, reason: str, venue: str) -> str | None:  # noqa: ANN001
        ledger, fill = self.broker.ledger, Decimal(str(price))
        with ledger.storage.transaction() as db:
            # Another process may have closed the position or replaced the exits a moment ago
            claimed = db.execute(
                "DELETE FROM exits WHERE asset = ? AND created_at = ?", (pair.base, row["created_at"])
            ).rowcount
            held = ledger.account().positions.get(pair.base)
            if not claimed or held is None:
                return None
            value = held.quantity * fill
            fee = value * Decimal(str(self.broker.settings.fee_bps)) / 10_000
            try:
                pnl = ledger.sell(pair.base, held.quantity, value, fee)
            except OrderRejected:
                log.exception("Exit for %s failed", pair.base)
                return None
            ledger.record_order(
                pair=str(pair), side="sell", status="filled", requested=held.quantity, filled=held.quantity, average_price=fill,
                fee=fee, realized_pnl=pnl, slippage_bps=SLIPPAGE * 10_000 if "stop" in reason else 0.0, venue=venue, reason=reason,
            )  # fmt: skip
            message = f"Paper position closed: sold {held.quantity:f} {pair.base} at {price:g} ({reason}). Result {pnl:+,.2f} USD."
            db.execute(
                "INSERT INTO alert_events (rule_id, time, message) VALUES (0, ?, ?)", (utcnow().isoformat(), message)
            )
        return message
