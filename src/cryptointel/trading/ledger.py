"""
Long-only paper account with average-cost accounting.

Fees on a buy are part of the cost basis; fees on a sale reduce its proceeds. That gives one invariant,
checked by the property tests:  cash + total cost basis == deposits + realized P&L.
"""

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_DOWN, Decimal

from ..errors import InvalidInput, OrderRejected
from ..models import utcnow
from ..storage import Storage

ZERO = Decimal(0)
QUANTITY_STEP = Decimal("0.00000001")


@dataclass(frozen=True)
class Position:
    asset: str
    quantity: Decimal
    cost_basis: Decimal

    @property
    def average_cost(self) -> Decimal:
        return self.cost_basis / self.quantity


@dataclass(frozen=True)
class Account:
    cash: Decimal
    deposits: Decimal
    realized_pnl: Decimal
    fees: Decimal
    halted: bool
    positions: dict[str, Position]


class Ledger:
    def __init__(self, storage: Storage, starting_cash: float):
        self.storage = storage
        self.starting_cash = Decimal(str(starting_cash))
        with storage.transaction() as db:
            if db.execute("SELECT 1 FROM account").fetchone() is None:
                self._open(db, self.starting_cash)

    @staticmethod
    def _open(db: sqlite3.Connection, cash: Decimal) -> None:
        db.execute("INSERT INTO account VALUES (1, ?, ?, '0', '0', 0, ?)", (str(cash), str(cash), utcnow().isoformat()))

    def account(self) -> Account:
        row = self.storage.db.execute("SELECT * FROM account").fetchone()
        positions = {
            p["asset"]: Position(p["asset"], Decimal(p["quantity"]), Decimal(p["cost_basis"]))
            for p in self.storage.db.execute("SELECT * FROM positions ORDER BY asset")
        }
        return Account(Decimal(row["cash"]), Decimal(row["deposits"]), Decimal(row["realized_pnl"]),
                       Decimal(row["fees"]), bool(row["halted"]), positions)  # fmt: skip

    def buy(self, asset: str, quantity: Decimal, cost: Decimal, fee: Decimal) -> None:
        """Call inside a transaction."""
        account = self.account()
        total = cost + fee
        if quantity <= 0 or total <= 0:
            raise OrderRejected("Quantity and value must be positive.")
        if total > account.cash:
            raise OrderRejected(f"Not enough cash: the order needs ${total:,.2f} and ${account.cash:,.2f} is free.")
        held = account.positions.get(asset, Position(asset, ZERO, ZERO))
        self._save(account.cash - total, account.realized_pnl, account.fees + fee,
                   Position(asset, held.quantity + quantity, held.cost_basis + total))  # fmt: skip

    def sell(self, asset: str, quantity: Decimal, proceeds: Decimal, fee: Decimal) -> Decimal:
        """Call inside a transaction. Returns the realized profit or loss after fees."""
        account = self.account()
        held = account.positions.get(asset)
        if held is None or quantity <= 0 or quantity > held.quantity:
            raise OrderRejected(f"Cannot sell {quantity} {asset}: the account holds {held.quantity if held else 0}.")
        closed = quantity == held.quantity
        basis = held.cost_basis if closed else held.cost_basis * quantity / held.quantity
        pnl = proceeds - fee - basis
        remaining = Position(asset, held.quantity - quantity, held.cost_basis - basis)
        self._save(account.cash + proceeds - fee, account.realized_pnl + pnl, account.fees + fee, remaining)
        return pnl

    def _save(self, cash: Decimal, realized: Decimal, fees: Decimal, position: Position) -> None:
        db = self.storage.db
        db.execute("UPDATE account SET cash = ?, realized_pnl = ?, fees = ?", (str(cash), str(realized), str(fees)))
        if position.quantity == 0:
            db.execute("DELETE FROM positions WHERE asset = ?", (position.asset,))
            db.execute("DELETE FROM exits WHERE asset = ?", (position.asset,))  # must not hit a later position
        else:
            db.execute("INSERT OR REPLACE INTO positions VALUES (?, ?, ?)",
                       (position.asset, str(position.quantity), str(position.cost_basis)))  # fmt: skip

    def record_order(self, **fields: object) -> int:
        fields = {"created_at": utcnow().isoformat(), **fields}
        values = [str(v) if isinstance(v, Decimal) else v for v in fields.values()]
        cursor = self.storage.db.execute(
            f"INSERT INTO orders ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})", values
        )
        return int(cursor.lastrowid or 0)

    def orders(self, limit: int) -> list[sqlite3.Row]:
        return self.storage.db.execute("SELECT * FROM orders ORDER BY id DESC LIMIT ?", (limit,)).fetchall()

    def set_halted(self, halted: bool) -> None:
        with self.storage.transaction() as db:
            db.execute("UPDATE account SET halted = ?", (int(halted),))

    def reset(self, cash: Decimal | None = None) -> None:
        """Start a new account. Orders, positions and equity history are deleted."""
        cash = self.starting_cash if cash is None else cash
        if not (cash.is_finite() and ZERO < cash <= Decimal(10**12)):
            raise InvalidInput("Starting cash must be a positive amount up to 1 trillion.")
        with self.storage.transaction() as db:
            for table in ("account", "positions", "orders", "equity", "trading_days", "decisions", "exits"):
                db.execute(f"DELETE FROM {table}")
            self._open(db, cash)

    def mark_equity(self, equity: Decimal, now: datetime | None = None) -> Decimal:
        """
        Store a valuation and return the equity that today's loss is measured from.

        That is the last valuation before midnight UTC, so an overnight fall counts towards today's
        loss. On the first day it is the first valuation.
        """
        now = now or utcnow()
        day = now.date().isoformat()
        with self.storage.transaction() as db:
            row = db.execute("SELECT start_equity FROM trading_days WHERE day = ?", (day,)).fetchone()
            if row is None:
                row = db.execute(
                    "SELECT equity FROM equity WHERE time < ? ORDER BY time DESC LIMIT 1", (day,)
                ).fetchone()
                start = Decimal(row[0]) if row else equity
                db.execute("INSERT INTO trading_days VALUES (?, ?)", (day, str(start)))
            else:
                start = Decimal(row[0])
            db.execute("INSERT OR REPLACE INTO equity VALUES (?, ?)", (now.isoformat(), str(equity)))
        return start

    def equity_curve(self, limit: int = 1000) -> list[tuple[datetime, float]]:
        rows = self.storage.db.execute("SELECT * FROM equity ORDER BY time DESC LIMIT ?", (limit,)).fetchall()
        return [(datetime.fromisoformat(r["time"]), float(r["equity"])) for r in reversed(rows)]


def to_quantity(value: float | Decimal) -> Decimal:
    """Round down to eight decimals, the smallest unit venues accept."""
    number = Decimal(str(value))
    if not number.is_finite() or number <= 0:
        raise InvalidInput("Quantity must be a positive number.")
    number = number.quantize(QUANTITY_STEP, ROUND_DOWN)
    if number == 0:
        raise InvalidInput("Quantity is below the smallest tradable amount.")
    return number
