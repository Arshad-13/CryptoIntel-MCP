"""Call every external API once and report which ones no longer answer as expected."""

import asyncio
import sys

from cryptointel.config import Settings
from cryptointel.errors import CryptoIntelError
from cryptointel.providers.exchanges import MarketData
from cryptointel.providers.http import Http
from cryptointel.providers.reference import Reference
from cryptointel.symbols import Pair


async def main() -> int:
    settings, http, pair = Settings(), Http(), Pair("ETH", "USD")
    market, ref = MarketData(http, settings.venues), Reference(http, settings)
    checks = {"coingecko coin": ref.coin("ETH"), "coingecko overview": ref.overview(), "fear and greed": ref.sentiment(),
              "defillama": ref.defi(), "defillama protocol": ref.protocol("aave"), "etherscan": ref.gas()}  # fmt: skip
    for venue in settings.venues:
        listed = Pair("ETH", "USDT") if venue == "binance" else pair
        checks |= {f"{venue} ticker": market.ticker(listed, venue), f"{venue} book": market.book(listed, 20, venue),
                   f"{venue} candles": market.candles(listed, "1h", 100, venue)}  # fmt: skip
    if "binance" in settings.venues:
        checks["binance futures"] = ref.derivatives(pair)
    results = await asyncio.gather(*checks.values(), return_exceptions=True)
    await http.close()
    failed = 0
    for name, result in zip(checks, results, strict=True):
        bad = isinstance(result, BaseException)
        failed += bad
        detail = result if isinstance(result, CryptoIntelError) else repr(result)
        print(f"{'FAIL' if bad else 'ok  '} {name}{f': {detail}' if bad else ''}")
    return failed


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
