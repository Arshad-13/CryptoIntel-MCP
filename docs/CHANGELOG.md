# Changelog

All notable changes to the Market Intelligence MCP Server project.

## [Unreleased]

### Fixed
- The server instructions told the assistant to use `position_size`, which does not exist. They now name
  `position_size_calculator`, and a test checks every tool and field named in the instructions and descriptions.
- `portfolio_risk_report` says which questions it answers, so "which position is riskiest?" reaches it and not only
  `portfolio_report`.

### Added
- `scripts/evaluate_tool_choice.py` asks Claude 41 realistic questions and checks which tool it reaches for.

## [3.0.0] - 2026-12-25

### Removed
- `analyze_market` no longer says buy, sell or hold. On seven years of history that checklist had no usable edge, and three of
  its factors pointed the wrong way. See `EVIDENCE.md`.

### Changed
- `analyze_market` describes the slow trend, what bad days and weeks have cost, and cautions. Indicators, funding and
  sentiment are context only. Its default interval is now one day.
- `analyze_market` returns `summary`, `trend`, `losses` and `cautions`. `direction`, `strength` and `factors` are gone.
- `auto_paper_trade` follows one rule: it buys a coin above its 50-day average and sells the **whole** position below it,
  including coins bought by hand. Below the average it never buys. The size depends on what a bad week has cost.
- `price_history` returns `columns` and `rows` instead of candle objects, which takes about half the space.
- `signal_track_record` scores the trend after a week and asks for 1,000 results instead of 100. Old results appear as
  `checklist-v1`, marked as retired.
- `scan_market` calls its price `last_close`, because it is the last finished candle and not the live price.
- `set_trading_halt` now also stops `auto_paper_trade` from selling. Selling by hand and stops keep working.
- The `cryptointel` command has subcommands: `doctor`, `check`, `schedule` and `notify-test`. Without one it is the server.

### Added
- `import_trades`, `my_trades_report` and `forget_my_trades`: review your real trades from a CSV, without connecting an account.
- `position_size_calculator`, which keeps to the paper account's limits.
- `protect_paper_position`: stop-loss, take-profit and trailing stops, replayed after a break. They end with the position, and
  the order that closes it says so.
- `auto_trade_log`: every automated decision and its reason.
- Alerts through ntfy and Telegram, and a scheduled check for when your AI app is closed.
- Backtests of up to 20,000 candles, a `trend` strategy that tests the same 50-day rule on daily candles, and `beats_random_timing_pct`.
- `portfolio_risk_report` for your own coins.
- An MCP Registry entry, an experimental one-click bundle, and a privacy page.

### Fixed
- Several paper orders at the same moment could be refused with "a holding has no live price".
- An anomaly alert could miss an anomaly in the instant it was created.
- Selling more than the account holds named the wrong amount in the error.
- A stream that only an anomaly alert needed kept running after the alert was gone.
- `defi_protocol` often had no chains while DefiLlama was slow. It now falls back to a second list.

## [2.1.0] - 2026-12-24

### Fixed
- On Windows, the dashboard showed a separate, empty account when Claude Desktop came from the Microsoft Store. Data now
  lives in `%USERPROFILE%\.cryptointel`; an existing account is copied there on the first start.
- `auto_paper_trade` always claimed the same risk. It now states the loss for the actual position.
- `stop_watching` said a stream had stopped although an anomaly alert restarted it. It now names the alert.
- `trend` said "mixed" whenever price crossed the 20 EMA. It now follows the order of the averages only, and
  `price_vs_ema_20_pct` shows bounces and pullbacks.
- `defi_protocol` downloaded up to 30 MB and often timed out. It now reads only the first few kilobytes, and still returns the
  total, with a note, if the list of chains does not arrive.
- An oversized order names the one limit that applies and the amount that would be allowed.

### Changed
- `book_imbalance` is now called `top_5_weighted_imbalance`, which is what it always measured.

### Added
- `backtest_strategy` reports how many candles were used, and how many of them only chose parameters.
- `depth_imbalance`, which can be recalculated from the reported depths.
- Notes when a venue does not publish a field, or when its last trade is outside the current quotes.

## [2.0.0] - 2026-12-24

A rewrite. The 1.x server could not start on a fresh install, and several of its tools returned wrong results.

### Changed
- Install and run with `uvx`; the package and command are called `cryptointel`, replacing `market_server.py`.
- Tools fetch their own data from a symbol instead of taking pasted order books. All tools are new or renamed; see `API.md`.
- Paper orders fill against the live order book. A caller can set a limit, but no longer the fill price.
- The paper account is stored on disk and starts with $100,000. Positions from 1.x were only in memory and do not carry over.
- `DeepLOB-Lite`, which was a formula, is now called a heuristic. The real model is included but off by default.

### Added
- Technical analysis, market scan, derivatives, venue comparison, walk-forward backtests, signal track record, portfolio risk.
- Alerts that are actually checked, on price, 24 h move, funding and anomalies.
- Kraken and Coinbase for all exchange data, with explicit fallback.
- CI on Windows and Linux, a daily check of the external APIs, and generated tool documentation.

### Fixed
- Orders with negative size or an invalid side were filled, and could create money.
- Risk limits were never applied, and the daily loss was never recorded.
- Realized P&L counted open positions as losses.
- Order book streams were always empty and could not be stopped.
- Anomaly detection reported a spread shock on every market it was shown.
- Certificate errors on computers where antivirus software inspects HTTPS.

## [1.27.0] - 2026-01-25 - PUBLIC RELEASE

### Added - Autonomous Trading & Capital Management
- **Autonomous Trade Execution**: `autonomous_trade(symbol, sentiment, position_size)`
  - One-command market analysis + execution
  - Multi-agent pipeline (Research, Risk, Execution)
  - Confidence threshold (70%) before execution
  - Full audit trail with analysis breakdown
- **Capital Management Tools**: 4 new MCP tools
  - `get_balance()`: Current balance with P&L summary
  - `reset_balance()`: Reset to $1M, clear positions
  - `set_balance(amount)`: Set custom starting capital
  - `get_pnl_report()`: Comprehensive profit/loss analysis

### Changed - Production Ready
- **Direct HTTP APIs**: Complete CCXT removal
  - Faster initialization (no market loading)
  - More reliable (fewer dependencies)
  - Works in all environments
- **Comprehensive Documentation**: 1,500+ lines
  - Professional README with badges
  - Installation, API, Architecture guides
  - Dashboard usage documentation
  - Contributing guidelines

### Fixed
- Async event loop error in autonomous_trade
- Dashboard ticker fetch error (removed CCXT dependency)
- MCP server print statements breaking JSON-RPC

### Security
- Paper trading only (safe for testing)
- Risk limits enforced
- No real money integration

## [1.26.0] - 2026-01-25

### Added - Phase 16: WebSocket Streaming
- **WebSocket Manager**: `core/websocket_manager.py`
  - Real-time WebSocket connections with auto-reconnection
  - Exponential backoff for connection resilience (up to 5 attempts)
  - Message normalization to unified format across exchanges
  - Connection pooling for multi-symbol concurrent streaming
- **Streaming Tools**: `tools/streaming_tools.py` - 5 new MCP tools
  - `subscribe_orderbook_stream(symbol, exchange)`: Subscribe to live orderbook
  - `subscribe_ticker_stream(symbol, exchange)`: Subscribe to live ticker
  - `stop_stream(stream_id)`: Stop an active stream
  - `list_active_streams()`: Get all active WebSocket connections
  - `check_stream_health(stream_id)`: Check connection status
- **Binance Integration**: WebSocket support for orderbook (@depth20) and ticker streams
- **Test Suite**: `tests/test_websocket.py` - 11 comprehensive tests
  - StreamSubscription dataclass verification
  - WebSocketManager initialization and lifecycle
  - Message normalization (orderbook + ticker)
  - Stream subscription/unsubscription
  - Tool function validation

### Changed
- **Dependencies**: Added `websockets>=12.0` to requirements.txt
- **Server Integration**: Updated `market_server.py` to register streaming tools
- **Package Exports**: Updated `tools/__init__.py` to export streaming functions

---

## [1.25.0] - 2026-01-25

### Added - Phase 15: Multi-Agent Orchestration
- **Multi-Agent System**: 4 specialized agents + ManagerAgent coordinator
  - `ManagerAgent`: Weighted voting aggregation, pipeline orchestration
  - `ResearchAgent`: Market data fetching, ML predictions, analysis reports
  - `RiskAgent`: Portfolio concentration checks, exposure limits
  - `ExecutionAgent`: Smart order routing, slippage optimization
- **Agent Tools**: 3 new MCP tools
  - `run_analysis_pipeline(symbol, sentiment_score)`: Trigger full agent swarm
  - `get_agent_status()`: Check all agents' current state
  - `set_auto_execute(enabled)`: Toggle automatic trade execution
- **Agent Communication**: `AgentContext` and `AgentDecision` dataclasses for inter-agent messaging
- **Test Suite**: `tests/test_agents.py` - Comprehensive agent pipeline verification

### Changed
- **Exchange Tools**: Enhanced error handling with debug logging for firewall issues
  - Added stderr logging for troubleshooting network blocking
  - Increased timeout from 10s to 30s for exchange API calls
  - Fixed circular import in `tools/agent_tools.py` with lazy imports

### Fixed
- **Firewall Compatibility**: Resolved `ExchangeNotAvailable` errors in Claude Desktop
  - Root cause: Windows Firewall blocking Python subprocess HTTPS requests
  - Solution: Added firewall rule instructions in README
- **Circular Import**: Fixed import dependency between `agents` and `tools` packages
  - Changed to lazy imports in `tools/agent_tools.py`

---

## [1.24.0] - 2026-01-15

### Added - Phase 14: Interactive Dashboard
- **Streamlit Dashboard**: `dashboard.py` with 4 tabs
  - Market Intel: Live price, 24h change, orderbook depth chart
  - Deep Brain: Agent reasoning, ML signals, microstructure features
  - Execution & Risk: Portfolio balance, positions, risk limits
  - Alerts: Alert history with timestamps
- **Dependencies**: Added `streamlit` and `plotly` to requirements

### Changed
- **Tool Refactoring**: Moved all tool functions to module scope
  - `exchange_tools.py`: `fetch_orderbook`, `fetch_ticker` now importable
  - `strategy_tools.py`: `get_trading_signal` exposed at module level
  - `trading_tools.py`: `execute_order`, `get_positions` made accessible
  - `alert_tools.py`: Alert functions moved to module scope
- **Shared Library Pattern**: Dashboard can directly import core/tool functions

---

## [1.23.0] - 2026-01-14

### Added - Phase 13: Strategy Engine
- **Strategy Orchestration**: `core/strategy_engine.py`
  - Multi-signal aggregation (ML + Sentiment + Risk/Reward)
  - Weighted confidence scoring
  - Final Buy/Sell/Hold decision logic
- **Strategy Tools**: `tools/strategy_tools.py`
  - `get_trading_signal(symbol, sentiment_score)`: Aggregated trading signal
- **Dependencies**: Added `onnxruntime` for ML inference
- **Test Suite**: `tests/test_strategy.py`

---

## [1.22.0] - 2026-01-13

### Added - Phase 12: Execution Engine
- **Risk Engine**: `core/risk_engine.py`
  - Pre-trade checks: max trade size, daily loss limits
  - Position concentration validation
  - Restricted assets blacklist
- **Paper Trading**: `tools/trading_tools.py`
  - Mock order execution with price validation
  - Portfolio state management (in-memory)
  - Position tracking with P&L
- **Test Suite**: `tests/test_execution.py`

---

## [1.21.0] - 2026-01-12

### Added - Phase 11: Persistence Layer
- **Database**: `core/database.py`
  - SQLite schema for alerts, market data, portfolios
  - Async operations with `aiosqlite`
  - Automatic table creation on startup
- **Alert Persistence**: Updated `alert_tools.py` to use DB
- **Background Service**: Updated to log alerts to database
- **Dependency**: Added `aiosqlite`
- **Test Suite**: `tests/test_persistence.py`

---

## [1.20.0] - 2026-01-11

### Added - Phase 10: Smart Notifications
- **Background Service**: `core/background_service.py`
  - Persistent monitoring loop for price alerts
  - Integrated into `market_server.py` startup
- **Alert Tools**: `tools/alert_tools.py`
  - `create_price_alert`, `check_alerts`, `mark_alerts_read`
- **Test Suite**: `tests/test_alert_tools.py`

---

## [1.19.0] - 2026-01-10

### Added - Phase 9: Portfolio & Risk Intelligence
- **Portfolio Tools**: `tools/portfolio_tools.py`
  - `analyze_portfolio_risk`: Concentration, volatility, VaR scoring
  - `simulate_slippage`: Market impact estimation for large orders
- **Test Suite**: `tests/test_portfolio_tools.py`

---

## [1.18.0] - 2026-01-09

### Added - Phase 8: AI Prediction Engine
- **DeepLOB Lite**: `core/ml_models.py`
  - Lightweight price direction prediction
  - Order Flow Imbalance (OFI) based features
  - Mock model (no actual training)
- **ML Tools**: `tools/ml_tools.py`
  - `predict_price_direction(symbol, exchange)`
- **Test Suite**: `tests/test_ml_prediction.py`

---

## [1.17.0] - 2026-01-08

### Added - Phase 7: Exchange Connectivity
- **CCXT Integration**: `tools/exchange_tools.py`
  - `fetch_orderbook`: Live L2 data from 6+ exchanges
  - `fetch_ticker`: Price, volume, 24h change
  - `list_supported_exchanges`
- **Dependencies**: Added `ccxt`, `numpy`
- **Test Suite**: `tests/test_exchange_tools.py` (with mocking)

---

## [1.16.0] - 2026-01-07

### Added - Phase 5: MCP Prompts
- **Prompt Templates**: `prompts/market_prompts.py`
  - `daily_briefing`: Market summary for a symbol
  - `analyze_liquidity`: Liquidity and slippage analysis
  - `hunt_anomalies`: Manipulation detection

---

## [1.15.0] - 2026-01-06

### Added - Phase 4: External API Integration
- **Sentiment Tools**: `tools/sentiment_tools.py`
  - `get_fear_greed_index`: Fear & Greed Index (Alternative.me)
- **DeFi Tools**: `tools/defi_tools.py`
  - `get_defi_tvl`: DeFi protocol TVL (DeFi Llama)
  - `get_gas_price`: Ethereum gas tracker (Etherscan stub)
- **Dependencies**: Added `httpx`, `cachetools`
- **Test Suite**: `tests/test_external_apis.py`

---

## [1.14.0] - 2026-01-05

### Added - Phase 3: Anomaly Detection
- **Anomaly Detection**: `core/anomaly_detection.py`
  - Spoofing detection logic
  - Layering detection logic
  - Market regime classification
- **Anomaly Tools**: `tools/anomaly_tools.py`
  - `detect_spoofing`, `detect_layering`, `classify_market_regime`

---

## [1.13.0] - 2026-01-04

### Added - Phase 2: Core Analytics
- **Analytics Engine**: `core/analytics.py`
  - Microstructure calculations (OFI, OBI, Microprice, VPIN)
  - Ported from Genesis2025
- **Data Validator**: `core/data_validator.py`
  - Order book validation utilities
- **Microstructure Tools**: `tools/microstructure_tools.py`
  - `calculate_microstructure_features`, `analyze_orderbook`
- **Price Tools**: `tools/price_tools.py`
  - `get_crypto_price`, `analyze_spread`
- **Test Suite**: `tests/test_core_analytics.py`

---

## [1.12.0] - 2026-01-03

### Added - Phase 1: Project Setup
- **Project Structure**: Created clean directory layout
  - `core/`, `tools/`, `prompts/`, `tests/`
- **MCP Server**: `market_server.py` entry point
- **Dependencies**: `requirements.txt` with MCP, FastMCP, pydantic
- **Git**: Initialized repository with `.gitignore`

---

## Format
- **[Version]** - Date
- **Added**: New features
- **Changed**: Changes to existing functionality
- **Deprecated**: Soon-to-be removed features
- **Removed**: Removed features
- **Fixed**: Bug fixes
- **Security**: Vulnerability patches
