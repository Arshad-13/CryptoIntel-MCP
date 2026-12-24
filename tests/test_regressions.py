"""One test per defect found in the December 2026 audit."""

import asyncio
import inspect
import json
import os
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]


async def call(fn, *args, **kwargs):
    result = fn(*args, **kwargs)
    if inspect.isawaitable(result):
        result = await result
    return json.loads(result)


async def server_tool(name, **kwargs):
    """Call a tool through the real FastMCP registry."""
    import market_server
    result = await market_server.mcp._tool_manager.call_tool(name, kwargs)
    return json.loads(result)


# --- Finding 1 and the stdout print: the server speaks clean MCP over stdio ---

async def test_server_stdout_carries_only_protocol_messages(tmp_path):
    # Unbuffered, or a stray print stays hidden until the process exits
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    proc = await asyncio.create_subprocess_exec(
        sys.executable, str(ROOT / "market_server.py"), cwd=tmp_path, env=env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"}}}
    try:
        proc.stdin.write((json.dumps(init) + "\n").encode())
        await proc.stdin.drain()
        first = await asyncio.wait_for(proc.stdout.readline(), 30)
        assert json.loads(first)["id"] == 1
    finally:
        proc.kill()
        await proc.wait()


def test_mcp_dependency_is_capped_below_v2():
    lines = (ROOT / "requirements.txt").read_text().splitlines()
    assert any(line.startswith("mcp") and "<2" in line for line in lines)


# --- Findings 4-7: paper account ---

@pytest.mark.parametrize("side,qty", [
    ("BUY", -1), ("BUY", 0), ("SELL", -1), ("banana", 1),
    ("BUY", float("nan")), ("BUY", float("inf")),
])
async def test_invalid_orders_are_rejected_and_change_nothing(account, side, qty):
    result = await call(account.execute_order, "BTC", side, qty)
    assert result["status"] == "REJECTED"
    positions = await call(account.get_positions)
    assert positions["balance_usd"] == 1_000_000 and positions["positions"] == {}


async def test_fill_uses_market_price_not_callers_price(account):
    result = await call(account.execute_order, "BTC", "BUY", 1, 90_000)
    assert result["status"] == "FILLED" and result["price"] == 50_000


async def test_limit_price_away_from_market_does_not_fill(account):
    assert (await call(account.execute_order, "BTC", "BUY", 1, 1.0))["status"] == "REJECTED"


async def test_no_live_price_means_no_fill(account):
    assert (await call(account.execute_order, "NOPE", "BUY", 1))["status"] == "REJECTED"


async def test_opening_a_position_is_not_a_loss(account):
    await call(account.execute_order, "BTC", "BUY", 1)
    summary = (await call(account.get_pnl_report))["summary"]
    assert summary["realized_pnl"] == 0 and summary["unrealized_pnl"] == 0
    account.prices["BTC"] = 51_000.0
    summary = (await call(account.get_pnl_report))["summary"]
    assert summary["unrealized_pnl"] == pytest.approx(1_000)
    assert summary["realized_pnl"] == 0


async def test_set_balance_is_a_deposit_not_a_profit(account):
    account.set_balance(5_000_000)
    assert (await call(account.get_pnl_report))["summary"]["total_pnl"] == 0


async def test_daily_loss_limit_blocks_buys_but_allows_exits(account):
    await call(account.execute_order, "BTC", "BUY", 2)
    account.prices["BTC"] = 44_000.0
    assert (await call(account.execute_order, "BTC", "SELL", 1))["realized_pnl"] == -6_000
    assert (await call(account.execute_order, "BTC", "BUY", 0.1))["status"] == "REJECTED"
    assert (await call(account.execute_order, "BTC", "SELL", 1))["status"] == "FILLED"


@pytest.mark.parametrize("symbol", ["usdt", "USDT/USD", "USDT"])
async def test_stablecoin_restriction_cannot_be_bypassed(account, symbol):
    assert (await call(account.execute_order, symbol, "BUY", 1))["status"] == "REJECTED"


# --- Findings 2-3: agents ---

@pytest.fixture
def bullish(account, monkeypatch):
    import agents.research_agent as research

    async def book(symbol, *a, **k):
        return json.dumps({"bids": [[50_000, 10.0], [49_999, 9.0]],
                           "asks": [[50_001, 1.0], [50_002, 1.0]]})

    monkeypatch.setattr(research, "fetch_ticker", account.fetch_ticker)
    monkeypatch.setattr(research, "fetch_orderbook", book)
    return account


async def test_autonomous_trade_executes_a_fraction_of_equity(bullish):
    from tools.agent_tools import auto_trade
    result = await call(auto_trade, "BTC/USDT", 50.0, 0.01)
    assert result["execution"]["status"] == "FILLED", result
    assert result["execution"]["value"] == pytest.approx(10_000, rel=0.01)


async def test_risk_agent_sees_the_portfolio(bullish):
    from tools.agent_tools import run_analysis_pipeline
    result = await call(run_analysis_pipeline, "BTC/USDT", 50.0)
    assert "risk_score" in result["risk_assessment"]
    assert "24h Change:** 2.50%" in result["research_report"]


async def test_concentrated_position_vetoes_more_buying(bullish):
    from tools.agent_tools import auto_trade
    for _ in range(3):
        await call(bullish.execute_order, "BTC", "BUY", 1)
    result = await call(auto_trade, "BTC/USDT", 50.0, 0.01)
    assert result["analysis"]["final_decision"]["action"] == "HOLD"
    assert result["execution"]["status"].upper() == "SKIPPED"


async def test_missing_risk_assessment_fails_closed(bullish):
    from agents.base_agent import AgentContext
    from agents.execution_agent import ExecutionAgent
    ctx = AgentContext(symbol="BTC/USDT", price=50_000.0, available_capital=1e6,
                       ml_prediction={"signal": "UP", "confidence": 0.99})
    decision = ExecutionAgent().think(ctx)
    if inspect.isawaitable(decision):
        decision = await decision
    assert decision.action.value == "HOLD"


# --- Findings 9-10: streams ---

PARTIAL_DEPTH = {"lastUpdateId": 1, "bids": [["50000.0", "1.0"]], "asks": [["50001.0", "2.0"]]}


class FakeSocket:
    """Delivers one partial-depth message, then stays open until closed."""

    def __init__(self):
        self.sent = False
        self.closed = asyncio.Event()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.sent:
            self.sent = True
            return json.dumps(PARTIAL_DEPTH)
        await self.closed.wait()
        raise StopAsyncIteration

    async def close(self):
        self.closed.set()


async def test_stream_parses_partial_depth_and_stops_cleanly(monkeypatch):
    import core.websocket_manager as wm
    connections = []

    def connect(*a, **k):
        connections.append(FakeSocket())
        return connections[-1]

    monkeypatch.setattr(wm.websockets, "connect", connect)
    before = asyncio.all_tasks()
    manager, seen = wm.WebSocketManager(), []
    stream_id = await manager.subscribe_binance_orderbook("BTC/USDT", seen.append)
    await asyncio.sleep(0.05)
    assert seen[-1]["bids"] == [[50000.0, 1.0]] and seen[-1]["asks"] == [[50001.0, 2.0]]
    await manager.unsubscribe(stream_id)
    await asyncio.sleep(0.05)
    assert len(connections) == 1
    assert asyncio.all_tasks() == before


async def test_stream_data_can_be_read_back(monkeypatch):
    import core.websocket_manager as wm
    monkeypatch.setattr(wm.websockets, "connect", lambda *a, **k: FakeSocket())
    sub = await server_tool("subscribe_orderbook_stream", symbol="BTC/USDT")
    await asyncio.sleep(0.05)
    data = await server_tool("get_stream_data", stream_id=sub["stream_id"])
    assert data["data"]["bids"] == [[50000.0, 1.0]]
    await server_tool("stop_stream", stream_id=sub["stream_id"])


async def test_unsupported_stream_exchange_is_an_error():
    assert "error" in await server_tool("subscribe_orderbook_stream", symbol="BTC/USDT", exchange="kraken")


# --- Data tools ---

@pytest.fixture
def http(monkeypatch):
    """Route every httpx client through a handler set by the test."""
    state = {"requests": []}
    real = httpx.AsyncClient

    def handler(request):
        state["requests"].append(request)
        return state["handler"](request)

    def client(*a, **k):
        k.pop("verify", None)
        return real(*a, **{**k, "transport": httpx.MockTransport(handler)})

    monkeypatch.setattr(httpx, "AsyncClient", client)

    async def instant(*_):
        return None

    import tools.price_tools as price
    monkeypatch.setattr(price._fetch_with_retry.retry, "sleep", instant)
    return state


async def test_history_and_global_return_json(http):
    http["handler"] = lambda r: httpx.Response(200, json={
        "prices": [[1700000000000, 1.0], [1700086400000, 2.0]], "data": {"markets": 5}})
    assert (await server_tool("get_historical_prices", asset_id="bitcoin"))["summary"]["price_change_pct"] == 100
    assert (await server_tool("get_global_market_data"))["markets"] == 5


async def test_api_failures_become_json_errors(http):
    http["handler"] = lambda r: httpx.Response(503)
    assert "error" in await server_tool("get_trending_coins")
    assert len(http["requests"]) == 3


async def test_not_found_is_not_retried(http):
    http["handler"] = lambda r: httpx.Response(404)
    assert "error" in await server_tool("get_coin_details", asset_id="no-such-coin")
    assert len(http["requests"]) == 1


async def test_gas_uses_etherscan_v2_without_a_key(http, monkeypatch):
    monkeypatch.delenv("ETHERSCAN_API_KEY", raising=False)
    http["handler"] = lambda r: httpx.Response(200, json={"status": "1", "result": {
        "SafeGasPrice": "0.3", "ProposeGasPrice": "0.4", "FastGasPrice": "0.5"}})
    assert (await server_tool("get_gas_price"))["fast_gas_price"] == "0.5"
    assert http["requests"][0].url.path == "/v2/api"


def test_http_clients_trust_the_system_certificate_store():
    """Antivirus and corporate proxies install their root there, not in certifi."""
    import truststore
    from core.http_client import ssl_context
    assert isinstance(ssl_context(), truststore.SSLContext)


def test_install_docs_never_overwrite_the_claude_config():
    for doc in ("README.md", "docs/INSTALLATION.md"):
        assert "cp docs/claude_desktop_config.json" not in (ROOT / doc).read_text(encoding="utf-8")
