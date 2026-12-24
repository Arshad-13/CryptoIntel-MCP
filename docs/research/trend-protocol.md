# Slow trend test: rule and pass marks, fixed in advance

Written and committed before the evaluation was run. Do not edit after the first run; add notes to the results instead.

**Why.** On ten large coins (BTC ETH SOL XRP BNB DOGE ADA AVAX LINK LTC, 2020 to 2026) holding a coin only while it
closed above its 50-day average looked better than holding all the time. That was exploratory: five lengths were tried
on coins picked because they are large today. This test uses prices that were not looked at.

**Rule.** At each daily close (UTC): above the 50-day simple average means hold from the next open, otherwise cash.

**Data.** Every Binance USDT spot pair in the public archive, including delisted ones. Excluded: stablecoins, fiat, gold
and leveraged tokens. A gap of more than 2 days, or an open more than 5x away from the previous close, starts a new
listing, because symbols get reused (LUNA). A listing that ends is sold at its last close.

**Universe.** On the first day of each month: the 30 pairs with the highest dollar volume over the previous 30 days,
listed for at least 60 days. Equal weights; the money of a coin that disappears stays in cash until the next month.

**Costs.** 12 bps per side on every change of position, for the rule and for holding.

- **Test A:** 2020-01-01 to 2026-11-30, without the ten coins above.
- **Test B:** start of data to 2019-12-31, all coins. Too short to prove anything alone, so only its sign counts.

**Timing gain** = daily return of the rule minus (its average exposure x the daily return of holding). It is zero for a
rule that is merely invested less.

**PASS needs all of:**
1. Test A: the 95% interval of the timing gain is above zero (bootstrap of 28-day blocks, 5000 draws).
2. Test A: higher Sharpe ratio and smaller maximum drawdown than holding.
3. Test A: the timing gain stays positive at double costs.
4. Test B: the timing gain is positive.

**Consequences.** Pass: the trend may drive `auto_paper_trade`, described with these numbers. Fail: the trend is only
described, never presented as a reason to buy or sell, and `auto_paper_trade` does not trade on it.

**Known limits.** Coins move together, so test A is not independent of the exploratory years. Only one exchange.
