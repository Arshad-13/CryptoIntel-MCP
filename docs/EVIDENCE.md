# What the evidence says

This page holds every test behind what CryptoIntel tells people. Both can be repeated with the scripts named below. Past
prices only; nothing here is a forecast or financial advice.

## The old buy/sell checklist: no usable edge, so it was removed

Versions 2.0 and 2.1 added trend, momentum, RSI, funding, Fear & Greed and the order book into "buy", "sell" or "hold".
Tested hour by hour on ten large coins from January 2020 to November 2026: 156,986 buy or sell views.

Each factor scored from -1 to +1. `strength` was their weighted average; +0.35 or more meant buy, and -0.35 or less sell.

| Factor | Weight | Score |
|---|---|---|
| Trend | 35% | (EMA 20 - EMA 50) / ATR |
| Momentum | 25% | 4 x MACD histogram / ATR |
| RSI stretch | 15% | (50 - RSI) / 20, only below 30 or above 70 |
| Funding | 10% | -average rate / 0.05%, only beyond 0.02% |
| Fear & Greed | 10% | (50 - index) / 50, only below 25 or above 75 |
| Order book | 5% | Weighted balance of the five best levels |

| Held for | Average gain per view (100 bps = 1%) | 95% interval |
|---|---|---|
| 4 hours (the main test) | +5.0 bps | +1.4 to +8.7 |
| 24 hours | +5.6 bps | -9.3 to +21.8 |
| 1 week | +33.3 bps | -28.2 to +107.1 |

- A round trip costs about 24 bps, so the 4-hour gain cannot be traded.
- It faded: 13.9 bps in 2020, 2.4 in 2025 and -0.1 in 2026.
- **Betting against extremes went the wrong way.** Over a week, the RSI, funding and Fear & Greed votes were each followed
  by moves against them (-154, -252 and -282 bps, all intervals below zero). They are now shown only as context.
- The order book factor (5% of the score) has no history and was left out.

Repeat it: `python scripts/validate_checklist.py fetch DIR`, then `evaluate DIR`.

## The slow trend: passed a test fixed in advance

**Rule:** hold a coin while its daily close is above its 50-day average, otherwise hold cash.

The rule, data, costs and pass marks were [committed](research/trend-protocol.md) before the test was run, and it was run
once. The main test covers 318 listings from 2020 to November 2026, chosen month by month from the 30 most traded pairs at that
time. It includes coins that later collapsed or were delisted, and leaves out the ten coins on which the idea was found.

| Test A, 2020 to 2026 | Trend rule | Always holding |
|---|---|---|
| Yearly return | +16.2% | -26.2% |
| Sharpe ratio | 0.56 | 0.13 |
| Worst fall from a high | 72% | 99% |

| Check | Result |
|---|---|
| Gain over the same exposure without timing | **+21.2% a year, 95% interval +1.2% to +43.1%** |
| The same at double costs | +18.4% a year |
| Before 2020 (short, only its sign counts) | +11.5% a year, interval -27.1% to +51.1% |

**How to read this**

- It passed, but only just: the interval starts at +1.2%.
- **A 72% fall is still a 72% fall.** The rule reduced losses; it did not prevent them.
- Most of the gain came in 2020 and 2021. Every year was positive, but the later ones were smaller.
- It lags in strong markets: on the ten large coins, holding earned more than the rule in most rising years.
- Coins move together, so these are not 318 independent tests. One exchange, long only, no taxes.
- Published studies of trend rules in crypto disagree with each other.

Repeat it: `python scripts/validate_trend.py fetch DIR`, then `evaluate DIR`.

## How the tools use this

- `analyze_market` describes the trend, how much bad weeks have cost, and what argues against relying on it. It never says
  buy or sell.
- `auto_paper_trade` follows the trend rule with paper money and logs every decision.
- `backtest_strategy` compares results with holding and with 500 random timings of the same trades.
- `signal_track_record` needs at least 1,000 scored views before it means anything. A real 53% hit rate takes about 1,700
  independent calls to tell from luck.

The DeepLOB neural network has its own page: [MODEL.md](MODEL.md).
