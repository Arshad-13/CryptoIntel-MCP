"""Import, value and review the user's own trades."""

import asyncio
import hashlib
import sqlite3
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal
from statistics import median

from pydantic import BaseModel, Field

from ..errors import InvalidInput, ProviderError
from ..models import utcnow
from ..providers.exchanges import MAX_CANDLES, MarketData
from ..storage import Storage
from ..symbols import STABLECOINS, Pair
from .book import CASH, ZERO, Book, StoredTrade, build
from .formats import ImportedTrade, parse, read_file

DOLLARS = STABLECOINS | {"USD", "BUSD", "USDP"}
MIN_CLOSED = 30
PRIVACY = (
    "Trades are stored only on this computer, in the CryptoIntel data folder. Whatever the assistant reads to answer "
    "questions, such as holdings and results, is sent to your AI provider. Delete everything with forget_my_trades."
)


class ImportReport(BaseModel):
    imported: bool = Field(description="False means this was only a preview and nothing was saved")
    format: str
    new_trades: int
    already_imported: int
    possible_duplicates: int = Field(
        description="Trades that match one from another file in time, coin, side, quantity and price. Left out unless you ask to keep them"
    )
    first_trade: datetime | None
    last_trade: datetime | None
    assets: list[str]
    skipped: dict[str, int] = Field(description="Rows that are not spot trades, such as deposits or rewards")
    without_dollar_value: int = Field(description="Trades whose dollar value could not be found")
    notes: list[str]


class MyHolding(BaseModel):
    asset: str
    quantity: float
    cost_usd: float | None = Field(description="Including fees. Null when the cost of some coins is unknown")
    average_cost: float | None
    price: float | None
    value_usd: float | None
    unrealized_pnl_usd: float | None


class TradeReview(BaseModel):
    """Sales matched first in, first out. Only sales with a known cost count."""

    closed_sales: int
    win_rate_pct: float | None
    average_win_usd: float | None
    average_loss_usd: float | None
    best_sale: str | None
    worst_sale: str | None
    median_days_held_winners: float | None
    median_days_held_losers: float | None
    trades_per_month: float
    fees_usd: float
    fees_pct_of_traded_value: float | None
    same_money_in_bitcoin_pnl_usd: float | None = Field(
        description="Profit if every dollar had gone in and out of BTC at the same days' closing prices"
    )
    observations: list[str]


class MyTradesReport(BaseModel):
    trades: int
    first_trade: datetime
    last_trade: datetime
    holdings: list[MyHolding]
    holdings_value_usd: float | None
    realized_pnl_usd: float
    unrealized_pnl_usd: float | None
    total_pnl_usd: float | None
    unknown_cost: dict[str, float] = Field(description="Coins sold without a matching purchase in the imported files")
    review: TradeReview
    notes: list[str]


class Journal:
    def __init__(self, storage: Storage, market: MarketData):
        self.storage, self.market = storage, market

    async def load(self, path: str, confirm: bool, keep_possible_duplicates: bool = False) -> ImportReport:
        text = await asyncio.to_thread(read_file, path)
        parsed = await asyncio.to_thread(parse, text)
        # Exports often overlap, and one order can fill in identical parts, so equal rows are told apart by their count
        seen: Counter[str] = Counter()
        keyed: dict[str, ImportedTrade] = {}
        for t in parsed.trades:
            row = "|".join(map(str, (parsed.format, t.time.isoformat(), t.base, t.quote, t.side, t.quantity.normalize(),
                                     t.price.normalize(), t.fee.normalize(), t.fee_asset)))  # fmt: skip
            seen[row] += 1
            keyed[hashlib.sha256(f"{row}|{seen[row]}".encode()).hexdigest()] = t
        known = {r[0] for r in self.storage.db.execute("SELECT key FROM my_trades")}
        new = {k: t for k, t in keyed.items() if k not in known}
        twins = self._twins(new, set(keyed))
        if not keep_possible_duplicates:
            new = {k: t for k, t in new.items() if k not in twins}
        values = await self._dollar_values(list(new.values()))
        times = [t.time for t in new.values()]
        if confirm and new:
            with self.storage.transaction() as db:
                db.executemany(
                    "INSERT OR IGNORE INTO my_trades (key, source, time, base, quote, side, quantity, price, fee, fee_asset, "
                    "value_usd, fee_usd) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    [(k, parsed.format, t.time.isoformat(), t.base, t.quote, t.side, str(t.quantity), str(t.price), str(t.fee),
                      t.fee_asset, *(None if v is None else str(v) for v in value))
                     for (k, t), value in zip(new.items(), values, strict=True)],
                )  # fmt: skip
        notes = [PRIVACY]
        if not confirm:
            notes.insert(0, "Preview only. Show this to the user, and import with confirm = true if they agree.")
        if twins:
            action = (
                "kept as asked"
                if keep_possible_duplicates
                else "left out. If they are separate trades, import again with keep_possible_duplicates = true"
            )
            notes.append(f"{len(twins)} trades look the same as trades from another file, so they were {action}.")
        if parsed.skipped:
            notes.append(
                "Skipped rows can include coins received or sent, so holdings may differ from your real balance."
            )
        return ImportReport(
            imported=confirm, format=parsed.format, new_trades=len(new), already_imported=len(keyed.keys() & known),
            possible_duplicates=len(twins),
            first_trade=min(times, default=None), last_trade=max(times, default=None),
            assets=sorted({t.base for t in new.values()}), skipped=dict(parsed.skipped),
            without_dollar_value=sum(v[0] is None or v[1] is None for v in values), notes=notes,
        )  # fmt: skip

    def _twins(self, new: dict[str, ImportedTrade], in_this_file: set[str]) -> set[str]:
        """New trades that another file already brought in, written differently. Each stored trade accounts for one."""
        stored: dict[tuple, list[sqlite3.Row]] = defaultdict(list)
        for r in self.storage.db.execute("SELECT key, time, base, quote, side, quantity, price FROM my_trades"):
            if r["key"] not in in_this_file:
                stored[(r["base"], r["side"], Decimal(r["quantity"]).normalize())].append(r)

        def same(r: sqlite3.Row, t: ImportedTrade) -> bool:
            price = Decimal(r["price"])
            return (
                abs((datetime.fromisoformat(r["time"]) - t.time).total_seconds()) <= 1  # some exports drop fractions
                and (r["quote"] == t.quote or {r["quote"], t.quote} <= DOLLARS)
                and abs(price - t.price) <= price / 1000
            )

        found = set()
        for key, t in new.items():
            rows = stored.get((t.base, t.side, t.quantity.normalize()), [])
            if match := next((r for r in rows if same(r, t)), None):
                rows.remove(match)
                found.add(key)
        return found

    async def _closes(self, asset: str, oldest: date) -> dict[date, Decimal]:
        """Daily closing prices in dollars, or nothing if no venue has them."""
        days = min((utcnow().date() - oldest).days + 2, MAX_CANDLES)
        try:
            data = await self.market.candles(Pair(asset, "USDT"), "1d", days)
        except ProviderError:
            return {}
        return {c.open_time.date(): Decimal(str(c.close)) for c in data.candles}

    async def _dollar_values(self, trades: list[ImportedTrade]) -> list[tuple[Decimal | None, Decimal | None]]:
        """Trade value and fee in dollars. Stablecoins count as one dollar; others use that day's closing price."""
        needed: dict[str, date] = {}
        for t in trades:
            for asset in {t.quote, t.fee_asset if t.fee else t.quote} - DOLLARS - {t.base}:
                needed[asset] = min(needed.get(asset, t.time.date()), t.time.date())
        closes = dict(zip(needed, await asyncio.gather(*(self._closes(a, d) for a, d in needed.items())), strict=True))
        today = utcnow().date()

        def rate(asset: str, day: date) -> Decimal | None:
            if asset in DOLLARS:
                return Decimal(1)
            table = closes.get(asset, {})
            return table.get(day) or (table[max(table)] if day == today and table else None)

        out: list[tuple[Decimal | None, Decimal | None]] = []
        for t in trades:
            quote = rate(t.quote, t.time.date())
            value = None if quote is None else t.quantity * t.price * quote
            if t.fee == 0:
                fee: Decimal | None = ZERO
            elif t.fee_asset == t.base:
                fee = None if quote is None else t.fee * t.price * quote
            else:
                fee_rate = rate(t.fee_asset, t.time.date())
                fee = None if fee_rate is None else t.fee * fee_rate
            out.append((value, fee))
        return out

    def trades(self) -> list[StoredTrade]:
        def number(text: str | None) -> Decimal | None:
            return None if text is None else Decimal(text)

        return [
            StoredTrade(datetime.fromisoformat(r["time"]), r["base"], r["quote"], r["side"], Decimal(r["quantity"]),
                        Decimal(r["price"]), Decimal(r["fee"]), r["fee_asset"], number(r["value_usd"]), number(r["fee_usd"]))
            for r in self.storage.db.execute("SELECT * FROM my_trades ORDER BY time, id")
        ]  # fmt: skip

    def forget(self) -> int:
        with self.storage.transaction() as db:
            count = db.execute("DELETE FROM my_trades").rowcount
        # Deleted rows can stay readable in the file until it is rewritten
        self.storage.db.execute("VACUUM")
        self.storage.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return int(count)

    async def holdings(self, book: Book) -> list[MyHolding]:
        held = {a: lots for a, lots in book.lots.items() if a not in CASH and sum(x.quantity for x in lots) > 0}

        async def price(asset: str) -> Decimal | None:
            try:
                return Decimal(str((await self.market.ticker(Pair(asset, "USDT"))).last))
            except ProviderError:
                return None

        prices = await asyncio.gather(*map(price, held))
        out = []
        for (asset, lots), now in zip(held.items(), prices, strict=True):
            quantity = sum((x.quantity for x in lots), ZERO)
            costs = [x.cost for x in lots if x.cost is not None]
            cost = sum(costs, ZERO) if len(costs) == len(lots) else None
            value = None if now is None else now * quantity
            out.append(MyHolding(
                asset=asset, quantity=float(quantity), cost_usd=_float(cost),
                average_cost=None if cost is None else float(cost / quantity), price=_float(now), value_usd=_float(value),
                unrealized_pnl_usd=None if value is None or cost is None else float(value - cost),
            ))  # fmt: skip
        return sorted(out, key=lambda h: -(h.value_usd or 0))

    async def report(self) -> MyTradesReport:
        trades = self.trades()
        if not trades:
            raise InvalidInput(
                "No trades have been imported yet. Use import_trades with a CSV export from an exchange."
            )
        book = build(trades)
        holdings = await self.holdings(book)
        gains = [h.unrealized_pnl_usd for h in holdings]
        values = [h.value_usd for h in holdings]
        realized = float(sum((c.profit for c in book.closed), ZERO))
        open_gain = None if None in gains else sum(g for g in gains if g is not None)
        notes = ["Holdings follow from the imported trades only. Deposits, withdrawals, rewards and transfers are not included.",
                 "For your own review, not a tax report: tax rules differ by country."]  # fmt: skip
        if book.unmatched:
            notes.insert(0, "Some coins were sold without a purchase in the files. Their profit is unknown and left out; import "
                            "older exports to complete it.")  # fmt: skip
        if book.unpriced:
            notes.insert(0, f"{book.unpriced} trades have no known dollar value and are left out of profit figures.")
        return MyTradesReport(
            trades=len(trades), first_trade=trades[0].time, last_trade=trades[-1].time, holdings=holdings,
            holdings_value_usd=None if None in values else sum(v for v in values if v is not None), realized_pnl_usd=realized,
            unrealized_pnl_usd=open_gain, total_pnl_usd=None if open_gain is None else realized + open_gain,
            unknown_cost={a: float(q) for a, q in book.unmatched.items()},
            review=await self._review(trades, book, None if open_gain is None else realized + open_gain), notes=notes,
        )  # fmt: skip

    async def _review(self, trades: list[StoredTrade], book: Book, total: float | None) -> TradeReview:
        closed = [c for c in book.closed if c.asset not in CASH]
        wins, losses = [c for c in closed if c.profit > 0], [c for c in closed if c.profit <= 0]
        fees = sum((t.fee_usd for t in trades if t.fee_usd is not None), ZERO)
        traded = sum((t.value_usd for t in trades if t.value_usd is not None), ZERO)
        months = max((trades[-1].time - trades[0].time).total_seconds() / 86_400 / 30.44, 1)
        bitcoin = None if book.unmatched or book.unpriced else await self._same_in_bitcoin(trades)

        def show(c: object) -> str | None:
            best = c if c is None else next(x for x in closed if x is c)
            return None if best is None else f"{best.asset} on {best.time:%Y-%m-%d}: {float(best.profit):+,.2f} USD"

        def days(sales: list) -> float | None:
            return round(median(c.days_held for c in sales), 1) if sales else None

        won, lost = days(wins), days(losses)
        seen = []
        if len(closed) < MIN_CLOSED:
            seen.append(f"Only {len(closed)} closed sales. Under {MIN_CLOSED}, win rate and averages are mostly luck.")
        if won is not None and lost is not None and lost > 1.5 * won and lost - won > 1:
            seen.append(f"Losing positions were held longer than winning ones ({lost:g} against {won:g} days). Many "
                        "investors do this, and it usually costs money.")  # fmt: skip
        gross = float(sum((c.profit for c in closed), ZERO) + fees)
        if fees > 0 and gross > 0 and float(fees) > 0.2 * gross:
            seen.append(
                f"Fees of ${fees:,.2f} took {float(fees) / gross:.0%} of what the closed sales earned before fees."
            )
        if bitcoin is not None and total is not None:
            word = "more" if total > bitcoin else "less"
            seen.append(f"These trades made ${abs(total - bitcoin):,.2f} {word} than putting the same money in bitcoin on "
                        "the same days.")  # fmt: skip
        return TradeReview(
            closed_sales=len(closed), win_rate_pct=100 * len(wins) / len(closed) if closed else None,
            average_win_usd=float(sum((c.profit for c in wins), ZERO) / len(wins)) if wins else None,
            average_loss_usd=float(sum((c.profit for c in losses), ZERO) / len(losses)) if losses else None,
            best_sale=show(max(closed, key=lambda c: c.profit, default=None)),
            worst_sale=show(min(closed, key=lambda c: c.profit, default=None)),
            median_days_held_winners=won, median_days_held_losers=lost, trades_per_month=round(len(trades) / months, 1),
            fees_usd=float(fees), fees_pct_of_traded_value=float(fees / traded * 100) if traded else None,
            same_money_in_bitcoin_pnl_usd=bitcoin, observations=seen,
        )  # fmt: skip

    async def _same_in_bitcoin(self, trades: list[StoredTrade]) -> float | None:
        flows = [t for t in trades if t.quote in CASH]
        closes = await self._closes("BTC", trades[0].time.date())
        try:
            price = Decimal(str((await self.market.ticker(Pair("BTC", "USDT"))).last))
        except ProviderError:
            return None
        coins = spent = ZERO
        for t in flows:
            rate = closes.get(t.time.date()) or (price if t.time.date() == utcnow().date() else None)
            if rate is None or t.value_usd is None or t.fee_usd is None:
                return None
            sign = 1 if t.side == "buy" else -1
            money = t.value_usd * sign + (ZERO if t.fee_asset == t.base else t.fee_usd)
            spent += money
            coins += money / rate
            if coins < 0:  # more came out than bitcoin would have allowed, so the comparison means nothing
                return None
        return float(coins * price - spent)


def _float(value: Decimal | None) -> float | None:
    return None if value is None else float(value)
