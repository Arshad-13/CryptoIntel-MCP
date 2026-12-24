"""
First-in, first-out accounting for imported trades.

A sale is matched with the oldest coins still held. Coins that were sold but never bought in the imported files have an
unknown cost, so they get no profit figure instead of a guessed one.
"""

from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from ..symbols import STABLECOINS

ZERO = Decimal(0)
FIAT = frozenset("USD EUR GBP AUD CAD CHF JPY TRY BRL".split())
CASH = FIAT | STABLECOINS | {"BUSD", "USDP"}


@dataclass(frozen=True)
class StoredTrade:
    time: datetime
    base: str
    quote: str
    side: str
    quantity: Decimal
    price: Decimal
    fee: Decimal
    fee_asset: str
    value_usd: Decimal | None
    fee_usd: Decimal | None


@dataclass
class Lot:
    time: datetime
    quantity: Decimal
    cost: Decimal | None  # None when the price in dollars is unknown


@dataclass(frozen=True)
class Closed:
    """One sale of coins with a known cost. Several lots of one sale are combined."""

    time: datetime
    asset: str
    proceeds: Decimal
    cost: Decimal
    days_held: float

    @property
    def profit(self) -> Decimal:
        return self.proceeds - self.cost


@dataclass
class Book:
    lots: dict[str, deque[Lot]] = field(default_factory=lambda: defaultdict(deque))
    closed: list[Closed] = field(default_factory=list)
    unmatched: dict[str, Decimal] = field(default_factory=lambda: defaultdict(Decimal))
    unpriced: int = 0

    def add(self, asset: str, time: datetime, quantity: Decimal, cost: Decimal | None) -> None:
        if quantity > 0:
            self.lots[asset].append(Lot(time, quantity, cost))

    def remove(
        self, asset: str, time: datetime, quantity: Decimal, proceeds: Decimal | None, is_fee: bool = False
    ) -> None:
        left, cost, known, age = quantity, ZERO, ZERO, 0.0
        lots = self.lots[asset]
        while left > 0 and lots:
            lot = lots[0]
            take = min(left, lot.quantity)
            if lot.cost is not None:
                part = lot.cost if take == lot.quantity else lot.cost * take / lot.quantity
                cost, known = cost + part, known + take
                age += float(take) * (time - lot.time).total_seconds() / 86_400
                lot.cost -= part
            lot.quantity -= take
            left -= take
            if lot.quantity == 0:
                lots.popleft()
        if left > 0 and not is_fee:  # coins for fees are often bought or given outside the export; too small to matter
            self.unmatched[asset] += left
        if known > 0 and proceeds is not None:
            self.closed.append(Closed(time, asset, proceeds * known / quantity, cost, age / float(known)))

    def apply(self, t: StoredTrade) -> None:
        value, fee = t.value_usd, t.fee_usd
        if value is None or fee is None:
            self.unpriced += 1
            value = fee = None
        base_fee = t.fee if t.fee_asset == t.base else ZERO
        quote_fee = t.fee if t.fee_asset == t.quote else ZERO
        quote_amount, fee_value = t.quantity * t.price, fee if fee is not None else ZERO
        if t.side == "buy":
            # A fee taken from the coins received lowers the quantity; the money spent stays the same
            cost = None if value is None else value + (ZERO if base_fee else fee_value)
            self.add(t.base, t.time, t.quantity - base_fee, cost)
            if t.quote not in CASH:
                self.remove(t.quote, t.time, quote_amount + quote_fee, None if value is None else value + (fee_value if quote_fee else ZERO))  # fmt: skip
        else:
            proceeds = None if value is None else value - (ZERO if base_fee else fee_value)
            self.remove(t.base, t.time, t.quantity + base_fee, proceeds)
            if t.quote not in CASH:
                self.add(t.quote, t.time, quote_amount - quote_fee, None if value is None else value - (fee_value if quote_fee else ZERO))  # fmt: skip
        if t.fee > 0 and t.fee_asset not in CASH and t.fee_asset not in (t.base, t.quote):
            self.remove(t.fee_asset, t.time, t.fee, fee, is_fee=True)


def build(trades: list[StoredTrade]) -> Book:
    book = Book()
    # At the same moment buys come first, so that a sale can use coins bought in the same second
    for trade in sorted(trades, key=lambda t: (t.time, t.side != "buy")):
        book.apply(trade)
    return book
