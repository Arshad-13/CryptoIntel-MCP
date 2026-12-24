# CryptoIntel MCP

<!-- mcp-name: io.github.Arshad-13/cryptointel -->

Crypto market data, honest analysis, a review of your own trades, alerts and realistic paper trading for Claude and other
MCP clients.

It needs no API keys and cannot trade real money. Everything runs on your own computer.

## Install

You need [uv](https://docs.astral.sh/uv/getting-started/installation/).

**Claude Code**

```bash
claude mcp add cryptointel -- uvx cryptointel
```

**Claude Desktop**: open Settings > Developer > Edit Config and add this entry inside `mcpServers`. Keep any servers
that are already there. Then restart Claude Desktop.

```json
"cryptointel": {
  "command": "uvx",
  "args": ["cryptointel"]
}
```

More options, settings and troubleshooting: [docs/INSTALLATION.md](https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/docs/INSTALLATION.md).

## What you can ask

- "How is the crypto market today?"
- "What is the trend in ETH, and how much could I lose in a bad week?"
- "I want to buy SOL with a stop at 95 and risk 1% of $3,000. How much is that?"
- "Import my trades from C:\\Users\\me\\Downloads\\trades.csv and tell me what I could do better."
- "Which of the big coins stand out on the 4-hour chart?"
- "Would a moving-average crossover on SOL have beaten just holding it?"
- "Buy $2,000 of BTC in the paper account with a 10% trailing stop."
- "Tell me when BTC funding goes above 0.05%."

## What it does

| Area | Details |
|---|---|
| Market data | Binance, Kraken and Coinbase. Every result names its venue, pair and time, and says so if another venue had to be used |
| Analysis | The slow trend, what bad days and weeks have cost, and what argues against relying on it. Never "buy" or "sell" |
| Position size | How much to buy so that being wrong costs what you chose, fees included |
| Your own trades | Import a CSV from Binance, Kraken or Coinbase: holdings, true cost, fees, habits, and a comparison with bitcoin. No account is connected |
| Backtests | Fees, slippage, walk-forward parameters, and a comparison with holding and with 500 random timings |
| Live streams | Order flow, taker share, VPIN, and anomalies judged against each pair's own recent behaviour |
| Alerts | Price, 24 h move, funding and anomalies, sent to your phone (ntfy, Telegram), Discord or Slack |
| Paper trading | Fills walk the live order book. Stop-loss, take-profit and trailing stops, loss limits, a halt switch, and a log of every automated decision |
| Dashboard | A local page showing the same account: `uvx --from "cryptointel[dashboard]" cryptointel-dashboard` |

All tools and their arguments: [docs/API.md](https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/docs/API.md).

## Limits you should know

- **Not financial advice.** The slow trend passed one test on past prices, narrowly, and still fell 72% at worst. The old
  buy/sell checklist failed its test and was removed. All numbers: [docs/EVIDENCE.md](https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/docs/EVIDENCE.md).
- Alerts and paper stops are checked while your MCP client is open. To check them while it is closed, see
  [Alerts on your phone](https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/docs/INSTALLATION.md#alerts-on-your-phone). The computer has to be on.
- Imported trades stay on your computer, but what the assistant reads from them goes to your AI provider:
  [PRIVACY.md](https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/PRIVACY.md).
- Live streams use Binance only, which is unavailable in some countries. The other tools then use Kraken or Coinbase.
- The paper account is long only: no short positions, leverage or futures.
- Paper fills cannot model your own effect on the market or a queue of resting limit orders.
- A DeepLOB neural network is included but off by default. [docs/MODEL.md](https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/docs/MODEL.md) explains why, with measurements.

## Development

See [CONTRIBUTING.md](https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/CONTRIBUTING.md) and [docs/ARCHITECTURE.md](https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/docs/ARCHITECTURE.md). Licensed under [MIT](https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/LICENSE).
