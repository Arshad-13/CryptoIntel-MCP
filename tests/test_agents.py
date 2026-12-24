"""Agent decisions. End-to-end pipeline behaviour is covered in test_regressions.py."""

from agents.base_agent import AgentAction, AgentContext, AgentDecision
from agents.execution_agent import ExecutionAgent
from agents.risk_agent import RiskAgent


def context(**kwargs):
    return AgentContext(**{"symbol": "BTC/USDT", "price": 50_000.0, "sentiment_score": 50.0,
                           "available_capital": 1_000_000.0, **kwargs})


def test_decision_serializes():
    decision = AgentDecision("TestAgent", AgentAction.BUY, 0.85, "because")
    assert decision.to_dict()["action"] == "BUY"


async def test_risk_agent_accepts_a_normal_portfolio():
    decision = await RiskAgent().think(context())
    assert decision.metadata["buy_blocked"] is False


async def test_risk_agent_blocks_buying_without_capital_or_when_concentrated():
    for ctx in (context(available_capital=0.0), context(current_position=10.0), context(price=None)):
        assert (await RiskAgent().think(ctx)).metadata["buy_blocked"] is True


async def test_execution_agent_buys_the_requested_fraction():
    ctx = context(ml_prediction={"signal": "UP", "confidence": 0.8}, position_fraction=0.02,
                  risk_assessment={"buy_blocked": False})
    decision = await ExecutionAgent().think(ctx)
    assert decision.action == AgentAction.BUY and decision.metadata["quantity"] == 0.4


async def test_execution_agent_can_exit_even_when_buying_is_blocked():
    ctx = context(ml_prediction={"signal": "DOWN", "confidence": 0.8}, current_position=2.0,
                  risk_assessment={"buy_blocked": True})
    decision = await ExecutionAgent().think(ctx)
    assert decision.action == AgentAction.SELL and decision.metadata["quantity"] == 2.0
