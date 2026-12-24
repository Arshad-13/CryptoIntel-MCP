"""Pre-trade rules. Pure functions of the account state, so every rule is easy to test."""

from dataclasses import dataclass
from decimal import Decimal

from ..config import Settings
from ..symbols import STABLECOINS


@dataclass(frozen=True)
class RiskState:
    """`equity` and `day_start_equity` are None when any holding could not be priced."""

    equity: Decimal | None
    day_start_equity: Decimal | None
    asset_value: Decimal
    halted: bool


def buy_violations(asset: str, order_value: Decimal, state: RiskState, settings: Settings) -> list[str]:
    """
    Every reason a buy must be refused; an empty list means it may go ahead.

    Unknown state blocks the buy. Sells are not checked here: the account is long-only, so selling
    always reduces risk and has to stay possible, even while trading is halted.
    """
    if asset in STABLECOINS:
        return [f"{asset} is a stablecoin, which this account treats as cash."]
    problems = []
    if state.halted:
        problems.append("Trading is halted. Resume it with set_trading_halt.")
    per_order = Decimal(str(settings.max_order_usd))
    if state.equity is None or state.day_start_equity is None:
        return [*problems, "The account cannot be valued because a holding has no live price."]

    share = state.equity * Decimal(str(settings.max_asset_fraction))
    room = max(share - state.asset_value, Decimal(0))
    if order_value > min(per_order, room):
        # Name only the limit that binds; with default settings both are close to the same amount
        if room <= per_order:
            why = f"because one asset may be worth {settings.max_asset_fraction:.0%} of equity"
            if state.asset_value:
                why += f", and ${state.asset_value:,.2f} is already held"
        else:
            why = f"because of the ${per_order:,.0f} limit per order"
        problems.append(
            f"${order_value:,.2f} of {asset} is too much. At most ${min(per_order, room):,.2f} can be bought now, {why}."
        )
    loss = state.day_start_equity - state.equity
    allowed = state.day_start_equity * Decimal(str(settings.max_daily_loss_fraction))
    if loss >= allowed:
        problems.append(
            f"Today's loss of ${loss:,.2f} reached the ${allowed:,.2f} limit. Buying resumes tomorrow (UTC)."
        )
    return problems
