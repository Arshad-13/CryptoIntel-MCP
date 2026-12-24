"""Alert rules that are checked in the background for as long as a server is running."""

import asyncio
import logging
import math
import sqlite3
from datetime import datetime, timedelta
from typing import Any, Literal, get_args

from pydantic import BaseModel, Field

from .config import Settings
from .errors import InvalidInput, ProviderError
from .models import utcnow
from .notify import Notifier
from .providers.exchanges import MarketData
from .providers.reference import Reference
from .storage import Storage
from .streams import StreamHub
from .symbols import Pair, parse_pair

log = logging.getLogger(__name__)
Condition = Literal["price_above", "price_below", "move_24h_pct", "funding_pct", "anomaly"]
MAX_RULES = 100


class AlertRule(BaseModel):
    id: int
    pair: str
    condition: Condition
    threshold: float | None
    repeat_minutes: int | None = Field(description="Null means the alert fires once and then turns off")
    active: bool
    created_at: datetime
    last_fired_at: datetime | None
    last_error: str | None


class AlertEvent(BaseModel):
    id: int
    rule_id: int = Field(description="0 for a paper position closed by its stop or take-profit")
    time: datetime
    message: str
    read: bool


class AlertCenter:
    def __init__(self, storage: Storage, market: MarketData, reference: Reference, streams: StreamHub, notifier: Notifier,
                 settings: Settings):  # fmt: skip
        self.storage, self.market, self.reference = storage, market, reference
        self.streams, self.notifier, self.settings = streams, notifier, settings

    async def create(
        self, symbol: str, condition: Condition, threshold: float | None = None, repeat_minutes: int | None = None
    ) -> AlertRule:
        pair = parse_pair(symbol, self.settings.default_quote)
        if condition not in get_args(Condition):
            raise InvalidInput(f"Unknown condition. Use one of: {', '.join(get_args(Condition))}.")
        if repeat_minutes is not None and not 1 <= repeat_minutes <= 10_080:
            raise InvalidInput("repeat_minutes must be between 1 and 10080 (one week).")
        if condition == "anomaly":
            threshold = None
            await self.streams.start(pair)
        else:
            if threshold is None or not math.isfinite(threshold) or threshold <= 0:
                raise InvalidInput("This condition needs a threshold above 0.")
            # Fail now, not silently in the background, if the data does not exist
            await (self.reference.derivatives(pair) if condition == "funding_pct" else self.market.ticker(pair))
        with self.storage.transaction() as db:
            if db.execute("SELECT count(*) FROM alert_rules WHERE active").fetchone()[0] >= MAX_RULES:
                raise InvalidInput(f"At most {MAX_RULES} alerts can be active. Delete some first.")
            cursor = db.execute(
                "INSERT INTO alert_rules (pair, condition, threshold, repeat_minutes, created_at) VALUES (?, ?, ?, ?, ?)",
                (str(pair), condition, threshold, repeat_minutes, utcnow().isoformat()),
            )
        return self._rule(
            self.storage.db.execute("SELECT * FROM alert_rules WHERE id = ?", (cursor.lastrowid,)).fetchone()
        )

    async def stop_stream(self, pair: Pair) -> None:
        """Stop a stream, unless an anomaly alert would only start it again."""
        self.streams.get(pair)
        needed = [r.id for r in self.rules() if r.condition == "anomaly" and r.pair == str(pair)]
        if needed:
            names = ", ".join(f"alert {i}" for i in needed)
            raise InvalidInput(f"{names} needs the {pair} stream. Delete it first with delete_alert.")
        await self.streams.stop(pair)

    def rules(self, active_only: bool = True) -> list[AlertRule]:
        where = "WHERE active" if active_only else ""
        return [self._rule(r) for r in self.storage.db.execute(f"SELECT * FROM alert_rules {where} ORDER BY id")]

    def events(self, unread_only: bool = True, limit: int = 50, mark_read: bool = True) -> list[AlertEvent]:
        where = "WHERE NOT read" if unread_only else ""
        with self.storage.transaction() as db:
            rows = db.execute(f"SELECT * FROM alert_events {where} ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            if mark_read:
                db.executemany("UPDATE alert_events SET read = 1 WHERE id = ?", [(r["id"],) for r in rows])
        return [AlertEvent(**dict(r)) for r in rows]

    async def release_streams(self) -> list[str]:
        """Stop streams that only an anomaly alert started, once no active alert needs them."""
        needed = {r.pair for r in self.rules() if r.condition == "anomaly"}
        stopped = []
        for pair, stream in list(self.streams.streams.items()):
            if not stream.watched and str(pair) not in needed and pair in self.streams.streams:
                stopped.append(str(pair))
                await self.streams.stop(pair)
        return stopped

    async def delete(self, rule_id: int) -> list[str]:
        """Returns the pairs whose stream stopped because of it."""
        with self.storage.transaction() as db:
            if db.execute("DELETE FROM alert_rules WHERE id = ?", (rule_id,)).rowcount == 0:
                raise InvalidInput(f"There is no alert with id {rule_id}.")
        return await self.release_streams()

    async def run(self) -> None:
        while True:
            try:
                await self.check()
            except Exception:
                log.exception("Alert check failed")
            await asyncio.sleep(self.settings.alert_interval_seconds)

    async def check(self, streams: bool = True) -> list[str]:
        """Evaluate every active rule once and return the messages that fired. Anomaly rules need live streams."""
        now = utcnow()
        due = [
            r for r in self.rules()
            if (streams or r.condition != "anomaly")
            and (r.last_fired_at is None or now - r.last_fired_at >= timedelta(minutes=r.repeat_minutes or 0))
        ]  # fmt: skip
        # Rules for one pair share requests, because providers cache results for a few seconds
        results = await asyncio.gather(*(self._evaluate(r) for r in due), return_exceptions=True)
        fired = []
        for rule, result in zip(due, results, strict=True):
            error = str(result) if isinstance(result, ProviderError) else None
            if isinstance(result, BaseException) and error is None:
                log.error("Alert %s failed", rule.id, exc_info=result)
                error = "Internal error; see the server log"
            if error != rule.last_error:
                self.storage.db.execute("UPDATE alert_rules SET last_error = ? WHERE id = ?", (error, rule.id))
            if isinstance(result, str) and self._fire(rule, result, now):
                fired.append(result)
        for message in fired:
            await self.notifier.send(message)
        if streams:  # also after an alert fired for the last time, or was deleted by another process
            await self.release_streams()
        return fired

    async def _evaluate(self, rule: AlertRule) -> str | None:
        """Return a message when the rule's condition holds."""
        base, quote = rule.pair.split("/")
        pair, limit = Pair(base, quote), rule.threshold or 0
        if rule.condition == "anomaly":
            stream = await self.streams.start(pair)  # also restores the stream after a restart
            last = rule.last_fired_at
            fresh = [a for a in stream.anomalies if (a.time > last if last else a.time >= rule.created_at)]
            return f"{rule.pair}: {fresh[-1].message}" if fresh else None
        if rule.condition == "funding_pct":
            rate = (await self.reference.derivatives(pair)).funding_rate_pct
            return f"{rule.pair} funding is {rate:+.4f}% (alert at ±{limit}%)." if abs(rate) >= limit else None
        ticker = await self.market.ticker(pair)
        if rule.condition == "move_24h_pct":
            change = ticker.change_24h_pct
            if change is None:
                raise ProviderError(f"{ticker.venue} does not report a 24 h change")
            return f"{rule.pair} moved {change:+.2f}% in 24 h (alert at ±{limit}%)." if abs(change) >= limit else None
        above = rule.condition == "price_above"
        if ticker.last >= limit if above else ticker.last <= limit:
            return f"{rule.pair} is at {ticker.last:g}, {'above' if above else 'below'} {limit:g}."
        return None

    def _fire(self, rule: AlertRule, message: str, now: datetime) -> bool:
        """Record the event unless another process has just done so."""
        with self.storage.transaction() as db:
            updated = db.execute(
                "UPDATE alert_rules SET last_fired_at = ?, active = ? WHERE id = ? AND active AND last_fired_at IS ?",
                (now.isoformat(), int(rule.repeat_minutes is not None), rule.id,
                 rule.last_fired_at.isoformat() if rule.last_fired_at else None),
            ).rowcount  # fmt: skip
            if updated:
                db.execute("INSERT INTO alert_events (rule_id, time, message) VALUES (?, ?, ?)",
                           (rule.id, now.isoformat(), message))  # fmt: skip
        return bool(updated)

    @staticmethod
    def _rule(row: sqlite3.Row) -> AlertRule:
        fields: dict[str, Any] = dict(row)
        return AlertRule(**fields)
