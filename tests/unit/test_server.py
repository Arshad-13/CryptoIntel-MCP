import asyncio
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from mcp import Client, StdioServerParameters

from cryptointel.analytics.portfolio import summarize
from cryptointel.app import App
from cryptointel.config import Settings
from cryptointel.server import INSTRUCTIONS, create_server


@pytest.fixture
def connect(tmp_path, make_http):
    """The client has to be opened and closed inside the test's own task."""
    return lambda: Client(create_server(App(Settings(data_dir=tmp_path, max_order_usd=2_000), make_http())))


async def call(client, name, **args):
    result = await client.call_tool(name, args)
    text = result.content[0].text if result.content else ""
    assert not result.is_error, f"{name}: {text}"
    data = result.structured_content
    return data["result"] if set(data) == {"result"} else data


async def fails(client, name, **args):
    result = await client.call_tool(name, args)
    assert result.is_error
    return result.content[0].text


async def test_every_tool_is_documented_and_annotated(connect):
    async with connect() as client:
        tools = (await client.list_tools()).tools
        assert 20 <= len(tools) <= 35
        for tool in tools:
            assert tool.description and tool.annotations and tool.output_schema, tool.name
        destructive = {t.name for t in tools if t.annotations.destructive_hint}
        assert destructive == {"delete_alert", "reset_paper_account", "forget_my_trades"}


async def test_prompts_only_name_real_tools(connect):
    async with connect() as client:
        names = {t.name for t in (await client.list_tools()).tools}
        for prompt in (await client.list_prompts()).prompts:
            text = (await client.get_prompt(prompt.name)).messages[0].content.text
            mentioned = {w.strip(".,") for w in text.split() if "_" in w}
            assert mentioned - {"out_of_sample", "buy_and_hold", "beats_random_timing_pct"} <= names


async def test_instructions_and_descriptions_only_name_real_things(connect):
    """Claude follows these texts, so a tool or field that does not exist sends it the wrong way."""

    def fields(schema):
        if isinstance(schema, dict):
            return set(schema.get("properties", {})).union(*map(fields, schema.values()))
        return set().union(*map(fields, schema)) if isinstance(schema, list) else set()

    async with connect() as client:
        tools = (await client.list_tools()).tools
        known = {t.name for t in tools}.union(*(fields(t.input_schema) | fields(t.output_schema) for t in tools))
        for name, text in [("instructions", INSTRUCTIONS), *((t.name, t.description) for t in tools)]:
            assert set(re.findall(r"\b[a-z0-9]+(?:_[a-z0-9]+)+\b", text)) <= known, name


async def test_tool_choice_questions_cover_every_tool(connect):
    """scripts/evaluate_tool_choice.py asks Claude these; a renamed or new tool needs its question updated."""
    cases = json.loads((Path(__file__).parents[2] / "scripts" / "tool_choice.json").read_text("utf-8"))
    async with connect() as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert {tool for case in cases for tool in case["accept"] if tool} == names


async def test_market_tools_on_recorded_data(connect):
    async with connect() as client:
        snapshot = await call(client, "market_snapshot", symbol="bitcoin")
        assert snapshot["ticker"]["pair"] == "BTC/USDT" and snapshot["ticker"]["venue"] == "binance"
        assert "NOPE" in await fails(client, "market_snapshot", symbol="NOPE")


async def test_paper_account_through_the_protocol(connect):
    async with connect() as client:
        order = await call(client, "place_paper_order", symbol="BTC", side="buy", usd_amount=1000)
        assert order["mode"] == "paper" and order["filled_quantity"] > 0
        assert "$2,000 limit" in await fails(client, "place_paper_order", symbol="BTC", side="buy", usd_amount=3000)
        await fails(client, "place_paper_order", symbol="BTC", side="banana", quantity=1)
        report = await call(client, "portfolio_report")
        assert report["holdings"][0]["asset"] == "BTC" and report["realized_pnl_usd"] == 0
        assert [o["status"] for o in await call(client, "order_history")] == ["rejected", "filled"]
        assert "Nothing was changed" in await fails(client, "reset_paper_account", confirm=False)
        await call(client, "reset_paper_account", confirm=True, starting_cash=500)
        assert (await call(client, "portfolio_report"))["cash_usd"] == 500


async def test_alerts_through_the_protocol(connect):
    async with connect() as client:
        rule = await call(client, "create_alert", symbol="BTC", condition="price_above", threshold=1e9)
        assert [r["id"] for r in await call(client, "list_alerts")] == [rule["id"]]
        await call(client, "delete_alert", alert_id=rule["id"])
        assert await call(client, "list_alerts") == [] and await call(client, "triggered_alerts") == []


async def test_live_tools_explain_that_a_stream_is_needed(connect):
    async with connect() as client:
        assert "watch_market" in await fails(client, "short_term_signal", symbol="BTC")
        assert await call(client, "live_metrics") == []


def test_portfolio_risk_numbers():
    rng = np.random.default_rng(0)
    a = rng.normal(0, 0.02, 1000)
    risk = summarize(["A", "B"], np.stack([a, a]), np.array([0.25, 0.25]), 10_000)
    assert risk.correlations == {"A/B": 1.0} and risk.assets[0].share_of_risk_pct == pytest.approx(50)
    assert risk.var_95_1d_usd == pytest.approx(10_000 * 0.5 * 0.02 * 1.645, rel=0.1)
    assert risk.worst_day_usd > risk.expected_shortfall_95_1d_usd > risk.var_95_1d_usd


def environment(tmp_path):
    return {**os.environ, "CRYPTOINTEL_DATA_DIR": str(tmp_path), "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}  # fmt: skip


def test_stdout_carries_only_protocol_messages(tmp_path):
    hello = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
    }
    process = subprocess.Popen([sys.executable, "-m", "cryptointel"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, env=environment(tmp_path), text=True, encoding="utf-8")  # fmt: skip
    process.stdin.write(json.dumps(hello) + "\n")
    process.stdin.flush()
    first = process.stdout.readline()
    rest, _ = process.communicate(timeout=20)  # closing stdin must end the server
    assert json.loads(first)["result"]["serverInfo"]["name"] == "CryptoIntel"
    assert all(json.loads(line) for line in rest.splitlines())
    assert process.returncode == 0


LOCAL_TOOLS = {"watch_market", "place_paper_order", "portfolio_report", "portfolio_risk_report", "order_history",
               "create_alert", "live_metrics", "short_term_signal", "set_trading_halt", "list_alerts",
               "triggered_alerts", "delete_alert", "stop_watching", "protect_paper_position", "import_trades",
               "my_trades_report", "forget_my_trades"}  # fmt: skip


def live_server(tmp_path):
    env = {**environment(tmp_path), "CRYPTOINTEL_ALERT_INTERVAL_SECONDS": "5"}
    return StdioServerParameters(command=sys.executable, args=["-m", "cryptointel"], env=env)


@pytest.mark.live
async def test_live_market_tools_over_stdio(tmp_path):
    calls = [
        ("market_snapshot", {"symbol": "ETH"}), ("order_book", {"symbol": "SOL", "venue": "kraken"}),
        ("price_history", {"symbol": "BTC"}), ("compare_venues", {"symbol": "ETH/USDT"}),
        ("derivatives_overview", {"symbol": "BTC"}), ("market_overview", {}), ("coin_profile", {"asset": "ETH"}),
        ("defi_protocol", {"slug": "aave"}), ("ethereum_gas", {}), ("analyze_market", {"symbol": "BTC"}),
        ("technical_analysis", {"symbol": "ETH", "interval": "1d"}), ("scan_market", {}),
        ("backtest_strategy", {"symbol": "BTC", "strategy": "ema_cross"}), ("auto_paper_trade", {"symbol": "BTC"}),
        ("signal_track_record", {}), ("auto_trade_log", {}),
        ("position_size_calculator", {"symbol": "BTC", "stop_price": 100}),
    ]  # fmt: skip
    async with Client(live_server(tmp_path)) as c:
        results = await asyncio.gather(*(call(c, name, **args) for name, args in calls))
        assert results[11]["failed"] == {} and len(results[11]["rows"]) == 10
        everything = {t.name for t in (await c.list_tools()).tools}
    assert everything - {name for name, _ in calls} - LOCAL_TOOLS == {"reset_paper_account"}  # covered offline


@pytest.mark.live
async def test_live_account_streams_and_alerts_over_stdio(tmp_path):
    used = set()

    async def ok(name, **args):
        used.add(name)
        return await call(c, name, **args)

    async with Client(live_server(tmp_path)) as c:
        await ok("watch_market", symbol="BTC")
        for asset in ("BTC", "ETH"):
            await ok("place_paper_order", symbol=asset, side="buy", usd_amount=5000)
        assert 0 < (await ok("portfolio_risk_report"))["var_95_1d_usd"] < 10_000
        assert len(await ok("order_history")) == 2
        await ok("protect_paper_position", symbol="ETH", trail_pct=5)
        assert (await ok("portfolio_report"))["protections"][0]["asset"] == "ETH"
        path = tmp_path / "mine.csv"
        path.write_text("time,pair,side,quantity,price,fee,fee_asset\n2024-03-01 12:00:00,ETH/BTC,buy,2,0.055,0.01,BNB\n"
                        "2025-03-01 12:00:00,ETH/EUR,sell,1,2100,2,EUR\n")  # fmt: skip
        report = await ok("import_trades", path=str(path), confirm=True)
        assert report["new_trades"] == 2 and report["without_dollar_value"] == 0
        assert (await ok("my_trades_report"))["holdings"][0]["asset"] == "ETH"
        assert (await call(c, "portfolio_risk_report", account="mine"))["invested_pct"] == pytest.approx(100)
        await ok("forget_my_trades", confirm=True)
        alert = await ok("create_alert", symbol="BTC", condition="price_above", threshold=1)
        live = (await ok("live_metrics", symbol="BTC"))[0]
        assert live["connected"] and live["last_update_age_seconds"] < 5
        assert (await ok("short_term_signal", symbol="BTC"))["data_age_seconds"] < 5
        await ok("set_trading_halt", halted=True)
        await ok("list_alerts")
        async with asyncio.timeout(20):  # the background monitor, not this test, has to fire it
            while not (events := await ok("triggered_alerts")):  # noqa: ASYNC110
                await asyncio.sleep(0.5)
        assert events[0]["rule_id"] == alert["id"]
        await ok("delete_alert", alert_id=alert["id"])
        await ok("stop_watching", symbol="BTC")
    async with Client(live_server(tmp_path)) as c:  # a restarted server still has the positions
        assert len((await ok("portfolio_report"))["holdings"]) == 2
    assert used == LOCAL_TOOLS
