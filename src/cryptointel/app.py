"""Builds every service once and runs the background work."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from .alerts import AlertCenter
from .analytics.signals import Analyst
from .config import Settings, adopt_legacy_data
from .journal.journal import Journal
from .notify import Notifier
from .providers.exchanges import MarketData
from .providers.http import Http
from .providers.reference import Reference
from .storage import Storage
from .streams import StreamHub
from .trading.autopilot import Autopilot
from .trading.broker import Broker
from .trading.exits import ExitKeeper
from .trading.ledger import Ledger

log = logging.getLogger(__name__)
VALUATION_SECONDS = 300


class App:
    def __init__(self, settings: Settings | None = None, http: Http | None = None):
        self.settings = settings or Settings()
        adopt_legacy_data(self.settings)
        self.http = http or Http()
        self.storage = Storage(self.settings.database_path)
        self.market = MarketData(self.http, self.settings.venues)
        self.reference = Reference(self.http, self.settings)
        self.streams = StreamHub(self.market)
        self.ledger = Ledger(self.storage, self.settings.starting_cash)
        self.broker = Broker(self.ledger, self.market, self.settings)
        self.analyst = Analyst(self.market, self.reference, self.storage)
        self.autopilot = Autopilot(self.broker, self.analyst)
        self.exits = ExitKeeper(self.broker)
        self.notifier = Notifier(self.http, self.settings)
        self.journal = Journal(self.storage, self.market)
        self.alerts = AlertCenter(self.storage, self.market, self.reference, self.streams, self.notifier, self.settings)

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        tasks = [asyncio.create_task(self.alerts.run()), asyncio.create_task(self._watch_exits()),
                 asyncio.create_task(self._housekeeping())]  # fmt: skip
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.close()

    async def close(self) -> None:
        await self.streams.close()
        await self.http.close()
        self.storage.close()

    async def check_exits(self) -> list[str]:
        messages = await self.exits.check()
        for message in messages:
            await self.notifier.send(message)
        return messages

    async def _watch_exits(self) -> None:
        while True:
            try:
                await self.check_exits()
            except Exception:
                log.exception("Checking stops failed")
            await asyncio.sleep(self.settings.alert_interval_seconds)

    async def _housekeeping(self) -> None:
        """Keep the equity history and signal outcomes current while nobody is asking."""
        while True:
            await asyncio.sleep(VALUATION_SECONDS)
            try:
                if self.ledger.account().positions:
                    await self.broker.portfolio()
                await self.analyst.score_due()
            except Exception:
                log.exception("Background update failed")
