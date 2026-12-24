<!-- mcp-name: io.github.Arshad-13/cryptointel -->

<p align="center">
  <img src="https://raw.githubusercontent.com/Arshad-13/CryptoIntel-MCP/main/assets/banner.svg" alt="CryptoIntel: crypto market intelligence for your AI assistant" width="100%">
</p>

<p align="center">
  <a href="https://pypi.org/project/cryptointel/"><img src="https://img.shields.io/pypi/v/cryptointel?style=for-the-badge&label=PyPI&labelColor=0B0E11&color=F7931A" alt="PyPI version"></a>
  <a href="https://github.com/Arshad-13/CryptoIntel-MCP/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/Arshad-13/CryptoIntel-MCP/ci.yml?branch=main&style=for-the-badge&label=tests&labelColor=0B0E11&color=0ECB81" alt="Test status"></a>
  <img src="https://img.shields.io/badge/python-3.11+-F7931A?style=for-the-badge&labelColor=0B0E11" alt="Python 3.11 or newer">
  <a href="https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-F7931A?style=for-the-badge&labelColor=0B0E11" alt="MIT license"></a>
</p>

CryptoIntel is an [MCP](https://modelcontextprotocol.io) server that gives Claude and other AI assistants live crypto data
and 35 tools to analyse it. It shows you **the trend, the risk and what your own trades really earned**, and never tells you
to buy or sell.

## Install

First install [uv](https://docs.astral.sh/uv/getting-started/installation/).

**Claude Code**

```bash
claude mcp add cryptointel -- uvx cryptointel
```

**Claude Desktop:** open Settings > Developer > Edit Config, add this inside `mcpServers`, then restart the app.

```json
"cryptointel": {
  "command": "uvx",
  "args": ["cryptointel"]
}
```

Something not working? Run `uvx cryptointel doctor`, or see the
[install guide](https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/docs/INSTALLATION.md), which also covers Cursor and VS Code.

## Ask it

> 📉 *What is the trend in ETH, and how much could I lose in a bad week?*
>
> 🎯 *I want to buy SOL with a stop at 95 and risk 1% of $3,000. How much is that?*
>
> 🧾 *Import my trades from this CSV and tell me what I could do better.*
>
> 🧪 *Would a moving-average crossover on SOL have beaten just holding it?*
>
> 🔔 *Tell me when BTC funding goes above 0.05%.*

## What you get

| Feature | What it does |
|---|---|
| 📊 **Market data** | Prices, order books and history from Binance, Kraken and Coinbase, plus funding, DeFi and gas |
| 📉 **Trend and risk** | Where a coin stands against its 50-day average, and what bad weeks have cost |
| 🎯 **Position size** | How much to buy for the loss you choose, fees included |
| 🧾 **Your own trades** | True cost, profit, fees and habits from a Binance, Kraken or Coinbase CSV |
| 🧪 **Backtests** | With costs, compared with holding and with random timing |
| 💼 **Paper trading** | Live order book fills, stops, loss limits and a log of automated decisions |
| 🔔 **Alerts** | Price, funding and unusual activity, sent to your phone, Discord or Slack |
| 🖥️ **Dashboard** | `uvx --from "cryptointel[dashboard]" cryptointel-dashboard` |

## Tested honestly

Our own buy/sell signals failed on seven years of data, so we removed them. The 50-day trend rule passed on 318 coin
listings from 2020 to 2026, but narrowly:

| | 🟠 Hold above the 50-day average | ⚪ Always hold |
|---|---:|---:|
| Return per year | +16% | -26% |
| Worst fall | -72% | -99% |

Its real advantage could be as small as 1% a year. [Method and all results](https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/docs/EVIDENCE.md)

## Good to know

- ⚠️ **Not financial advice.** Past results do not predict future ones.
- **No real trading.** It cannot connect to an exchange account. Paper trading has no shorts or leverage.
- **Alerts and stops** are checked while your AI app is open, or [on a schedule](https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/docs/INSTALLATION.md#alerts-on-your-phone) while your computer is on.
- **Your data stays on your computer**, but what the assistant reads goes to your AI provider. [Privacy](https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/PRIVACY.md)

---

<p align="center">
  <a href="https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/docs/API.md">All tools</a> ·
  <a href="https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/docs/DASHBOARD.md">Dashboard</a> ·
  <a href="https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/docs/MODEL.md">Neural network (off by default)</a> ·
  <a href="https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/docs/CHANGELOG.md">Changelog</a> ·
  <a href="https://github.com/Arshad-13/CryptoIntel-MCP/blob/main/CONTRIBUTING.md">Contributing</a>
</p>
