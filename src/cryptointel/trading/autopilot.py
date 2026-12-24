"""One paper-trading decision: research once, size by volatility, then let the broker apply the risk rules."""

from typing import Literal

from pydantic import BaseModel

from ..analytics.signals import Analyst, MarketView
from ..errors import InvalidInput, OrderRejected
from ..symbols import parse_pair
from .broker import Broker, OrderReport

RISK_PER_TRADE = 0.005  # a position is never larger than one that loses this share of equity in a two-ATR fall


class AutoTradeReport(BaseModel):
    mode: Literal["paper"] = "paper"
    outcome: Literal["traded", "no_trade", "rejected", "proposed"]
    explanation: str
    proposed_usd: float | None
    order: OrderReport | None
    view: MarketView


class Autopilot:
    def __init__(self, broker: Broker, analyst: Analyst):
        self.broker, self.analyst = broker, analyst

    async def run(self, symbol: str, max_equity_fraction: float = 0.05, execute: bool = False) -> AutoTradeReport:
        limit = self.broker.settings.max_asset_fraction
        if not 0 < max_equity_fraction <= limit:
            raise InvalidInput(f"max_equity_fraction must be above 0 and at most {limit}.")
        pair = parse_pair(symbol, self.broker.settings.default_quote)
        view = await self.analyst.view(pair)

        def result(outcome: Literal["traded", "no_trade", "rejected", "proposed"], explanation: str,
                   usd: float | None = None, order: OrderReport | None = None) -> AutoTradeReport:  # fmt: skip
            return AutoTradeReport(outcome=outcome, explanation=explanation, proposed_usd=usd, order=order, view=view)

        held = self.broker.ledger.account().positions.get(pair.base)
        if view.direction == "hold":
            return result("no_trade", f"The factors do not agree enough (strength {view.strength:+.2f}).")
        if view.direction == "sell":
            if held is None:
                return result("no_trade", "The view is bearish, but nothing is held and the account cannot go short.")
            usd = float(held.quantity) * view.price
            if not execute:
                return result("proposed", f"Sell the whole {pair.base} position.", usd)
            order = await self.broker.order(str(pair), "sell", quantity=float(held.quantity))
            return result("traded", f"Closed the {pair.base} position.", usd, order)

        equity = (await self.broker.portfolio()).equity_usd
        if equity is None:
            return result("rejected", "The account cannot be valued because a holding has no live price.")
        stop_distance = 2 * view.technicals.atr_pct / 100
        fraction = min(max_equity_fraction, RISK_PER_TRADE / stop_distance if stop_distance else max_equity_fraction)
        usd = round(equity * fraction, 2)

        def sizing(value: float) -> str:
            loss = value * stop_distance
            return (
                f"${value:,.0f} ({value / equity:.1%} of equity). A fall of two ATRs ({stop_distance:.2%}) would cost about "
                f"${loss:,.2f}, or {loss / equity:.2%} of equity."
            )

        if not execute:
            return result("proposed", f"Buy {sizing(usd)}", usd)
        try:
            order = await self.broker.order(str(pair), "buy", usd_amount=usd)
        except OrderRejected as exc:
            return result("rejected", str(exc), usd)
        return result("traded", f"Bought {sizing(order.value_usd)}", usd, order)
