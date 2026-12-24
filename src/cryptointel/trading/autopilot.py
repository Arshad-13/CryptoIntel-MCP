"""
Paper trades that follow the slow trend rule: hold while the last daily close is above its 50-day average.

Every decision, including the ones not to trade, is written to the decision log with its reason.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from ..analytics.signals import Analyst, MarketView
from ..errors import InvalidInput, OrderRejected
from ..models import utcnow
from ..symbols import parse_pair
from .broker import Broker, OrderReport

RISK_PER_TRADE = 0.01  # a position is never larger than one that loses this share of equity in a bad week
Outcome = Literal["traded", "no_trade", "rejected", "proposed"]


class AutoTradeReport(BaseModel):
    mode: Literal["paper"] = "paper"
    disclaimer: str = "Practice with paper money, following one fixed rule. Not financial advice."
    outcome: Outcome
    explanation: str
    proposed_usd: float | None
    order: OrderReport | None
    view: MarketView


class Decision(BaseModel):
    id: int
    time: datetime
    pair: str
    outcome: Outcome
    explanation: str
    price: float
    trend: str = Field(description="Daily close against its 50-day average when the decision was made")
    usd: float | None
    order_id: int | None


class Autopilot:
    def __init__(self, broker: Broker, analyst: Analyst):
        self.broker, self.analyst = broker, analyst

    async def run(self, symbol: str, max_equity_fraction: float = 0.05, execute: bool = False) -> AutoTradeReport:
        limit = self.broker.settings.max_asset_fraction
        if not 0 < max_equity_fraction <= limit:
            raise InvalidInput(f"max_equity_fraction must be above 0 and at most {limit}.")
        pair = parse_pair(symbol, self.broker.settings.default_quote)
        view = await self.analyst.view(pair)

        def result(outcome: Outcome, explanation: str, usd: float | None = None,
                   order: OrderReport | None = None) -> AutoTradeReport:  # fmt: skip
            self.broker.ledger.storage.db.execute(
                "INSERT INTO decisions (time, pair, outcome, explanation, price, trend, usd, order_id) VALUES (?,?,?,?,?,?,?,?)",
                (utcnow().isoformat(), str(pair), outcome, explanation, view.price, view.trend.state, usd,
                 order.order_id if order else None),
            )  # fmt: skip
            return AutoTradeReport(outcome=outcome, explanation=explanation, proposed_usd=usd, order=order, view=view)

        account = self.broker.ledger.account()
        held = account.positions.get(pair.base)
        if execute and account.halted:
            return result("rejected", "Trading is halted, so nothing is traded automatically. You can still sell yourself, and stops "
                                      "still work. Resume with set_trading_halt.")  # fmt: skip
        if view.trend.state == "unknown" or view.losses is None:
            return result("no_trade", "There is too little daily history to judge the trend and the risk.")
        if view.trend.state == "below":
            if held is None:
                return result("no_trade", f"{view.summary} The rule stays in cash.")
            usd = float(held.quantity) * view.price
            if not execute:
                return result("proposed", f"{view.summary} The rule sells the whole {pair.base} position.", usd)
            try:
                order = await self.broker.order(str(pair), "sell", quantity=float(held.quantity))
            except OrderRejected as exc:
                return result("rejected", str(exc), usd)
            left = order.requested_quantity - order.filled_quantity
            done = f"Sold {order.filled_quantity:g} {pair.base}" + (
                f"; {left:g} could not be filled." if left > 0 else "."
            )
            return result("traded", f"{view.summary} {done}", order.value_usd, order)
        if held is not None:
            return result("no_trade", f"{view.summary} {pair.base} is already held, and the rule keeps it.")

        equity = (await self.broker.portfolio()).equity_usd
        if equity is None:
            return result("rejected", "The account cannot be valued because a holding has no live price.")
        bad_week = view.losses.bad_week_pct / 100
        fraction = min(max_equity_fraction, RISK_PER_TRADE / bad_week if bad_week else max_equity_fraction)
        usd = round(equity * fraction, 2)

        def sizing(value: float) -> str:
            loss = value * bad_week
            return (
                f"${value:,.0f} ({value / equity:.1%} of equity). A bad week (1 in 20) has cost {bad_week:.1%} or more, "
                f"here about ${loss:,.2f}, or {loss / equity:.2%} of equity."
            )

        if not execute:
            return result("proposed", f"{view.summary} Buy {sizing(usd)}", usd)
        try:
            order = await self.broker.order(str(pair), "buy", usd_amount=usd)
        except OrderRejected as exc:
            return result("rejected", str(exc), usd)
        return result("traded", f"{view.summary} Bought {sizing(order.value_usd)}", order.value_usd, order)

    def decisions(self, limit: int = 20) -> list[Decision]:
        rows = self.broker.ledger.storage.db.execute("SELECT * FROM decisions ORDER BY id DESC LIMIT ?", (limit,))
        return [Decision.model_validate(dict(r)) for r in rows]
