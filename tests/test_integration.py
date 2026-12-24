"""The real server registers its tools and prompts."""

import market_server


async def test_tools_and_prompts_are_registered():
    tools = {tool.name for tool in await market_server.mcp.list_tools()}
    assert {"get_crypto_price", "analyze_orderbook", "detect_anomalies", "get_fear_and_greed_index",
            "get_defi_global_stats", "execute_order", "autonomous_trade", "get_stream_data"} <= tools

    prompts = {prompt.name for prompt in await market_server.mcp.list_prompts()}
    assert {"daily_briefing", "analyze_liquidity", "hunt_anomalies"} <= prompts
