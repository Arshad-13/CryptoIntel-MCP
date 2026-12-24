# Privacy

CryptoIntel runs on your own computer. It has no accounts, no analytics and no server of its own, and its author receives
nothing.

**What is stored, and where.** The paper account, alerts, trend log and any trades you import are kept in one database in the
data folder on your computer ([where that is](docs/INSTALLATION.md#settings)). They stay until you delete them.
`forget_my_trades` deletes imported trades, and deleting the folder removes everything.

**What leaves your computer**

- **To your AI provider:** whatever the assistant reads through these tools, including imported trades, holdings and results.
  Their privacy policy applies. If you do not want them to see your trades, do not import any.
- **To market data services** (Binance, Kraken, Coinbase, CoinGecko, DefiLlama, Etherscan, alternative.me): the names of the
  coins being looked up and, as with any website, your IP address. For imported trades this shows which coins you looked up
  prices for, but never amounts.
- **To ntfy, Telegram, Discord or Slack**, only if you set them up: the text of alerts and paper stops. On the public ntfy
  server, anyone who knows your topic can read them.

**Keys** you add are read from your settings and sent only to the service they belong to.

Questions: https://github.com/Arshad-13/CryptoIntel-MCP/issues
