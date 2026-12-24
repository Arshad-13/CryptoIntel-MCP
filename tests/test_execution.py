"""Order size limit and position tracking. Other order rules are in test_regressions.py."""

import json


async def test_buy_is_tracked_as_a_position(account):
    result = json.loads(await account.execute_order("BTC", "BUY", 0.1))
    assert result["status"] == "FILLED" and result["mode"] == "PAPER"
    assert json.loads(account.get_positions())["positions"] == {"BTC": 0.1}


async def test_oversized_buy_is_rejected(account):
    result = json.loads(await account.execute_order("ETH", "BUY", 100))
    assert result["status"] == "REJECTED" and "exceeds limit" in result["reason"]


async def test_average_cost_across_two_buys(account):
    await account.execute_order("BTC", "BUY", 1)
    account.prices["BTC"] = 60_000.0
    await account.execute_order("BTC", "BUY", 1)
    result = json.loads(await account.execute_order("BTC", "SELL", 1))
    assert result["realized_pnl"] == 5_000
