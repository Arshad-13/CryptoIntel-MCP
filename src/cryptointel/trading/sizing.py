"""How much to buy so that being wrong costs a chosen amount, fees included."""

import math
from dataclasses import dataclass

from pydantic import BaseModel, Field

from ..analytics.trend import LossProfile
from ..errors import InvalidInput


class PositionSize(BaseModel):
    pair: str
    entry_price: float
    stop_price: float
    risk_usd: float = Field(description="Total loss, fees included, if the stop fills at exactly the stop price")
    quantity: float
    position_usd: float
    position_pct_of_account: float
    round_trip_fees_usd: float
    breakeven_price: float = Field(description="Selling here returns exactly what was spent, fees included")
    bad_week_loss_usd: float | None = Field(description="Loss of this position in a 1-in-20 bad week")
    notes: list[str]
    disclaimer: str = "Arithmetic, not advice. It does not say whether this trade is a good idea."


@dataclass(frozen=True)
class Cap:
    """The largest buy the account's own rules allow."""

    usd: float
    reason: str


def position_size(
    pair: str,
    entry: float,
    stop: float,
    account: float,
    risk_pct: float,
    fee_bps: float,
    losses: LossProfile | None,
    cap: Cap | None = None,
) -> PositionSize:
    if not all(math.isfinite(v) and v > 0 for v in (entry, stop, account, risk_pct)):
        raise InvalidInput("Prices, account size and risk must be positive numbers.")
    if stop >= entry:
        raise InvalidInput(f"The stop ({stop:g}) must be below the entry price ({entry:g}). Only buying is supported.")
    if risk_pct > 10:
        raise InvalidInput("Risking more than 10% of an account on one trade is not supported.")
    fee = fee_bps / 10_000
    per_unit = entry - stop + fee * (entry + stop)
    wanted = account * risk_pct / 100 / per_unit
    affordable = account / (entry * (1 + fee))
    quantity, notes = min(wanted, affordable), []
    if wanted > affordable:
        notes.append(
            "The stop is so close that the full risk would need borrowed money. The size is capped at the account."
        )
    if cap and quantity * entry > cap.usd:
        # A little below the limit, because a real order also moves up the order book
        quantity = cap.usd * 0.995 / entry
        notes.append(f"Reduced to what the paper account allows: at most ${cap.usd:,.2f} now, {cap.reason}. Being stopped out would "
                     f"then cost {quantity * per_unit / account:.2%} of the account instead of {risk_pct:g}%.")  # fmt: skip
        if cap.usd <= 0:
            raise InvalidInput(f"The paper account allows no further buying of {pair}, {cap.reason}.")
    value, distance = quantity * entry, (1 - stop / entry) * 100
    notes.append("A stop is not a guarantee: in a fast fall or a gap it fills at a worse price.")
    if losses and distance < losses.typical_day_pct:
        notes.append(f"The stop is {distance:.1f}% away, less than a typical daily move ({losses.typical_day_pct:.1f}%), "
                     "so ordinary noise will probably trigger it.")  # fmt: skip
    if losses and value * losses.bad_week_pct / 100 > account * 0.05:
        notes.append(
            f"Without the stop, a bad week would cost about {value * losses.bad_week_pct / account:.0f}% of the account."
        )
    return PositionSize(
        pair=pair, entry_price=entry, stop_price=stop, risk_usd=quantity * per_unit, quantity=quantity, position_usd=value,
        position_pct_of_account=value / account * 100, round_trip_fees_usd=quantity * fee * (entry + stop),
        breakeven_price=entry * (1 + fee) / (1 - fee),
        bad_week_loss_usd=value * losses.bad_week_pct / 100 if losses else None, notes=notes,
    )  # fmt: skip
