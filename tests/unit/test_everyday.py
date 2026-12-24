"""Stops, notifications, the scheduled check and the command line."""

import json
import plistlib
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import timedelta

import httpx
import pytest
from test_server import call, connect, environment, fails  # noqa: F401
from test_trading import make

from cryptointel import cli, schedule
from cryptointel.app import App
from cryptointel.config import Settings
from cryptointel.errors import InvalidInput, ProviderError
from cryptointel.models import Candle, Candles, utcnow
from cryptointel.notify import Notifier
from cryptointel.providers.exchanges import INTERVALS
from cryptointel.trading.exits import SLIPPAGE, ExitKeeper, _interval, trigger


def candle(open_, high, low, close, at=None):
    return Candle(open_time=at or utcnow(), open=open_, high=high, low=low, close=close, volume=1)


def test_trigger_prices():
    assert trigger(candle(100, 105, 99, 104), 90, 120) is None
    assert trigger(candle(100, 105, 89, 95), 90, 120) == (90, "stop")
    assert trigger(candle(80, 85, 78, 84), 90, 120) == (80, "stop")  # a gap fills lower, never at the stop
    assert trigger(candle(100, 125, 99, 124), 90, 120) == (120, "take-profit")
    assert trigger(candle(130, 135, 129, 131), 90, 120) == (130, "take-profit")
    assert trigger(candle(100, 125, 85, 110), 90, 120) == (90, "stop")  # both touched: the worse one counts


@pytest.fixture
async def held(tmp_path):
    """One BTC-like position bought at 50,000, and candles the test can set as (minutes ago, open, high, low, close)."""
    broker, market = make(tmp_path)
    await broker.order("BTC", "buy", quantity=0.4)
    keeper, moves = ExitKeeper(broker), []

    async def candles(pair, interval="1m", limit=200, venue=None):
        market.asked = interval
        rows = [candle(*prices, at=utcnow() - timedelta(minutes=ago)) for ago, *prices in moves]
        return Candles(venue="binance", pair=str(pair), fetched_at=utcnow(), interval=interval, candles=rows)

    market.candles = candles
    yield keeper, broker, moves
    broker.ledger.storage.close()


def set_back(keeper, **ago):
    then = (utcnow() - timedelta(**ago)).isoformat()
    keeper.db.execute("UPDATE exits SET created_at = ?, checked_at = ?", (then, then))


async def test_a_stop_missed_while_closed_fills_at_that_moment(held):
    keeper, broker, moves = held
    await keeper.protect("BTC", 45_000, 60_000, None)
    set_back(keeper, hours=5)
    moves += [
        (200, 50_000, 50_100, 49_000, 49_500),
        (100, 47_000, 47_500, 44_000, 44_500),
        (50, 44_500, 70_000, 44_000, 65_000),
    ]
    (message,) = await keeper.check()
    order = broker.ledger.orders(1)[0]
    assert float(order["average_price"]) == pytest.approx(
        45_000 * (1 - SLIPPAGE)
    )  # neither today's price nor the target
    assert "stop reached at" in message and order["side"] == "sell" and "stop" in order["reason"]
    account = broker.ledger.account()
    assert account.positions == {} and keeper.active() == {} and await keeper.check() == []
    assert account.cash == account.deposits + account.realized_pnl  # the accounting invariant still holds
    row = keeper.db.execute("SELECT rule_id, message FROM alert_events").fetchone()
    assert tuple(row) == (0, message)


async def test_trailing_stop_follows_highs_but_never_falls(held):
    keeper, broker, moves = held
    first = await keeper.protect("BTC", None, None, 10)
    assert first.trailing_stop_price == pytest.approx(45_000)
    set_back(keeper, minutes=30)
    moves += [(20, 50_000, 60_000, 55_000, 58_000)]
    assert await keeper.check() == []
    assert keeper.active()["BTC"].trailing_stop_price == pytest.approx(54_000)
    keeper.db.execute("UPDATE exits SET checked_at = ?", ((utcnow() - timedelta(minutes=10)).isoformat(),))
    moves[:] = [(5, 56_000, 56_500, 53_000, 53_500)]
    (message,) = await keeper.check()
    assert "trailing stop" in message
    assert float(broker.ledger.orders(1)[0]["average_price"]) == pytest.approx(54_000 * (1 - SLIPPAGE))


async def test_prices_from_before_the_stop_do_not_count(held):
    keeper, _, moves = held
    await keeper.protect("BTC", 45_000, None, None)
    set_back(keeper, minutes=10)
    moves += [(12, 44_000, 44_000, 40_000, 44_000)]
    assert await keeper.check() == [] and "BTC" in keeper.active()


async def test_exits_end_with_the_position(held):
    keeper, broker, moves = held
    await keeper.protect("BTC", 45_000, None, None)
    await broker.order("BTC", "sell", quantity=0.4)
    await broker.order("BTC", "buy", quantity=0.1)
    assert keeper.active() == {}  # an old stop must not hit a new position
    for bad in ((60_000, None, None), (None, 40_000, None), (None, None, 95), (float("nan"), None, None)):
        with pytest.raises(InvalidInput):
            await keeper.protect("BTC", *bad)
    with pytest.raises(InvalidInput, match="holds no ETH"):
        await keeper.protect("ETH", 1, None, None)
    await keeper.protect("BTC", 45_000, None, None)
    assert await keeper.protect("BTC", None, None, None) is None and keeper.active() == {}


async def test_two_processes_close_a_position_once(held):
    keeper, broker, _ = held
    await keeper.protect("BTC", 45_000, None, None)
    row = keeper.db.execute("SELECT * FROM exits").fetchone()
    from cryptointel.symbols import Pair

    assert keeper._close(Pair("BTC", "USDT"), row, 45_000, "stop", "binance")
    assert keeper._close(Pair("BTC", "USDT"), row, 45_000, "stop", "binance") is None
    assert len(broker.ledger.orders(10)) == 2


async def test_an_outage_loses_nothing(held, monkeypatch):
    keeper, broker, _ = held
    await keeper.protect("BTC", 45_000, None, None)
    set_back(keeper, minutes=30)
    before = keeper.active()["BTC"].checked_until

    async def down(*args, **kwargs):
        raise ProviderError("offline")

    monkeypatch.setattr(broker.market, "candles", down)
    assert await keeper.check() == [] and keeper.active()["BTC"].checked_until == before


def test_every_gap_fits_the_candle_limit():
    for gap in (timedelta(minutes=2), timedelta(hours=16), timedelta(days=60), timedelta(days=700)):
        assert gap.total_seconds() / INTERVALS[_interval(gap)] < 20_000


async def test_notifications_reach_every_channel_and_hide_secrets(make_http, tmp_path):
    sent = {}

    def handler(request):
        sent[request.url.host] = (str(request.url), json.loads(request.content))
        return httpx.Response(500 if request.url.host == "api.telegram.org" else 200, json={})

    cfg = Settings(data_dir=tmp_path, alert_webhook_url="https://hooks.example/secret", ntfy_topic="quiet-topic",
                   telegram_bot_token="123:TOKEN", telegram_chat_id="42")  # fmt: skip
    results = await Notifier(make_http(handler), cfg).send("hello")
    assert sent["ntfy.sh"] == ("https://ntfy.sh", {"topic": "quiet-topic", "title": "CryptoIntel", "message": "hello"})
    assert sent["api.telegram.org"] == (
        "https://api.telegram.org/bot123:TOKEN/sendMessage",
        {"chat_id": "42", "text": "hello"},
    )
    assert results["webhook"] is None and results["ntfy"] is None
    assert "HTTP 500" in results["telegram"] and "TOKEN" not in results["telegram"]
    assert "TOKEN" not in repr(cfg) and "quiet-topic" not in repr(cfg)


def test_schedule_files_are_valid():
    args = [r"C:\Program Files\A & B\pythonw.exe", "-P", "-m", "cryptointel", "check"]
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    root = ET.fromstring(schedule.windows_task(args, 5).split("?>", 1)[1])
    assert root.find(".//t:Command", ns).text == args[0] and root.find(".//t:Interval", ns).text == "PT5M"
    assert root.find(".//t:DisallowStartIfOnBatteries", ns).text == "false"
    assert plistlib.loads(schedule.launchd_plist(args, 5))["StartInterval"] == 300
    service, timer = schedule.systemd_units(["/home/a b/100%/python", "check"], 5)
    assert 'ExecStart="/home/a b/100%%/python" "check"' in service and "OnUnitActiveSec=5min" in timer


def test_schedule_refuses_a_temporary_copy(monkeypatch, tmp_path):
    assert schedule.is_temporary(r"C:\Users\a\AppData\Local\uv\cache\archive-v0\abc")
    assert schedule.is_temporary("/home/a/.cache/uv/archive-v0/abc")
    assert not schedule.is_temporary(r"C:\Users\a\AppData\Roaming\uv\tools\cryptointel")
    assert not schedule.is_temporary("/home/a/.local/share/uv/tools/cryptointel")
    monkeypatch.setattr(schedule, "is_temporary", lambda prefix: True)
    with pytest.raises(InvalidInput, match="uv tool install"):
        schedule.install(5, tmp_path)


def test_config_check_never_shows_other_entries(tmp_path):
    path = tmp_path / "c.json"
    assert cli.describe_config(path) == "no settings file"
    path.write_text(
        '{"mcpServers": {"other": {"command": "x", "env": {"KEY": "hunter2"}}, "cryptointel": {"command": "uvx"}}}'
    )
    assert cli.describe_config(path) == "listed as cryptointel"
    path.write_text('{"mcpServers": {"other": {"env": {"KEY": "hunter2"}}}}')
    assert cli.describe_config(path) == "not listed"
    path.write_text("{oops hunter2")
    assert "not valid JSON" in cli.describe_config(path) and "hunter2" not in cli.describe_config(path)


async def test_check_and_doctor_commands(tmp_path, make_http, capsys, monkeypatch):
    monkeypatch.setattr(schedule, "installed", lambda: False)
    monkeypatch.setattr(cli, "client_configs", dict)
    app = App(Settings(data_dir=tmp_path), make_http())
    await app.alerts.create("BTC", "price_above", 1)
    assert await cli.check(app) == 0
    assert "1 fired" in capsys.readouterr().out and app.alerts.events()
    assert await cli.doctor(app) == 0
    out = capsys.readouterr().out
    assert "binance: reachable" in out and "ago" in out and "none set up" in out
    assert await cli.notify_test(app) == 1
    await app.close()


def test_command_line(tmp_path):
    def run(*args):
        return subprocess.run(
            [sys.executable, "-m", "cryptointel", *args], capture_output=True, text=True, env=environment(tmp_path)
        )

    assert run("--version").stdout.strip().count(".") == 2
    assert "doctor" in run("--help").stdout and run("nonsense").returncode == 2


async def test_protection_through_the_server(connect):  # noqa: F811
    async with connect() as client:
        assert "holds no BTC" in await fails(client, "protect_paper_position", symbol="BTC", stop_price=1)
        await call(client, "place_paper_order", symbol="BTC", side="buy", usd_amount=500)
        await call(client, "protect_paper_position", symbol="BTC", stop_price=1, trail_pct=20)
        (p,) = (await call(client, "portfolio_report"))["protections"]
        assert p["asset"] == "BTC" and p["trailing_stop_price"] > 1
        assert "no stop" in (await call(client, "protect_paper_position", symbol="BTC"))["message"]
