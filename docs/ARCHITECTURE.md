# Architecture

```
cli.py               the command line: server, doctor, check, schedule, notify-test
server.py            tools and prompts; turns known errors into readable messages
dashboard.py         read-only Streamlit page on the same database
  app.py             builds every service once; runs alerts, valuations and signal scoring in the background
    providers/       HTTP client, exchange adapters, reference data
    streams.py       live Binance books and trades, one independent state per pair
    analytics/       slow trend, indicators, order book metrics, anomalies, backtests, portfolio risk
    trading/         ledger, risk rules, broker, position size, stops, autopilot
    journal/         the user's own trades: CSV formats, first-in-first-out accounting, review
    alerts.py        alert rules and events
    notify.py        phone and chat messages
    schedule.py      the operating system's scheduler
    ml/              DeepLOB (off by default)
    storage.py       SQLite with versioned migrations
```

## Rules the code relies on

- **Every market result names its source.** `MarketData` tries venues in order and adds a note when it had to switch.
  It never replaces one quote currency with another: USD and USDT are different pairs.
- **Money is `Decimal`.** The ledger keeps `cash + cost basis == deposits + realized P&L`, and property tests check it.
- **Risk checks fail closed.** If a holding cannot be priced, buying stops. Selling is always possible.
- **Checks and writes share one transaction.** `BEGIN IMMEDIATE` stops two processes from spending the same cash or
  firing the same alert twice.
- **No state is shared between pairs.**
- **Nothing looks ahead.** Tests change future candles and confirm that past signals stay the same.
- **Nothing is called a signal without a test.** Pass marks are committed before the test runs; see `EVIDENCE.md`.
- **Unknown stays unknown.** Imported sales without a known purchase get no profit figure.
- **Text from strangers is data.** Coin names and descriptions go through `clean()`.
- **Stdout belongs to the protocol.** Logs go to stderr.

## Adding things

- **An exchange:** subclass `Exchange` in `providers/exchanges.py`, add it to `VENUES` and to `Venue` in `config.py`,
  and record a real response in `tests/fixtures/`.
- **A strategy:** add a function and its parameter grid to `STRATEGIES` in `analytics/backtest.py`. The look-ahead and
  random-walk tests pick it up automatically.
- **A schema change:** append to `MIGRATIONS` in `storage.py`. Never edit an existing entry.
- **A tool:** add it to `server.py`, then run `uv run python scripts/generate_api_docs.py`. Say in the description which
  questions it answers, add one to `scripts/tool_choice.json`, and run `scripts/evaluate_tool_choice.py` to see whether
  Claude picks it. That script uses your own Claude allowance, so CI does not run it.
