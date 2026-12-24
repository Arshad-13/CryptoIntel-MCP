"""Shared fixtures. Tests use the real MCP SDK; only the network is replaced."""

import json

import pytest


@pytest.fixture
def account(monkeypatch):
    """Clean paper account and risk state, with a controllable live price."""
    import tools.trading_tools as trading
    from core.risk_engine import RiskEngine

    prices = {"BTC": 50_000.0, "ETH": 2_000.0, "USDT": 1.0}

    async def fake_ticker(symbol, exchange="binance"):
        price = prices.get(symbol.split("/")[0])
        if price is None:
            return json.dumps({"error": "unknown symbol", "details": symbol})
        return json.dumps({
            "symbol": symbol, "exchange": exchange, "last_price": price,
            "bid": price, "ask": price, "price_change_percent_24h": 2.5,
        })

    monkeypatch.setattr(trading, "fetch_ticker", fake_ticker, raising=False)
    monkeypatch.setattr(trading, "risk_engine", RiskEngine())
    trading.reset_balance()
    trading.prices = prices
    yield trading
    trading.reset_balance()
