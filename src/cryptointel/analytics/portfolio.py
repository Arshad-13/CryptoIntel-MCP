"""Portfolio risk measured from real daily returns."""

import asyncio

import numpy as np
from pydantic import BaseModel, Field

from ..errors import InvalidInput, ProviderError
from ..providers.exchanges import MarketData
from ..symbols import Pair

DAYS = 180
MIN_DAYS = 60


class AssetRisk(BaseModel):
    asset: str
    weight_pct: float = Field(description="Share of equity")
    volatility_annualized_pct: float
    share_of_risk_pct: float = Field(description="Contribution to the portfolio's variance")


class PortfolioRisk(BaseModel):
    equity_usd: float
    invested_pct: float
    days_of_history: int
    volatility_annualized_pct: float
    var_95_1d_usd: float = Field(description="Historical one-day loss exceeded on 5% of days")
    expected_shortfall_95_1d_usd: float = Field(description="Average loss on those worst 5% of days")
    worst_day_usd: float
    max_drawdown_pct: float = Field(description="Of today's weights, rebalanced daily over the period")
    assets: list[AssetRisk]
    correlations: dict[str, float] = Field(description="Pairwise correlation of daily returns")
    note: str = "Based on past returns of today's holdings. Future losses can be larger."


async def portfolio_risk(
    holdings: dict[str, float | None], equity: float | None, market: MarketData, quote: str
) -> PortfolioRisk:
    """`holdings` maps each asset to its dollar value."""
    if not holdings:
        raise InvalidInput("The account holds no positions, so there is no market risk to measure.")
    if equity is None or None in holdings.values():
        raise ProviderError("The account cannot be valued because a holding has no live price.")
    assets = list(holdings)
    history = await asyncio.gather(*(market.candles(Pair(a, quote), "1d", DAYS) for a in assets))

    closes = [{c.open_time.date(): c.close for c in h.candles} for h in history]
    days = sorted(set.intersection(*(set(c) for c in closes)))
    if len(days) < MIN_DAYS:
        raise ProviderError(f"Only {len(days)} shared days of price history; {MIN_DAYS} are needed.")
    prices = np.array([[c[d] for d in days] for c in closes])
    returns = prices[:, 1:] / prices[:, :-1] - 1
    weights = np.array([(value or 0) / equity for value in holdings.values()])
    return summarize(assets, returns, weights, equity)


def summarize(assets: list[str], returns: np.ndarray, weights: np.ndarray, equity: float) -> PortfolioRisk:
    daily = weights @ returns
    covariance = np.atleast_2d(np.cov(returns))
    variance = float(weights @ covariance @ weights)
    shares = weights * (covariance @ weights) / variance if variance else np.zeros(len(weights))
    cutoff = np.quantile(daily, 0.05)
    curve = np.concatenate([[1.0], np.cumprod(1 + daily)])
    correlation = np.atleast_2d(np.corrcoef(returns))
    year = np.sqrt(365)
    return PortfolioRisk(
        equity_usd=equity, invested_pct=float(weights.sum()) * 100, days_of_history=returns.shape[1],
        volatility_annualized_pct=float(np.sqrt(variance) * year) * 100,
        var_95_1d_usd=max(0.0, float(-cutoff) * equity),
        expected_shortfall_95_1d_usd=max(0.0, float(-daily[daily <= cutoff].mean()) * equity),
        worst_day_usd=max(0.0, float(-daily.min()) * equity),
        max_drawdown_pct=float((1 - curve / np.maximum.accumulate(curve)).max()) * 100,
        assets=[
            AssetRisk(asset=a, weight_pct=float(w) * 100, share_of_risk_pct=float(s) * 100,
                      volatility_annualized_pct=float(np.sqrt(covariance[i, i]) * year) * 100)
            for i, (a, w, s) in enumerate(zip(assets, weights, shares, strict=True))
        ],
        correlations={
            f"{assets[i]}/{assets[j]}": round(float(correlation[i, j]), 2)
            for i in range(len(assets)) for j in range(i + 1, len(assets))
        },
    )  # fmt: skip
