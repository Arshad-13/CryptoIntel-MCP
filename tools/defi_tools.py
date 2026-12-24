"""
DeFi and Blockchain Data Tools

MCP tools for DeFi protocols and blockchain data.
Provides TVL, gas prices, and protocol metrics using DeFi Llama and Etherscan (optional).
"""

import os
import json
from datetime import datetime

import httpx
from cachetools import TTLCache
from mcp.server.fastmcp import FastMCP

from core.http_client import http_client

# Cache for API responses
_defi_cache: TTLCache = TTLCache(maxsize=50, ttl=300)  # 5 min TTL
_chain_cache: TTLCache = TTLCache(maxsize=20, ttl=60)   # 1 min TTL

DEFI_LLAMA_BASE = "https://api.llama.fi"

def register_defi_tools(mcp: FastMCP) -> None:
    """
    Register DeFi and blockchain data MCP tools.
    
    Args:
        mcp: FastMCP server instance
    """
    
    @mcp.tool()
    async def get_defi_global_stats() -> str:
        """
        Get global DeFi statistics like Total Value Locked (TVL).
        
        Returns:
            JSON string with total TVL and chain breakdown.
        """
        if "global_tvl" in _defi_cache:
            return json.dumps({**_defi_cache["global_tvl"], "cached": True})
            
        url = f"{DEFI_LLAMA_BASE}/v2/chains"
        
        try:
            async with http_client() as client:
                response = await client.get(url, timeout=10.0)
                response.raise_for_status()
                data = response.json()
            
            # Calculate total TVL and top chains
            total_tvl = sum(c.get("tvl", 0) for c in data)
            sorted_chains = sorted(data, key=lambda x: x.get("tvl", 0), reverse=True)[:5]
            
            top_chains = [
                {
                    "name": c.get("name"),
                    "tvl": c.get("tvl"),
                    "token": c.get("tokenSymbol")
                }
                for c in sorted_chains
            ]
            
            result = {
                "total_tvl_usd": total_tvl,
                "top_chains": top_chains,
                "cached": False,
                "timestamp": datetime.now().isoformat()
            }
            
            _defi_cache["global_tvl"] = result
            return json.dumps(result)
            
        except httpx.HTTPError as e:
            return json.dumps({
                "error": "Failed to fetch DeFi stats",
                "details": str(e)
            })

    @mcp.tool()
    async def get_protocol_tvl(protocol_slug: str) -> str:
        """
        Get TVL and basic info for a specific DeFi protocol.
        
        Args:
            protocol_slug: The slug of the protocol (e.g., 'aave', 'uniswap', 'lido')
            
        Returns:
            JSON string with protocol details and TVL.
        """
        cache_key = f"protocol_{protocol_slug}"
        if cache_key in _defi_cache:
            return json.dumps({**_defi_cache[cache_key], "cached": True})
            
        url = f"{DEFI_LLAMA_BASE}/protocol/{protocol_slug}"
        
        try:
            async with http_client() as client:
                response = await client.get(url, timeout=10.0)
                response.raise_for_status()
                data = response.json()
                
            result = {
                "name": data.get("name"),
                "symbol": data.get("symbol"),
                "url": data.get("url"),
                "description": data.get("description"),
                "current_tvl": data.get("tvl", [])[-1].get("totalLiquidityUSD") if data.get("tvl") else None,
                "chains": data.get("chains"),
                "category": data.get("category"),
                "cached": False,
                "timestamp": datetime.now().isoformat()
            }
            
            _defi_cache[cache_key] = result
            return json.dumps(result)
            
        except httpx.HTTPError as e:
            return json.dumps({
                "error": f"Failed to fetch protocol '{protocol_slug}'",
                "details": str(e)
            })

    @mcp.tool()
    async def get_gas_price(chain: str = "ethereum") -> str:
        """
        Get current gas prices for a specific chain.
        Supports 'ethereum' via Etherscan. ETHERSCAN_API_KEY is optional and raises the rate limit.
        
        Args:
            chain: Blockchain network name (default: 'ethereum')
            
        Returns:
            JSON string with gas prices (Safe, Propose, Fast).
        """
        if chain.lower() != "ethereum":
            return json.dumps({"error": "Only Ethereum gas tracking is currently supported."})

        # Etherscan V2 answers without a key at a very low rate limit
        params = {"chainid": "1", "module": "gastracker", "action": "gasoracle"}
        api_key = os.getenv("ETHERSCAN_API_KEY")
        if api_key:
            params["apikey"] = api_key
        
        try:
            async with http_client() as client:
                response = await client.get("https://api.etherscan.io/v2/api", params=params)
                response.raise_for_status()
                data = response.json()
                
            # Etherscan reports errors with HTTP 200 and status "0"
            if data.get("status") != "1":
                return json.dumps({"error": "Etherscan API error", "details": data.get("result")})
            
            gas = data["result"]
            return json.dumps({
                "chain": "ethereum",
                "unit": "gwei",
                "safe_gas_price": gas["SafeGasPrice"],
                "propose_gas_price": gas["ProposeGasPrice"],
                "fast_gas_price": gas["FastGasPrice"],
                "base_fee": gas.get("suggestBaseFee"),
                "timestamp": datetime.now().isoformat()
            })
            
        except Exception as e:
            return json.dumps({"error": "Failed to fetch gas price", "details": str(e)})
