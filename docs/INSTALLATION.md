# Installation and settings

## Requirements

[uv](https://docs.astral.sh/uv/getting-started/installation/), which also fetches Python 3.11 or newer if you do not have it.

Follow the two-step setup in the [README](../README.md#install). A complete example file for Claude Desktop is in
[claude_desktop_config.json](claude_desktop_config.json). **Merge it into your existing file; replacing the whole file
would remove your other servers.**

To run from a clone instead:

```bash
git clone https://github.com/Arshad-13/CryptoIntel-MCP
cd CryptoIntel-MCP
uv run cryptointel
```

To use the newest unreleased code, replace `uvx cryptointel` with
`uvx --from git+https://github.com/Arshad-13/CryptoIntel-MCP cryptointel`.

The server waits silently for a client. That is normal.

## Settings

All settings are optional. Set them under `env` in your client's configuration, or in a `.env` file in the data folder.

| Variable | Default | Meaning |
|---|---|---|
| `CRYPTOINTEL_DATA_DIR` | see below | Where the account, alerts and signal log are stored |
| `CRYPTOINTEL_VENUES` | `["binance", "kraken", "coinbase"]` | Exchanges, in order of preference |
| `CRYPTOINTEL_DEFAULT_QUOTE` | `USDT` | Quote currency when you name only an asset |
| `CRYPTOINTEL_STARTING_CASH` | `100000` | Cash for a new paper account |
| `CRYPTOINTEL_FEE_BPS` | `10` | Trading fee, in hundredths of a percent |
| `CRYPTOINTEL_MAX_ORDER_USD` | `25000` | Largest single buy |
| `CRYPTOINTEL_MAX_ASSET_FRACTION` | `0.25` | Largest share of equity in one asset |
| `CRYPTOINTEL_MAX_DAILY_LOSS_FRACTION` | `0.05` | Daily loss at which buying stops |
| `CRYPTOINTEL_ALERT_INTERVAL_SECONDS` | `30` | How often alerts are checked |
| `CRYPTOINTEL_ALERT_WEBHOOK_URL` | none | Discord or Slack webhook that receives fired alerts |
| `CRYPTOINTEL_COINGECKO_API_KEY` | none | Raises CoinGecko's rate limit |
| `CRYPTOINTEL_ETHERSCAN_API_KEY` | none | Raises Etherscan's rate limit; without it, gas prices sometimes fail |
| `CRYPTOINTEL_ENABLE_DEEPLOB` | `false` | Turns on the experimental model. Needs the `ml` extra |

The data folder is `%LOCALAPPDATA%\cryptointel` on Windows, `~/Library/Application Support/cryptointel` on macOS and
`~/.local/share/cryptointel` on Linux. Delete it to remove everything the server has stored.

## Troubleshooting

- **The server does not appear in Claude Desktop.** Use the full path to `uvx` as `command` (`where uvx` on Windows,
  `which uvx` elsewhere), then restart the app completely.
- **Installing fails with a certificate error.** Antivirus or company software is probably inspecting HTTPS. Add
  `"--native-tls"` as the first argument so that uv trusts your system's certificates. The server itself already does.
- **Binance is unavailable.** It blocks some countries. Set `CRYPTOINTEL_VENUES` to `["kraken", "coinbase"]`.
  Live streams and derivatives data need Binance and will not work.
