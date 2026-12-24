"""
Trading Tools (Execution Engine)

MCP tools for paper trading. No real orders are ever sent.
"""

import json
import uuid
from dataclasses import dataclass, field
from typing import Dict, Optional

from mcp.server.fastmcp import FastMCP

from core.risk_engine import base_asset, risk_engine
from tools.exchange_tools import fetch_ticker

INITIAL_BALANCE = 1_000_000.0
QUOTE = "USDT"


@dataclass
class Position:
    quantity: float
    average_cost: float


@dataclass
class PaperAccount:
    """In-memory, long-only account using average-cost accounting."""
    cash: float = INITIAL_BALANCE
    deposits: float = INITIAL_BALANCE
    realized_pnl: float = 0.0
    positions: Dict[str, Position] = field(default_factory=dict)

    def buy(self, asset: str, quantity: float, price: float) -> None:
        held = self.positions.get(asset, Position(0.0, 0.0))
        total = held.quantity + quantity
        cost = held.quantity * held.average_cost + quantity * price
        self.positions[asset] = Position(total, cost / total)
        self.cash -= quantity * price

    def sell(self, asset: str, quantity: float, price: float) -> float:
        """Sell and return the realized profit or loss."""
        held = self.positions[asset]
        pnl = (price - held.average_cost) * quantity
        held.quantity -= quantity
        if held.quantity <= 1e-12:
            del self.positions[asset]
        self.cash += quantity * price
        self.realized_pnl += pnl
        return pnl


_account = PaperAccount()


async def _quote(asset: str) -> Optional[dict]:
    """Live bid/ask/last for an asset, or None when no usable price exists."""
    ticker = json.loads(await fetch_ticker(f"{asset}/{QUOTE}"))
    last = ticker.get("last_price") or 0
    if "error" in ticker or last <= 0:
        return None
    return {"last": last, "bid": ticker.get("bid") or last, "ask": ticker.get("ask") or last}


def _rejected(symbol: str, reason: str) -> str:
    return json.dumps({"status": "REJECTED", "reason": reason, "symbol": symbol})


async def execute_order(symbol: str, side: str, quantity: float, limit_price: Optional[float] = None) -> str:
    """
    Place a PAPER trade. Fills at the live market price; no real order is sent.

    Args:
        symbol: Asset symbol (e.g. BTC or BTC/USDT)
        side: "BUY" or "SELL"
        quantity: Amount of the asset to trade (must be positive)
        limit_price: Optional worst acceptable price in USDT. The order is rejected,
            not queued, if the market is worse than this.

    Returns:
        JSON execution report.
    """
    asset = base_asset(symbol)
    side = side.strip().upper()

    # Validate before spending a network call; the nominal price of 1 is replaced below.
    if side not in ("BUY", "SELL") or not quantity > 0:
        return _rejected(asset, risk_engine.check_order(asset, side, quantity, 1.0)[1])

    quote = await _quote(asset)
    if quote is None:
        return _rejected(asset, f"No live {asset}/{QUOTE} price available")
    price = quote["ask"] if side == "BUY" else quote["bid"]

    allowed, reason = risk_engine.check_order(asset, side, quantity, price)
    if not allowed:
        return _rejected(asset, reason)

    if limit_price is not None and (price > limit_price if side == "BUY" else price < limit_price):
        return _rejected(asset, f"Market price {price} is worse than the limit {limit_price}")

    # No awaits below this point, so concurrent orders cannot interleave.
    pnl = 0.0
    if side == "BUY":
        if _account.cash < quantity * price:
            return _rejected(asset, "Insufficient paper funds")
        _account.buy(asset, quantity, price)
    else:
        held = _account.positions.get(asset)
        if held is None or held.quantity < quantity:
            return _rejected(asset, "Insufficient position")
        pnl = _account.sell(asset, quantity, price)
        if pnl < 0:
            risk_engine.record_loss(-pnl)

    return json.dumps({
        "status": "FILLED",
        "mode": "PAPER",
        "order_id": f"paper-{uuid.uuid4().hex[:8]}",
        "symbol": asset,
        "side": side,
        "price": price,
        "quantity": quantity,
        "value": quantity * price,
        "realized_pnl": pnl,
        "remaining_balance": _account.cash,
    })


def get_positions() -> str:
    """
    Get current paper cash balance and positions.
    """
    return json.dumps({
        "mode": "PAPER",
        "balance_usd": _account.cash,
        "positions": {a: p.quantity for a, p in _account.positions.items()},
        "average_costs": {a: p.average_cost for a, p in _account.positions.items()},
    })


def get_balance() -> str:
    """
    Get the paper cash balance and realized P&L.

    Cash excludes open positions. Use get_pnl_report for total account value.
    """
    return json.dumps({
        "mode": "PAPER",
        "balance_usd": _account.cash,
        "net_deposits": _account.deposits,
        "realized_pnl": _account.realized_pnl,
        "open_positions": len(_account.positions),
    })


def reset_balance() -> str:
    """
    Reset the paper account to $1M, clearing all positions and P&L.
    """
    global _account
    _account = PaperAccount()
    return json.dumps({
        "status": "success",
        "message": "Paper trading account reset",
        "balance_usd": _account.cash,
        "positions": {},
    })


def set_balance(amount: float) -> str:
    """
    Set the paper cash balance. The difference counts as a deposit or withdrawal, not profit.

    Args:
        amount: New cash balance in USD
    """
    if not 0 < amount < float("inf"):
        return json.dumps({"status": "error", "message": "Balance must be a positive number"})

    old = _account.cash
    _account.deposits += amount - old
    _account.cash = amount
    return json.dumps({
        "status": "success",
        "message": f"Balance updated from ${old:,.2f} to ${amount:,.2f}",
        "old_balance": old,
        "new_balance": amount,
    })


async def get_pnl_report() -> str:
    """
    Profit and loss report, valuing open positions at live prices.

    Realized P&L comes from closed trades, unrealized from open positions. If a live
    price is unavailable the affected totals are null, never estimated.
    """
    details, unrealized, market_value, complete = [], 0.0, 0.0, True
    for asset, position in list(_account.positions.items()):
        quote = await _quote(asset)
        row = {"symbol": asset, "quantity": position.quantity, "average_cost": position.average_cost}
        if quote is None:
            complete = False
            row["error"] = "No live price available"
        else:
            pnl = (quote["last"] - position.average_cost) * position.quantity
            value = quote["last"] * position.quantity
            unrealized += pnl
            market_value += value
            row.update(current_price=quote["last"], market_value=value, unrealized_pnl=pnl)
        details.append(row)

    total = _account.realized_pnl + unrealized
    return json.dumps({
        "mode": "PAPER",
        "summary": {
            "net_deposits": _account.deposits,
            "cash": _account.cash,
            "equity": _account.cash + market_value if complete else None,
            "realized_pnl": _account.realized_pnl,
            "unrealized_pnl": unrealized if complete else None,
            "total_pnl": total if complete else None,
            "total_positions": len(details),
        },
        "positions": details,
    })


def register_trading_tools(mcp: FastMCP) -> None:
    """
    Register Trading/Execution tools.
    """
    mcp.tool()(execute_order)
    mcp.tool()(get_positions)
    mcp.tool()(get_balance)
    mcp.tool()(reset_balance)
    mcp.tool()(set_balance)
    mcp.tool()(get_pnl_report)
