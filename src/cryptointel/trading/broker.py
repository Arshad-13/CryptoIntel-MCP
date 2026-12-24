"""Matches paper orders against live order books and values the account."""

import asyncio
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from ..config import Settings
from ..errors import InvalidInput, OrderRejected, ProviderError
from ..models import Book, Level, Ticker
from ..providers.exchanges import MarketData
from ..symbols import Pair, parse_pair
from .ledger import ZERO, Account, Ledger, to_quantity
from .risk import RiskState, buy_violations
from .sizing import Cap

Side = Literal["buy", "sell"]
DOLLAR_QUOTES = ("USDT", "USDC", "USD")
BOOK_DEPTH = 500


class OrderReport(BaseModel):
    order_id: int
    mode: Literal["paper"] = "paper"
    status: Literal["filled", "partially_filled"]
    pair: str
    side: Side
    venue: str
    requested_quantity: float
    filled_quantity: float
    average_price: float
    value_usd: float
    fee_usd: float
    slippage_bps: float = Field(description="Average price against the mid price, always as a cost")
    realized_pnl_usd: float | None
    cash_after_usd: float
    notes: list[str] = Field(default_factory=list)


class Holding(BaseModel):
    asset: str
    quantity: float
    average_cost: float = Field(description="Includes buying fees")
    price: float | None
    value_usd: float | None
    unrealized_pnl_usd: float | None
    unrealized_pnl_pct: float | None


class PortfolioReport(BaseModel):
    mode: Literal["paper"] = "paper"
    equity_usd: float | None = Field(description="Null when any holding has no live price")
    cash_usd: float
    deposits_usd: float
    realized_pnl_usd: float
    unrealized_pnl_usd: float | None
    total_pnl_usd: float | None
    total_return_pct: float | None
    today_pnl_usd: float | None
    fees_paid_usd: float
    trading_halted: bool
    holdings: list[Holding]


def match(levels: list[Level], quantity: Decimal, side: Side, limit: Decimal | None) -> tuple[Decimal, Decimal]:
    """Walk the book. Returns the filled quantity and its total value; either may stop short of the request."""
    filled = value = ZERO
    for level in levels:
        price = Decimal(str(level.price))
        if limit is not None and (price > limit if side == "buy" else price < limit):
            break
        take = min(quantity - filled, Decimal(str(level.quantity)))
        filled += take
        value += take * price
        if filled >= quantity:
            break
    return filled, value


class Broker:
    def __init__(self, ledger: Ledger, market: MarketData, settings: Settings):
        self.ledger, self.market, self.settings = ledger, market, settings

    async def order(
        self, symbol: str, side: Side, quantity: float | None = None, usd_amount: float | None = None,
        limit_price: float | None = None,
    ) -> OrderReport:  # fmt: skip
        """Fill immediately against the live book or not at all; whatever cannot fill is cancelled."""
        if side not in ("buy", "sell"):
            raise InvalidInput("Side must be 'buy' or 'sell'.")
        if (quantity is None) == (usd_amount is None):
            raise InvalidInput("Give either quantity or usd_amount, not both.")
        limit = None if limit_price is None else Decimal(str(limit_price))  # not rounded: some coins trade below 1e-8
        if limit is not None and not (limit.is_finite() and limit > 0):
            raise InvalidInput("limit_price must be a positive number.")
        amount = to_quantity(quantity if quantity is not None else usd_amount or 0)
        pair = parse_pair(symbol, self.settings.default_quote)
        if pair.quote not in DOLLAR_QUOTES:
            raise InvalidInput(f"Paper trading uses dollar pairs only ({', '.join(DOLLAR_QUOTES)}), not {pair}.")

        # Price the rest of the account first, so the book used for the fill is as fresh as possible
        marks = await self._marks(exclude=pair.base) if side == "buy" else {}
        book = await self.market.book(pair, BOOK_DEPTH)
        if side == "buy":
            marks = await self._marks(pair.base, marks)  # another order may have opened a holding meanwhile
        if book.age_seconds > self.settings.max_quote_age_seconds:
            raise OrderRejected(f"The order book for {pair} is {book.age_seconds:.0f}s old.")
        try:
            return self._fill(pair, side, amount, quantity is None, limit, book, marks)
        except OrderRejected as exc:
            self.ledger.record_order(pair=str(pair), side=side, status="rejected", requested=amount, filled=ZERO,
                                     fee=ZERO, venue=book.venue, reason=str(exc))  # fmt: skip
            raise

    def _fill(
        self, pair: Pair, side: Side, amount: Decimal, amount_is_usd: bool, limit: Decimal | None, book: Book,
        marks: dict[str, Decimal | None],
    ) -> OrderReport:  # fmt: skip
        mid = Decimal(str(book.mid))
        fee_rate = Decimal(str(self.settings.fee_bps)) / 10_000
        levels = book.asks if side == "buy" else book.bids
        requested = to_quantity(amount / Decimal(str(levels[0].price))) if amount_is_usd else amount
        held = self.ledger.account().positions.get(pair.base)
        if side == "sell" and requested > (owned := held.quantity if held else ZERO):
            raise OrderRejected(
                f"Cannot sell {requested.normalize():f} {pair.base}: the account holds {owned.normalize():f}."
            )
        filled, value = match(levels, requested, side, limit)
        if filled == 0:
            raise OrderRejected(f"The best {pair} price is {levels[0].price}, worse than the limit of {limit}.")
        fee = value * fee_rate

        # Risk is checked again under the write lock, on the balance the order will really use
        marks = {**marks, pair.base: mid}
        day_start = None
        if side == "buy" and (equity := self._equity(self.ledger.account(), marks)) is not None:
            day_start = self.ledger.mark_equity(equity)
        with self.ledger.storage.transaction():
            pnl, had_exits = None, self._has_exits(pair.base)
            if side == "buy":
                account = self.ledger.account()
                held = account.positions.get(pair.base)
                state = RiskState(
                    equity=self._equity(account, marks), day_start_equity=day_start,
                    asset_value=held.quantity * mid if held else ZERO, halted=account.halted,
                )  # fmt: skip
                if problems := buy_violations(pair.base, value, state, self.settings):
                    raise OrderRejected(" ".join(problems))
                self.ledger.buy(pair.base, filled, value, fee)
            else:
                pnl = self.ledger.sell(pair.base, filled, value, fee)
            average = value / filled
            slippage = float((average / mid - 1) * 10_000) * (1 if side == "buy" else -1)
            status: Literal["filled", "partially_filled"] = "filled" if filled == requested else "partially_filled"
            order_id = self.ledger.record_order(
                pair=str(pair), side=side, status=status, requested=requested, filled=filled, average_price=average,
                fee=fee, realized_pnl=pnl, slippage_bps=slippage, venue=book.venue,
            )  # fmt: skip
            cash = self.ledger.account().cash
        notes = list(book.notes)
        if had_exits and not self._has_exits(pair.base):
            notes.append(f"The position is closed, so its stop and take-profit were removed too. A new {pair.base} position starts "
                         "without any.")  # fmt: skip
        if status == "partially_filled":
            why = "the limit price" if limit is not None else f"the visible depth on {book.venue}"
            notes.append(f"Only {filled} of {requested} {pair.base} filled because of {why}. The rest was cancelled.")
        return OrderReport(
            order_id=order_id, status=status, pair=str(pair), side=side, venue=book.venue,
            requested_quantity=float(requested), filled_quantity=float(filled), average_price=float(average),
            value_usd=float(value), fee_usd=float(fee), slippage_bps=round(slippage, 2),
            realized_pnl_usd=None if pnl is None else float(pnl), cash_after_usd=float(cash), notes=notes,
        )  # fmt: skip

    async def buying_room(self, asset: str) -> Cap:
        """The most that can be bought of an asset now, and which rule sets it."""
        report = await self.portfolio()
        if report.equity_usd is None:
            raise ProviderError("The paper account cannot be valued because a holding has no live price.")
        held = next((h.value_usd or 0 for h in report.holdings if h.asset == asset), 0)
        share = self.settings.max_asset_fraction
        return min(
            Cap(max(report.equity_usd * share - held, 0), f"because one asset may be worth {share:.0%} of equity"),
            Cap(self.settings.max_order_usd, "because of the limit per order"),
            Cap(report.cash_usd / (1 + self.settings.fee_bps / 10_000), "because that is the free cash"),
            key=lambda cap: cap.usd,
        )

    async def portfolio(self) -> PortfolioReport:
        marks = await self._marks()
        account = self.ledger.account()
        equity = self._equity(account, marks)
        start = self.ledger.mark_equity(equity) if equity is not None else None
        holdings = []
        for p in account.positions.values():
            price = marks.get(p.asset)
            value = None if price is None else price * p.quantity
            gain = None if value is None else value - p.cost_basis
            holdings.append(Holding(
                asset=p.asset, quantity=float(p.quantity), average_cost=float(p.average_cost),
                price=_float(price), value_usd=_float(value), unrealized_pnl_usd=_float(gain),
                unrealized_pnl_pct=None if gain is None else float(gain / p.cost_basis * 100),
            ))  # fmt: skip
        total = None if equity is None else equity - account.deposits
        return PortfolioReport(
            equity_usd=_float(equity), cash_usd=float(account.cash), deposits_usd=float(account.deposits),
            realized_pnl_usd=float(account.realized_pnl),
            unrealized_pnl_usd=None if total is None else float(total - account.realized_pnl),
            total_pnl_usd=_float(total),
            total_return_pct=None if total is None else float(total / account.deposits * 100),
            today_pnl_usd=None if equity is None or start is None else float(equity - start),
            fees_paid_usd=float(account.fees), trading_halted=account.halted, holdings=holdings,
        )  # fmt: skip

    def _has_exits(self, asset: str) -> bool:
        return self.ledger.storage.db.execute("SELECT 1 FROM exits WHERE asset = ?", (asset,)).fetchone() is not None

    async def _marks(
        self, exclude: str | None = None, known: dict[str, Decimal | None] | None = None
    ) -> dict[str, Decimal | None]:
        """Live prices for current holdings; None where no venue could give one."""

        async def mark(asset: str) -> Decimal | None:
            try:
                ticker: Ticker = await self.market.ticker(Pair(asset, self.settings.default_quote))
            except ProviderError:
                return None
            return Decimal(str(ticker.last))

        marks = dict(known or {})
        for _ in range(5):  # holdings can change while prices are being fetched
            missing = [a for a in self.ledger.account().positions if a != exclude and a not in marks]
            if not missing:
                break
            marks.update(zip(missing, await asyncio.gather(*map(mark, missing)), strict=True))
        return marks

    @staticmethod
    def _equity(account: Account, marks: dict[str, Decimal | None]) -> Decimal | None:
        total = account.cash
        for position in account.positions.values():
            if (price := marks.get(position.asset)) is None:
                return None
            total += position.quantity * price
        return total


def _float(value: Decimal | None) -> float | None:
    return None if value is None else float(value)
