"""
Verification Tests for Phase 4 (External APIs)
Tests Sentiment and DeFi tools with mocked API responses.
"""

import sys
import os
import asyncio
import json
from unittest.mock import MagicMock, AsyncMock, patch



class MockFastMCP:
    def __init__(self):
        self.tools = {}
    
    def tool(self):
        def decorator(func):
            self.tools[func.__name__] = func
            return func
        return decorator


from tools.sentiment_tools import register_sentiment_tools
from tools.defi_tools import register_defi_tools

async def test_sentiment_tools():
    print("\n--- Testing Sentiment Tools ---")
    mock_mcp = MockFastMCP()
    register_sentiment_tools(mock_mcp)
    
    tool = mock_mcp.tools["get_fear_and_greed_index"]
    
    # Mock httpx response
    mock_response = MagicMock()
    mock_response.json.return_value = {
        "data": [{
            "value": "20",
            "value_classification": "Extreme Fear",
            "timestamp": "1700000000"
        }]
    }
    
    with patch("httpx.AsyncClient") as mock_client_cls:
        mock_client = AsyncMock()
        mock_client.get.return_value = mock_response
        mock_client_cls.return_value.__aenter__.return_value = mock_client
        
        result_json = await tool()
        result = json.loads(result_json)
        
        print(f"F&G Value: {result.get('value')}")
        print(f"Classification: {result.get('classification')}")
        
        assert result["value"] == 20
        assert result["classification"] == "Extreme Fear"
        assert "interpretation" in result
        print("Sentiment Tools: PASS")

async def test_defi_tools():
    print("\n--- Testing DeFi Tools ---")
    mock_mcp = MockFastMCP()
    register_defi_tools(mock_mcp)
    
    # Test 1: Global Stats
    tool_global = mock_mcp.tools["get_defi_global_stats"]
    
    mock_chains_response = MagicMock()
    mock_chains_response.json.return_value = [
        {"name": "Ethereum", "tvl": 50000000000, "tokenSymbol": "ETH"},
        {"name": "Solana", "tvl": 4000000000, "tokenSymbol": "SOL"}
    ]
    
    with patch("httpx.AsyncClient") as mock_client_cls:
        mock_client = AsyncMock()
        mock_client.get.return_value = mock_chains_response
        mock_client_cls.return_value.__aenter__.return_value = mock_client
        
        result_json = await tool_global()
        result = json.loads(result_json)
        
        print(f"Total TVL: {result.get('total_tvl_usd')}")
        print(f"Top Chains: {len(result.get('top_chains'))}")
        
        assert result["total_tvl_usd"] == 54000000000
        assert result["top_chains"][0]["name"] == "Ethereum"
        print("DeFi Global Stats: PASS")
