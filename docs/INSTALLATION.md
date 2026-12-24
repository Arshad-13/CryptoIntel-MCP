# Installation and settings

## Requirements

[uv](https://docs.astral.sh/uv/getting-started/installation/), which also fetches Python 3.11 or newer if you do not have it.

Follow the two-step setup in the [README](../README.md#install). A complete example file for Claude Desktop is in
[claude_desktop_config.json](claude_desktop_config.json). **Merge it into your existing file; replacing the whole file
would remove your other servers.**

**Cursor:** add the same entry inside `mcpServers` in `~/.cursor/mcp.json`.

**VS Code:** run this once, or add the entry under `servers` in `.vscode/mcp.json`.

```bash
code --add-mcp "{\"name\":\"cryptointel\",\"command\":\"uvx\",\"args\":[\"cryptointel\"]}"
```

**Any other MCP client:** it is a local (stdio) server with the command `uvx` and the argument `cryptointel`.

To run from a clone instead:

```bash
git clone https://github.com/Arshad-13/CryptoIntel-MCP
cd CryptoIntel-MCP
uv run cryptointel
```

To use the newest unreleased code, replace `uvx cryptointel` with
`uvx --from git+https://github.com/Arshad-13/CryptoIntel-MCP cryptointel`.

The server waits silently for a client. That is normal.

**One-click file for Claude Desktop (experimental).** Each [release](https://github.com/Arshad-13/CryptoIntel-MCP/releases)
has a `cryptointel.mcpb` file. Open it with Claude Desktop, or drag it into Settings > Extensions. Claude then manages
Python itself. Some Microsoft Store versions of Claude Desktop have been reported to close the install window without
installing; use the steps in the README there.

## Alerts on your phone

1. Install the free [ntfy](https://ntfy.sh) app and subscribe to a long random topic, such as `ci-8f3kq92hd7xm41`. Anyone who
   knows the topic can read it, so treat it like a password.
2. Put this line in a file named `.env` in the data folder (see [Settings](#settings)):

   ```
   CRYPTOINTEL_NTFY_TOPIC=ci-8f3kq92hd7xm41
   ```

3. Install the command and try it:

   ```bash
   uv tool install cryptointel
   cryptointel notify-test
   ```

4. To check alerts and paper stops while your AI app is closed, every 5 minutes:

   ```bash
   cryptointel schedule            # --every 15 for another interval, --remove to stop
   ```

This uses Windows Task Scheduler, launchd or systemd. Nothing runs while the computer is off or asleep. Paper stops are
replayed afterwards at the prices of that moment; an alert is only sent if its condition still holds at the next check.
Anomaly alerts need live streams, so they work only while the server runs. The scheduled check reads settings from the `.env`
file, not from your AI app's configuration. The Windows version is tested; macOS and Linux are not yet.

For Telegram, create a bot with [@BotFather](https://t.me/BotFather), send it a message, and set
`CRYPTOINTEL_TELEGRAM_BOT_TOKEN` and `CRYPTOINTEL_TELEGRAM_CHAT_ID`.

## Importing your own trades

Ask your assistant to import the file by its full path. It shows a preview first.

| Exchange | File |
|---|---|
| Binance | Spot order > Trade history export |
| Kraken | History > Export > Trades |
| Coinbase | Transaction history (CSV) |
| Anything else | A CSV with the header `time,pair,side,quantity,price,fee,fee_asset` |

Example row: `2026-01-31 14:05:00,BTC/USDT,buy,0.01,43000,0.43,USDT`. Times are UTC. Sales are matched first in, first out.
Deposits, withdrawals, staking rewards and margin trades are skipped and counted. If two files contain the same trade, it is
imported once. The formats follow published
descriptions of the exports; if yours is refused, please open an issue with the header line only.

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
| `CRYPTOINTEL_NTFY_TOPIC` | none | Topic for the ntfy phone app |
| `CRYPTOINTEL_NTFY_SERVER` | `https://ntfy.sh` | Your own ntfy server |
| `CRYPTOINTEL_TELEGRAM_BOT_TOKEN`, `CRYPTOINTEL_TELEGRAM_CHAT_ID` | none | Telegram bot that sends alerts |
| `CRYPTOINTEL_COINGECKO_API_KEY` | none | Raises CoinGecko's rate limit |
| `CRYPTOINTEL_ETHERSCAN_API_KEY` | none | Raises Etherscan's rate limit; without it, gas prices sometimes fail |
| `CRYPTOINTEL_ENABLE_DEEPLOB` | `false` | Turns on the experimental model. Needs the `ml` extra |

The data folder is `%USERPROFILE%\.cryptointel` on Windows, `~/Library/Application Support/cryptointel` on macOS and
`~/.local/share/cryptointel` on Linux. Delete it to remove everything the server has stored.

## Troubleshooting

Start with `uvx cryptointel doctor`. It checks the exchanges, the data folder and whether Claude Desktop lists the server.

- **The server does not appear in Claude Desktop.** Use the full path to `uvx` as `command` (`where uvx` on Windows,
  `which uvx` elsewhere), then restart the app completely.
- **Installing fails with a certificate error.** Antivirus or company software is probably inspecting HTTPS. Add
  `"--native-tls"` as the first argument so that uv trusts your system's certificates. The server itself already does.
- **Binance is unavailable.** It blocks some countries. Set `CRYPTOINTEL_VENUES` to `["kraken", "coinbase"]`.
  Live streams and derivatives data need Binance and will not work.
