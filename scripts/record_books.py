"""
Record live BTC/USDT order books for scripts/evaluate_deeplob.py.

Usage: python scripts/record_books.py MINUTES OUTPUT.jsonl
"""

import asyncio
import json
import sys
import time

import websockets

URL = "wss://stream.binance.com:9443/ws/btcusdt@depth10@100ms"


async def main(minutes: float, path: str) -> None:
    end = time.time() + minutes * 60
    with open(path, "x") as out:  # noqa: ASYNC230 - never overwrite an earlier recording
        while time.time() < end:
            try:
                async with websockets.connect(URL) as socket:
                    while time.time() < end:
                        d = json.loads(await asyncio.wait_for(socket.recv(), 30))
                        out.write(json.dumps([round(time.time(), 3), d["lastUpdateId"], d["bids"], d["asks"]]) + "\n")
            except (OSError, TimeoutError, websockets.WebSocketException) as exc:
                print(f"Reconnecting after {type(exc).__name__}", file=sys.stderr)
                await asyncio.sleep(2)


if __name__ == "__main__":
    asyncio.run(main(float(sys.argv[1]), sys.argv[2]))
