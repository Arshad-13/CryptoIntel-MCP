"""
Risk Management Engine

Acts as a safety layer before any trade execution.
Enforces limits on trade size, daily loss, and restricted assets.
"""

import logging
import math
from datetime import date, datetime, timezone
from typing import Tuple

logger = logging.getLogger("RiskEngine")


def base_asset(symbol: str) -> str:
    """'btc/usdt' -> 'BTC'."""
    return symbol.strip().upper().split("/")[0]


def _today() -> date:
    return datetime.now(timezone.utc).date()


class RiskEngine:
    def __init__(self):
        self.MAX_TRADE_SIZE_USD = 100000.0
        self.MAX_DAILY_LOSS_USD = 5000.0
        # Stablecoins are cash here, not speculative assets
        self.RESTRICTED_ASSETS = ["USDT", "USDC"]

        self.daily_loss_current = 0.0
        self._loss_day = _today()

    def _roll_day(self) -> None:
        """The loss counter covers one UTC day."""
        if _today() != self._loss_day:
            self._loss_day = _today()
            self.daily_loss_current = 0.0

    def is_halted(self) -> bool:
        self._roll_day()
        return self.daily_loss_current >= self.MAX_DAILY_LOSS_USD

    def check_order(self, symbol: str, side: str, quantity: float, price: float) -> Tuple[bool, str]:
        """
        Validate an order against risk rules.

        The size and daily-loss limits apply to buys only. Paper accounts are
        long-only, so a sell always reduces risk and must never be blocked by them.

        Returns:
            (Allowed: bool, Reason: str)
        """
        side = side.strip().upper()
        if side not in ("BUY", "SELL"):
            return False, f"Unknown side '{side}': use BUY or SELL"

        for name, value in (("Quantity", quantity), ("Price", price)):
            if not math.isfinite(value) or value <= 0:
                return False, f"{name} must be a positive number"

        asset = base_asset(symbol)
        if asset in self.RESTRICTED_ASSETS:
            return False, f"Trading restricted for asset: {asset}"

        if side == "BUY":
            trade_value = quantity * price
            if trade_value > self.MAX_TRADE_SIZE_USD:
                return False, f"Trade value ${trade_value:.2f} exceeds limit ${self.MAX_TRADE_SIZE_USD}"
            if self.is_halted():
                return False, "Daily loss limit reached. New buys are halted until the next UTC day."

        return True, "Risk checks passed"

    def record_loss(self, loss_amount: float):
        """Add a realized loss (a positive number) to today's total."""
        self._roll_day()
        self.daily_loss_current += loss_amount
        if self.daily_loss_current >= self.MAX_DAILY_LOSS_USD:
            logger.warning("Daily loss limit breached!")


risk_engine = RiskEngine()
