"""The `cryptointel` command. Without arguments it is the MCP server; the rest is for people."""

import argparse
import asyncio
import json
import logging
import os
import sys
from datetime import datetime
from importlib.metadata import version
from pathlib import Path

from . import schedule
from .app import App
from .config import Settings
from .errors import CryptoIntelError
from .models import utcnow
from .symbols import Pair

LAST_CHECK = "last_check.txt"


async def check(app: App) -> int:
    """One round of what the server does in the background. Live-stream alerts need the server and are skipped."""
    fired = [*await app.alerts.check(streams=False), *await app.check_exits()]
    if app.ledger.account().positions:
        await app.broker.portfolio()
    await app.analyst.score_due()
    (app.settings.data_dir / LAST_CHECK).write_text(utcnow().isoformat())
    print(
        f"Checked {len(app.alerts.rules())} alerts and {len(app.exits.active())} protected positions; {len(fired)} fired."
    )
    for message in fired:
        print(f"  {message}")
    return 0


async def notify_test(app: App) -> int:
    results = await app.notifier.send("Test message from CryptoIntel. Alerts will arrive here.")
    if not results:
        print(f"No channel is set up. Add one to {app.settings.data_dir / '.env'}; see docs/INSTALLATION.md.")
    for name, error in results.items():
        print(f"{name}: {'sent' if error is None else error}")
    return int(not results or any(results.values()))


def client_configs() -> dict[str, Path]:
    """Every place where Claude Desktop may keep its settings. The Microsoft Store version uses a private folder."""
    home = Path.home()
    found: dict[str, Path] = {}
    if sys.platform == "win32":
        name = Path("Claude") / "claude_desktop_config.json"
        found["Claude Desktop"] = Path(os.environ.get("APPDATA", home / "AppData/Roaming")) / name
        packages = Path(os.environ.get("LOCALAPPDATA", home / "AppData/Local")) / "Packages"
        for package in packages.glob("Claude_*"):
            found["Claude Desktop (Microsoft Store)"] = package / "LocalCache/Roaming" / name
    elif sys.platform == "darwin":
        found["Claude Desktop"] = home / "Library/Application Support/Claude/claude_desktop_config.json"
    return found


def describe_config(path: Path) -> str:
    """Says whether the server is listed. Other entries can hold secrets and are never shown."""
    if not path.exists():
        return "no settings file"
    try:
        servers = json.loads(path.read_text(encoding="utf-8-sig")).get("mcpServers", {})
        names = [n for n, s in servers.items() if "cryptointel" in f"{n} {s.get('command')} {s.get('args')}".lower()]
    except (OSError, ValueError, AttributeError):
        return "the file is not valid JSON, so Claude Desktop cannot read it"
    return f"listed as {', '.join(names)}" if names else "not listed"


async def doctor(app: App) -> int:
    s, bad = app.settings, 0

    def line(ok: bool, name: str, text: str) -> None:
        nonlocal bad
        bad += not ok
        print(f"{'ok ' if ok else '!! '} {name}: {text}")

    line(True, "Version", f"{version('cryptointel')} on Python {sys.version.split()[0]}")
    line(True, "Data folder", str(s.data_dir))
    account = app.ledger.account()
    line(True, "Paper account", f"{len(account.positions)} positions, {len(app.alerts.rules())} active alerts")

    async def reach(venue: str) -> str | None:
        try:
            quote = "USDT" if venue == "binance" else "USD"
            await app.market.ticker(Pair("BTC", quote), venue)
        except CryptoIntelError as exc:
            return str(exc)
        return None

    problems = await asyncio.gather(*map(reach, s.venues))
    for venue, problem in zip(s.venues, problems, strict=True):
        line(problem is None, venue, problem or "reachable")
    for name, path in client_configs().items():
        line(True, name, describe_config(path))
    line(True, "Notifications", ", ".join(app.notifier.channels()) or "none set up")
    last, scheduled = s.data_dir / LAST_CHECK, schedule.installed()
    age = (
        f", last ran {utcnow() - datetime.fromisoformat(last.read_text()):}".split(".")[0] + " ago"
        if last.exists()
        else ""
    )
    line(True, "Check while closed", ("scheduled" if scheduled else "not scheduled") + age)
    return int(bad > 0)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="cryptointel", description="Without a command, runs the MCP server for an AI app."
    )
    root.add_argument("--version", action="version", version=version("cryptointel"))
    commands = root.add_subparsers(dest="command")
    commands.add_parser("doctor", help="find out why something does not work")
    commands.add_parser("check", help="check alerts and paper stops once")
    commands.add_parser("notify-test", help="send a test message to your phone or webhook")
    plan = commands.add_parser("schedule", help="run the check regularly, also while your AI app is closed")
    plan.add_argument("--every", type=int, default=5, metavar="MINUTES")
    plan.add_argument("--remove", action="store_true")
    return root


def main() -> None:
    args = parser().parse_args()
    if args.command is None:
        from .server import serve

        serve()
        return
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    try:
        if args.command == "schedule":
            if args.remove:
                print("Removed." if schedule.remove() else "Nothing was scheduled.")
            else:
                schedule.install(args.every, Settings().data_dir)
                print(f"Alerts and paper stops are now checked every {args.every} minutes while this computer is on.")
            return
        sys.exit(asyncio.run(_with_app({"doctor": doctor, "check": check, "notify-test": notify_test}[args.command])))
    except CryptoIntelError as exc:
        sys.exit(str(exc))


async def _with_app(action) -> int:  # noqa: ANN001
    app = App()
    try:
        return await action(app)
    finally:
        await app.close()
