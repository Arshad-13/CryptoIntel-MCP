"""Test the slow trend rule as fixed in docs/research/trend-protocol.md.

python scripts/validate_trend.py fetch DIR      download daily candles
python scripts/validate_trend.py evaluate DIR   run the test
python scripts/validate_trend.py selftest       check the method on made-up prices
"""

import asyncio
import json
import re
import ssl
import sys
from pathlib import Path

import httpx
import numpy as np
import truststore

DAY = 86_400_000
SEEN = {f"{c}USDT" for c in "BTC ETH SOL XRP BNB DOGE ADA AVAX LINK LTC".split()}
NOT_COINS = set(
    "USDC BUSD TUSD PAX USDP USDS USDSB DAI SUSD UST USTC FDUSD USD1 USDE BFUSD XUSD RLUSD AEUR EURI EUR GBP AUD TRY "
    "BRL RUB UAH NGN ZAR BKRW BIDR IDRT BVND PAXG XAUT USDD GUSD USDQ U".split()
)
MA, TOP, COST = 50, 30, 0.0012


async def fetch(folder: Path) -> None:
    async with httpx.AsyncClient(verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT), timeout=30) as client:
        names, marker = [], ""
        while True:
            page = (
                await client.get(
                    "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision",
                    params={"delimiter": "/", "prefix": "data/spot/monthly/klines/", "marker": marker},
                )
            ).text
            names += re.findall(r"<Prefix>data/spot/monthly/klines/([^/<]+)/</Prefix>", page)
            following = re.search(r"<NextMarker>([^<]+)</NextMarker>", page)
            if not following:
                break
            marker = following.group(1)
        pairs = sorted(
            n for n in set(names)
            if n.endswith("USDT") and n[:-4] not in NOT_COINS and not re.search(r"(UP|DOWN|BULL|BEAR)USDT$", n)
            or n in ("JUPUSDT", "SYRUPUSDT")
        )  # fmt: skip
        gate, empty, failed = asyncio.Semaphore(8), [], []

        async def one(pair: str) -> tuple[str, list]:
            rows: list = []
            start = 0
            while True:
                async with gate:
                    for attempt in range(4):
                        try:
                            reply = await client.get(
                                "https://api.binance.com/api/v3/klines",
                                params={"symbol": pair, "interval": "1d", "startTime": start, "limit": 1000},
                            )
                            if reply.status_code == 400:
                                empty.append(pair)
                                return pair, rows
                            reply.raise_for_status()
                            break
                        except httpx.HTTPError:
                            if attempt == 3:
                                failed.append(pair)
                                return pair, rows
                            await asyncio.sleep(2**attempt)
                    await asyncio.sleep(0.1)
                batch = reply.json()
                rows += [[int(r[0]), float(r[1]), float(r[4]), float(r[7])] for r in batch]
                if len(batch) < 1000:
                    return pair, rows
                start = batch[-1][0] + DAY

        data = dict(await asyncio.gather(*map(one, pairs)))
    (folder / "daily.json").write_text(json.dumps(data))
    last = max(r[-1][0] for r in data.values() if r)
    ended = sum(1 for r in data.values() if r and r[-1][0] < last - 7 * DAY)
    print(f"{len(pairs)} pairs, {ended} no longer trading, {len(empty)} unavailable {empty[:15]}, {len(failed)} failed")


def split(rows: list) -> list[np.ndarray]:
    a = np.array(rows, float)
    jump = a[1:, 1] / a[:-1, 2]
    cut = np.flatnonzero((np.diff(a[:, 0]) > 2 * DAY) | (jump > 5) | (jump < 0.2)) + 1
    return np.split(a, cut)


def build(data: dict[str, list], first: int, last: int) -> tuple[np.ndarray, ...]:
    """Per listing and day: return from open to next open, trend signal known before the open, universe membership."""
    listings = [s for rows in data.values() if rows for s in split(rows) if len(s) > 60]
    n = last - first + 1
    ret, signal, member = np.zeros((3, len(listings), n))
    volume = np.zeros((len(listings), n))
    for k, s in enumerate(listings):
        day = (s[:, 0] // DAY).astype(int) - first
        r = np.append(s[1:, 1], s[-1, 2]) / s[:, 1] - 1
        total = np.concatenate([[0], np.cumsum(s[:, 2])])
        above = np.zeros(len(s))
        above[MA:] = s[MA - 1 : -1, 2] > (total[MA:-1] - total[: -MA - 1]) / MA
        dollars = np.concatenate([[0], np.cumsum(s[:, 3])])
        past = np.zeros(len(s))
        past[60:] = dollars[60:-1] - dollars[30:-31]
        ok = (day >= 0) & (day < n)
        ret[k, day[ok]], signal[k, day[ok]], volume[k, day[ok]] = r[ok], above[ok], past[ok]
    months = np.array([str(np.datetime64(int(first + i), "D"))[:7] for i in range(n)])
    for month in np.unique(months):
        days = np.flatnonzero(months == month)
        top = np.argsort(-volume[:, days[0]])[:TOP]
        top = top[volume[top, days[0]] > 0]
        member[np.ix_(top, days)] = 1
    return ret, signal, member


def portfolio(ret: np.ndarray, held: np.ndarray, member: np.ndarray, cost: float) -> np.ndarray:
    size = np.maximum(member.sum(0), 1)
    turnover = np.abs(np.diff(held, axis=1, prepend=0)).sum(0)
    return ((held * ret).sum(0) - turnover * cost) / size


def summary(r: np.ndarray) -> tuple[float, float, float]:
    value = np.cumprod(1 + r)
    fall = float((1 - value / np.maximum.accumulate(value)).max())
    return float(value[-1] ** (365 / len(r)) - 1), float(r.mean() / r.std() * 365**0.5), fall


def test(name: str, data: dict[str, list], first: str, last: str) -> dict:
    a, b = (int(np.datetime64(x, "D").astype(int)) for x in (first, last))
    ret, signal, member = build(data, a, b)
    active = np.flatnonzero(member.sum(0) >= 5)
    ret, signal, member = (x[:, active[0] :] for x in (ret, signal, member))
    out: dict = {}
    for label, cost in (("base", COST), ("double", 2 * COST)):
        rule, hold = portfolio(ret, signal * member, member, cost), portfolio(ret, member, member, cost)
        exposure = float((signal * member).sum() / member.sum())
        gain = rule - exposure * hold
        out[label] = float(gain.mean() * 365)
        if label == "base":
            blocks = gain[: len(gain) // 28 * 28].reshape(-1, 28).mean(1)
            rng = np.random.default_rng(0)
            boot = blocks[rng.integers(len(blocks), size=(5000, len(blocks)))].mean(1) * 365
            low, high = np.percentile(boot, [2.5, 97.5])
            out |= {"low": low, "rule": summary(rule), "hold": summary(hold)}
            print(f"\n{name}: {len(gain)} days, {int((member.sum(1) > 0).sum())} listings, invested {exposure:.0%}")
            for who, s in (("rule", out["rule"]), ("hold", out["hold"])):
                print(f"  {who}: yearly {s[0]:+.1%}  Sharpe {s[1]:.2f}  max drawdown {s[2]:.0%}")
            print(f"  timing gain {out['base']:+.1%} a year [95% interval {low:+.1%} to {high:+.1%}]")
            days = np.array([str(np.datetime64(a + int(active[0]) + i, "D"))[:4] for i in range(len(gain))])
            print("  gain by year:", {str(y): f"{gain[days == y].sum():+.0%}" for y in np.unique(days)})
    print(f"  timing gain at double costs {out['double']:+.1%} a year")
    return out


def evaluate(data: dict[str, list]) -> None:
    a = test("Test A", {k: v for k, v in data.items() if k not in SEEN}, "2020-01-01", "2026-11-30")
    b = test("Test B", data, "2017-08-17", "2019-12-31")
    checks = {
        "1 interval above zero": a["low"] > 0,
        "2 better Sharpe and drawdown": a["rule"][1] > a["hold"][1] and a["rule"][2] < a["hold"][2],
        "3 positive at double costs": a["double"] > 0,
        "4 positive before 2020": b["base"] > 0,
    }
    print()
    for name, ok in checks.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    print("RESULT:", "PASS" if all(checks.values()) else "FAIL")


def selftest() -> None:
    """Made-up prices: no gain without trends (minus costs), a clear gain with them."""
    first = int(np.datetime64("2020-01-01", "D").astype(int))
    for label, strength in (("no trends", 0.0), ("strong trends", 0.02)):
        rng, data = np.random.default_rng(3), {}
        for c in range(40):
            drift = np.repeat(rng.choice([-1, 1], 25), 100) * strength
            close = 100 * np.exp(np.cumsum(drift + rng.normal(0, 0.04, 2500)))
            opened = np.append(100, close[:-1])
            data[f"X{c}"] = [[(first + i) * DAY, opened[i], close[i], 1e6 + c] for i in range(2500)]
        test(label, data, "2020-01-01", "2026-10-01")


if __name__ == "__main__":
    command = sys.argv[1]
    if command == "fetch":
        asyncio.run(fetch(Path(sys.argv[2])))
    elif command == "evaluate":
        evaluate(json.loads((Path(sys.argv[2]) / "daily.json").read_text()))
    else:
        selftest()
