# CryptoIntel MCP

Live crypto market data, analysis, alerts and realistic paper trading for Claude and other MCP clients.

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
- "What do you think about ETH right now, and what contradicts that view?"
- "Which of the big coins stand out on the 4-hour chart?"
- "Would a moving-average crossover on SOL have beaten just holding it?"
- "Buy $2,000 of BTC in the paper account, then show me my risk."
- "Tell me when BTC funding goes above 0.05%."

## What it does

| Area | Details |
|---|---|
| Market data | Binance, Kraken and Coinbase. Every result names its venue, pair and time, and says so if another venue had to be used |
| Analysis | Indicators, order book, funding and sentiment combined by a transparent checklist, with every factor shown |
| Track record | Views on the 1-hour chart are logged and scored four hours later against a baseline |
| Backtests | Fees, slippage, next-candle execution, walk-forward parameters and a buy-and-hold comparison |
| Live streams | Order flow, taker share, VPIN, and anomalies judged against each pair's own recent behaviour |
| Alerts | Price, 24 h move, funding and anomalies, with an optional Discord or Slack webhook |
| Paper trading | Fills walk the live order book. Average-cost accounting, position and daily loss limits, and a halt switch |
| Dashboard | A local page showing the same account: `uvx --from "cryptointel[dashboard]" cryptointel-dashboard` |

All tools and their arguments: [docs/API.md](https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/docs/API.md).

## Limits you should know

- **Not financial advice.** No strategy or signal here has been shown to be profitable.
- Alerts, streams and signal scoring only work while the server is running, which normally means while your MCP client is open.
- Live streams use Binance only, which is unavailable in some countries. The other tools then use Kraken or Coinbase.
- Paper fills cannot model your own effect on the market or a queue of resting limit orders.
- A DeepLOB neural network is included but off by default. [docs/MODEL.md](https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/docs/MODEL.md) explains why, with measurements.

## Development

See [CONTRIBUTING.md](https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/CONTRIBUTING.md) and [docs/ARCHITECTURE.md](https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/docs/ARCHITECTURE.md). Licensed under [MIT](https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/LICENSE).
