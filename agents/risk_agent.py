"""
Risk Agent - Portfolio Risk Specialist

Focuses on:
- Position sizing
- Exposure limits
- Volatility assessment
- Stop-loss recommendations
"""

from .base_agent import BaseAgent, AgentContext, AgentDecision, AgentAction
from core.risk_engine import risk_engine


class RiskAgent(BaseAgent):
    """
    Analyzes risk factors and recommends position sizing.
    """
    
    def __init__(self):
        super().__init__("RiskAgent")
        self.max_position_pct = 0.10  # Max 10% of capital in one asset
        self.volatility_threshold = 0.05  # 5% vol = high risk
    
    async def think(self, context: AgentContext) -> AgentDecision:
        """
        Analyze portfolio risk based on context.
        """
        # Calculate position concentration as a share of cash plus this position
        position_value = context.current_position * (context.price or 0)
        equity = context.available_capital + position_value
        concentration = position_value / equity if equity > 0 else 0
        
        # Hard blocks: no new buying, whatever the score. Exits stay allowed.
        buy_blocks = []
        if not context.price:
            buy_blocks.append("No price data")
        if context.available_capital <= 0:
            buy_blocks.append("No capital available for trading")
        if concentration >= self.max_position_pct:
            buy_blocks.append(f"Position already {concentration:.1%} of equity (max {self.max_position_pct:.0%})")
        if risk_engine.is_halted():
            buy_blocks.append("Daily loss limit reached")
        
        # Assess risk level
        risk_factors = []
        risk_score = 0.0
        
        # Check concentration risk
        if concentration > self.max_position_pct:
            risk_factors.append(f"Position concentration {concentration:.1%} exceeds {self.max_position_pct:.1%}")
            risk_score += 0.3
            
        # Check sentiment risk (extreme fear or greed)
        if context.sentiment_score is not None:
            if context.sentiment_score < 20:
                risk_factors.append(f"Extreme Fear ({context.sentiment_score})")
                risk_score += 0.2
            elif context.sentiment_score > 80:
                risk_factors.append(f"Extreme Greed ({context.sentiment_score})")
                risk_score += 0.2
                
        # Determine action based on risk
        if buy_blocks:
            action = AgentAction.ALERT
            rationale = f"New buys blocked: {'; '.join(buy_blocks)}"
            confidence = 1.0
        elif risk_score > 0.5:
            action = AgentAction.ALERT
            rationale = f"HIGH RISK: {'; '.join(risk_factors)}"
            confidence = 0.8
        elif risk_score > 0.2:
            action = AgentAction.HOLD
            rationale = f"Moderate risk detected: {'; '.join(risk_factors)}"
            confidence = 0.6
        else:
            action = AgentAction.HOLD  # Risk agent doesn't initiate trades
            rationale = "Risk levels acceptable"
            confidence = 0.9
            
        return AgentDecision(
            agent_name=self.name,
            action=action,
            confidence=confidence,
            rationale=rationale,
            metadata={
                "risk_score": round(risk_score, 2),
                "risk_factors": risk_factors,
                "buy_blocked": bool(buy_blocks) or risk_score > 0.5,
                "buy_blocks": buy_blocks,
                "concentration": round(concentration, 4),
                "max_suggested_position": round(self.max_position_pct * equity, 2)
            }
        )
    
    async def act(self, decision: AgentDecision, context: AgentContext) -> AgentContext:
        """
        Update context with risk assessment.
        """
        context.risk_assessment = decision.metadata
        context.add_message(
            self.name,
            f"{decision.action.value}: {decision.rationale}",
            "WARNING" if decision.action == AgentAction.ALERT else "INFO"
        )
        return context
