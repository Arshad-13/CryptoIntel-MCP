"""Ask Claude realistic questions and check which CryptoIntel tool it reaches for first.

    python scripts/evaluate_tool_choice.py              # tools found by search, the Claude Code default
    python scripts/evaluate_tool_choice.py --upfront    # every tool loaded at the start, as some apps do
    python scripts/evaluate_tool_choice.py --only 3 3 17  # these questions, one of them twice

It needs a signed-in `claude` command and uses that account's allowance. Claude talks to a stand-in server that has the
real tool definitions but never runs a tool, so no market is called and no paper account is touched. Each question stops
after the first step, which can hold several calls made together; one accepted call among them is enough. The accepted answers are in tool_choice.json. Answers vary between runs, so one miss is weak
evidence; repeat the question before changing a description.
"""
# ruff: noqa: ASYNC240 - small local files, written before any question is asked

import argparse
import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import mcp_types as types
from mcp import Client
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from cryptointel.app import App
from cryptointel.config import Settings
from cryptointel.server import INSTRUCTIONS, create_server

CASES = Path(__file__).with_name("tool_choice.json")
PREFIX = "mcp__cryptointel__"


async def stand_in(definitions: str) -> None:
    listed = types.ListToolsResult.model_validate_json(await asyncio.to_thread(Path(definitions).read_text, "utf-8"))

    async def list_tools(*_: Any) -> types.ListToolsResult:
        return listed

    async def call_tool(*_: Any) -> types.CallToolResult:
        text = "This is a test of tool choice. Nothing was run and there is no data."
        return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=True)

    server = Server("CryptoIntel", instructions=INSTRUCTIONS, on_list_tools=list_tools, on_call_tool=call_tool)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


async def ask(question: str, args: argparse.Namespace, claude: str, folder: str) -> dict[str, Any]:
    """The CryptoIntel tools Claude calls together in its first step. None of them if it answers directly."""
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}
    env["ENABLE_TOOL_SEARCH"] = "false" if args.upfront else "true"
    command = [claude, "-p", "--model", args.model, "--effort", args.effort, "--output-format", "stream-json", "--verbose",
               "--no-session-persistence", "--setting-sources", "", "--disable-slash-commands", "--strict-mcp-config",
               "--mcp-config", str(Path(folder, "mcp.json")), "--tools", "" if args.upfront else "ToolSearch",
               "--allowedTools", "mcp__cryptointel"]  # fmt: skip
    process = await asyncio.create_subprocess_exec(
        *command, cwd=folder, env=env, limit=2**24, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL)  # fmt: skip
    assert process.stdin and process.stdout
    seen: dict[str, Any] = {
        "tools": [],
        "tools_offered": 0,
        "searched": False,
        "error": "Claude stopped without an answer",
    }
    try:
        async with asyncio.timeout(args.timeout):
            process.stdin.write(question.encode())
            process.stdin.close()
            async for line in process.stdout:
                event = json.loads(line)
                if event.get("type") == "system" and event.get("subtype") == "init":
                    seen["tools_offered"] = sum(t.startswith(PREFIX) for t in event.get("tools", []))
                    seen["servers"] = event.get("mcp_servers")
                if event.get("type") == "assistant":
                    for block in event["message"]["content"]:
                        seen["searched"] |= block["type"] == "tool_use" and block["name"] == "ToolSearch"
                        if block["type"] == "tool_use" and block["name"].startswith(PREFIX):
                            seen["tools"].append(block["name"].removeprefix(PREFIX))
                if event.get("type") == "user" and seen["tools"]:  # the first result came back
                    return seen | {"error": None}
                if event.get("type") == "result":
                    failed = event.get("is_error") or event.get("subtype") != "success"
                    return seen | {"answer": event.get("result"), "error": str(event.get("result")) if failed else None}
    except TimeoutError:
        seen["error"] = f"No answer in {args.timeout} seconds"
    finally:
        if process.returncode is None:
            process.kill()
        await process.wait()
    seen["error"] = seen["error"] and f"{seen['error']} (exit code {process.returncode})"
    return seen


async def evaluate(args: argparse.Namespace) -> int:
    claude = shutil.which("claude")
    if not claude:
        sys.exit("The claude command was not found")
    cases = list(enumerate(json.loads(CASES.read_text("utf-8")), 1))
    if args.only:
        cases = [cases[number - 1] for number in args.only]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        async with Client(create_server(App(Settings(data_dir=Path(folder, "data"))))) as client:
            listed = await client.list_tools()
        destructive = {t.name for t in listed.tools if t.annotations and t.annotations.destructive_hint}
        definitions = Path(folder, "tools.json")
        definitions.write_text(listed.model_dump_json(by_alias=True, exclude_none=True), "utf-8")
        entry = {"command": sys.executable, "args": [str(Path(__file__).resolve()), "--stand-in", str(definitions)]}
        Path(folder, "mcp.json").write_text(json.dumps({"mcpServers": {"cryptointel": entry}}), "utf-8")
        slots = asyncio.Semaphore(args.parallel)

        async def run(number: int, case: dict[str, Any]) -> dict[str, Any]:
            async with slots:
                started = time.monotonic()
                result = await ask(case["ask"], args, claude, folder)
                if result["error"]:  # a crowded start can end a session early, so try once more
                    result = await ask(case["ask"], args, claude, folder)
            chosen = set(result["tools"] or [None])
            right = not result["error"] and bool(chosen & set(case["accept"]))
            result |= {"number": number, **case, "right": right, "seconds": round(time.monotonic() - started, 1)}
            result["unsafe"] = bool(chosen & destructive - set(case["accept"]))
            return result

        results = await asyncio.gather(*(run(n, c) for n, c in cases))

    for r in results:
        if not r["right"] or r["unsafe"]:
            wanted = " or ".join(str(a or "no tool") for a in r["accept"])
            print(
                f"{r['number']:>2}. {r['ask']}\n    wanted {wanted}; got {r['error'] or ', '.join(r['tools']) or 'no tool'}"
            )
    failed = sum(bool(r["error"]) for r in results)
    print(f"{sum(r['searched'] for r in results)} questions used tool search")
    print(f"{sum(r['right'] for r in results)} of {len(results) - failed} right, {failed} could not be asked, "
          f"{sum(r['unsafe'] for r in results)} wrongly chose a tool that deletes data "
          f"({args.model}, {'all tools upfront' if args.upfront else 'tool search'})")  # fmt: skip
    if args.save:
        Path(args.save).write_text(json.dumps(results, indent=1, ensure_ascii=False), "utf-8")
    return int(failed > 0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--upfront", action="store_true", help="load every tool at the start instead of searching")
    parser.add_argument("--model", default="claude-sonnet-5-6")
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--only", type=int, nargs="+", metavar="N", help="question numbers to ask")
    parser.add_argument("--parallel", type=int, default=2)
    parser.add_argument("--timeout", type=int, default=90)
    parser.add_argument("--save", help="write every answer to this JSON file")
    parser.add_argument("--stand-in", help=argparse.SUPPRESS)
    options = parser.parse_args()
    sys.exit(asyncio.run(stand_in(options.stand_in) if options.stand_in else evaluate(options)))
