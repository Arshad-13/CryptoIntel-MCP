"""Test the buy/sell checklist that versions 2.0 and 2.1 used, on hourly history of ten coins.

python scripts/validate_checklist.py fetch DIR      about 60 MB, one minute
python scripts/validate_checklist.py evaluate DIR

Decided beforehand: the main test is the move over 4 hours after a buy or sell view, entered at the next hour's open,
minus that coin's average move. Useful means more than the 24 bps a round trip costs. Intervals resample whole weeks of
all coins together, because hours overlap and coins move together. The order book (5% of the score) has no history.
"""

import asyncio
import csv
import io
import json
import ssl
import sys
import zipfile
from pathlib import Path

import httpx
import numpy as np
import truststore

from cryptointel.analytics import indicators as ind

COINS = "BTC ETH SOL XRP BNB DOGE ADA AVAX LINK LTC".split()
WEIGHTS = {"trend": 0.35, "momentum": 0.25, "stretch": 0.15, "funding": 0.1, "sentiment": 0.1}
HORIZONS = [1, 4, 12, 24, 72, 168]
HOUR = 3_600_000
MONTHS = [f"{y}-{m:02d}" for y in range(2020, 2027) for m in range(1, 13) if (y, m) < (2026, 12)]


async def fetch(folder: Path) -> None:
    gate = asyncio.Semaphore(12)
    async with httpx.AsyncClient(verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT), timeout=30) as client:

        async def month(coin: str, name: str) -> list:
            url = f"https://data.binance.vision/data/spot/monthly/klines/{coin}USDT/1h/{coin}USDT-1h-{name}.zip"
            async with gate:
                reply = await client.get(url)
            if reply.status_code == 404:  # not listed yet
                return []
            archive = zipfile.ZipFile(io.BytesIO(reply.raise_for_status().content))
            rows = []
            for r in csv.reader(io.TextIOWrapper(archive.open(archive.namelist()[0]))):
                if r[0].isdigit():
                    t = int(r[0])
                    rows.append([t // 1000 if t > 10**14 else t, *map(float, r[1:6])])  # microseconds since 2025
            return rows

        async def one(coin: str) -> None:
            parts = await asyncio.gather(*(month(coin, m) for m in MONTHS))
            (folder / f"{coin}.json").write_text(json.dumps(sorted(sum(parts, []))))
            rates, start = [], 1_577_836_800_000
            while True:
                url = "https://fapi.binance.com/fapi/v1/fundingRate"
                reply = await client.get(url, params={"symbol": f"{coin}USDT", "startTime": start, "limit": 1000})
                page = reply.raise_for_status().json()
                rates += [[r["fundingTime"], float(r["fundingRate"])] for r in page]
                if len(page) < 1000:
                    break
                start = page[-1]["fundingTime"] + 1
                await asyncio.sleep(0.7)
            (folder / f"{coin}_funding.json").write_text(json.dumps(rates))

        await asyncio.gather(*map(one, COINS))
        mood = (await client.get("https://api.alternative.me/fng/", params={"limit": 0})).raise_for_status().json()
        rows = sorted([int(r["timestamp"]) * 1000, int(r["value"])] for r in mood["data"])
        (folder / "sentiment.json").write_text(json.dumps(rows))


def factors(folder: Path, coin: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    t, opened, high, low, close = np.array(json.loads((folder / f"{coin}.json").read_text()))[:, :5].T
    atr, rsi, now = ind.atr(high, low, close), ind.rsi(close), t + HOUR
    paid_at, rate = np.array(json.loads((folder / f"{coin}_funding.json").read_text())).T
    total, k = np.concatenate([[0], np.cumsum(rate * 100)]), np.searchsorted(paid_at, now, side="right")
    average = np.where(k >= 21, (total[k] - total[np.maximum(k - 21, 0)]) / 21, np.nan)
    day, mood = np.array(json.loads((folder / "sentiment.json").read_text())).T
    fear = mood[np.searchsorted(day, now, side="right") - 1]
    scores = np.array([
        np.clip((ind.ema(close, 20) - ind.ema(close, 50)) / atr, -1, 1),
        np.clip(ind.macd_histogram(close) / atr * 4, -1, 1),
        np.where(abs(rsi - 50) > 20, np.clip((50 - rsi) / 20, -1, 1), 0),
        np.where(np.isnan(average), np.nan, np.where(abs(average) > 0.02, np.clip(-average / 0.05, -1, 1), 0)),
        np.where((fear < 25) | (fear > 75), np.clip((50 - fear) / 50, -1, 1), 0),
    ])  # fmt: skip
    moves = np.full((len(HORIZONS), len(t)), np.nan)
    for j, h in enumerate(HORIZONS):
        moves[j, : len(t) - 1 - h] = (opened[1 + h :] / opened[1:-h] - 1) * 1e4
    return t[300:], scores[:, 300:], moves[:, 300:]


def evaluate(folder: Path) -> None:
    times, scores, moves = [], [], []
    for coin in COINS:
        t, x, m = factors(folder, coin)
        times.append(t), scores.append(x), moves.append(m - np.nanmean(m, axis=1, keepdims=True))
    t, x, m = np.concatenate(times), np.hstack(scores), np.hstack(moves)
    weight = np.array(list(WEIGHTS.values()))[:, None] * ~np.isnan(x)
    total = (np.nan_to_num(x) * weight).sum(0) / weight.sum(0)
    side = np.where(total >= 0.35, 1, np.where(total <= -0.35, -1, 0))
    week = ((t - t.min()) // (7 * 24 * HOUR)).astype(int)
    count = week.max() + 1
    draws = np.random.default_rng(0).integers(count, size=(2000, count))

    def edge(value: np.ndarray, use: np.ndarray) -> str:
        use = use & ~np.isnan(value)
        sums, sizes = np.bincount(week[use], value[use], count), np.bincount(week[use], minlength=count)
        low, high = np.percentile(sums[draws].sum(1) / np.maximum(sizes[draws].sum(1), 1), [2.5, 97.5])
        return f"{value[use].mean():+8.1f} [{low:+8.1f}, {high:+8.1f}]"

    print(f"{(side != 0).sum():,} buy or sell views in {count} weeks. Edge in bps, with 95% interval:")
    for j, h in enumerate(HORIZONS):
        print(f"  {h:4} h {edge(side * m[j], side != 0)}")
    year = t.astype("datetime64[ms]").astype("datetime64[Y]").astype(int) + 1970
    print("4 h edge by year:", {int(y): round(float(np.nanmean((side * m[1])[(year == y) & (side != 0)])), 1)
                                for y in np.unique(year)})  # fmt: skip
    print("Each factor alone, 168 h:")
    for i, name in enumerate(WEIGHTS):
        s = np.nan_to_num(x[i])
        print(f"  {name:10}{edge(np.sign(s) * m[-1], s != 0)}")


if __name__ == "__main__":
    target = Path(sys.argv[2])
    if sys.argv[1] == "fetch":
        asyncio.run(fetch(target))
    else:
        evaluate(target)
