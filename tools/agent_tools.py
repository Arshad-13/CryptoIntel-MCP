"""
Agent Tools - MCP Interface for Multi-Agent System

Exposes the agent orchestration capabilities via MCP tools.
"""

import json
from datetime import datetime
from mcp.server.fastmcp import FastMCP

from tools.trading_tools import execute_order

# NOTE: Lazy import to avoid circular dependency
# from agents.manager_agent import manager


# --- Shared Tools ---

async def run_analysis_pipeline(symbol: str, sentiment_score: float = 50.0) -> str:
    """
    Run the full multi-agent analysis pipeline for a symbol.
    
    This triggers:
    1. ResearchAgent: Fetches market data, runs ML analysis
    2. RiskAgent: Assesses portfolio risk
    3. ExecutionAgent: Plans optimal execution
    4. ManagerAgent: Aggregates and provides final recommendation
    
    Args:
        symbol: Trading pair (e.g., "BTC/USDT")
        sentiment_score: Fear & Greed index (0-100). Default 50 (neutral).
        
    Returns:
        JSON with final decision, sub-agent decisions, and research report.
    """
    from agents.manager_agent import manager  # Lazy import
    result = await manager.run_pipeline(symbol, sentiment_score)
    return json.dumps(result, default=str)


def get_agent_status() -> str:
    """
    Get the current status of all agents in the system.
    
    Returns:
        JSON with agent names, types, and active status.
    """
    from agents.manager_agent import manager  # Lazy import
    
    agents_info = [
        {
            "name": manager.name,
            "type": "Coordinator",
            "active": manager._is_active,
            "auto_execute": manager.auto_execute
        },
        {
            "name": manager.research_agent.name,
            "type": "Researcher",
            "active": manager.research_agent._is_active
        },
        {
            "name": manager.risk_agent.name,
            "type": "Risk Specialist",
            "active": manager.risk_agent._is_active
        },
        {
            "name": manager.execution_agent.name,
            "type": "Executor",
            "active": manager.execution_agent._is_active
        }
    ]
    
    return json.dumps({
        "total_agents": len(agents_info),
        "agents": agents_info
    })


def set_auto_execute(enabled: bool) -> str:
    """
    Enable or disable automatic trade execution by the agent system.
    
    Args:
        enabled: If True, the ExecutionAgent will actually place trades.
                 If False (default), it will only recommend but not execute.
    
    Returns:
        Confirmation message.
    """
    from agents.manager_agent import manager  # Lazy import
    manager.auto_execute = enabled
    status = "ENABLED" if enabled else "DISABLED"
    return json.dumps({
        "status": "success",
        "message": f"Auto-execution is now {status}",
        "auto_execute": enabled
    })


MIN_CONFIDENCE = 0.7
MAX_POSITION_FRACTION = 0.10


async def auto_trade(symbol: str, sentiment_score: float = 50.0, position_size: float = 0.01) -> str:
    """
    Analyze the market and, if the agents agree with enough confidence, place a PAPER trade.
    
    Args:
        symbol: Trading pair (e.g., 'BTC/USDT')
        sentiment_score: Fear & Greed index, 0 (extreme fear) to 100 (extreme greed). 50 is neutral.
        position_size: Share of account equity to buy with (0.01 = 1%, maximum 0.10).
            Sells close the whole position.
    
    Returns:
        JSON with analysis + execution results
    """
    from agents.manager_agent import ManagerAgent  # Lazy import
    
    if not 0 <= sentiment_score <= 100:
        return json.dumps({"error": "sentiment_score must be between 0 and 100", "symbol": symbol})
    if not 0 < position_size <= MAX_POSITION_FRACTION:
        return json.dumps({"error": f"position_size must be above 0 and at most {MAX_POSITION_FRACTION}", "symbol": symbol})
    
    try:
        manager = ManagerAgent()
        analysis = await manager.run_pipeline(symbol, sentiment_score, position_size)
        decision = analysis["final_decision"]
        plan = next(d for d in decision["metadata"]["sub_decisions"] if d["agent"] == "ExecutionAgent")
        
        if decision["action"] not in ("BUY", "SELL"):
            execution = {"status": "SKIPPED", "reason": f"Decision is {decision['action']}"}
        elif decision["confidence"] < MIN_CONFIDENCE or plan["action"] != decision["action"]:
            execution = {"status": "SKIPPED", "reason": "Confidence too low or agents disagree",
                         "confidence": decision["confidence"], "threshold": MIN_CONFIDENCE}
        else:
            execution = json.loads(await execute_order(
                symbol, plan["action"], plan["metadata"]["quantity"]))
        
        return json.dumps({
            "symbol": symbol,
            "mode": "PAPER",
            "analysis": analysis,
            "execution": execution,
            "timestamp": datetime.now().isoformat()
        }, default=str)
        
    except Exception as e:
        return json.dumps({
            "error": "Auto-trade failed",
            "details": str(e),
            "symbol": symbol
        })


def register_agent_tools(mcp: FastMCP) -> None:
    """
    Register Multi-Agent MCP tools.
    """
    mcp.tool()(run_analysis_pipeline)
    mcp.tool()(get_agent_status)
    mcp.tool()(set_auto_execute)
