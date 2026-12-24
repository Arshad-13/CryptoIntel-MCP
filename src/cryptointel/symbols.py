"""Turn whatever the user typed (BTC, bitcoin, btc-usd, ETHUSDT) into one canonical pair."""

import re
from dataclasses import dataclass

from .errors import InvalidInput

# name / CoinGecko ID -> ticker. Several names may share a ticker; the first one is its CoinGecko ID.
_COINS = {
    "BTC": ["bitcoin"], "ETH": ["ethereum", "ether"], "BNB": ["binancecoin"], "SOL": ["solana"],
    "XRP": ["ripple"], "DOGE": ["dogecoin"], "ADA": ["cardano"], "TRX": ["tron"],
    "AVAX": ["avalanche-2", "avalanche"], "LINK": ["chainlink"], "DOT": ["polkadot"],
    "LTC": ["litecoin"], "BCH": ["bitcoin-cash"], "SHIB": ["shiba-inu"], "UNI": ["uniswap"],
    "ATOM": ["cosmos"], "XLM": ["stellar"], "NEAR": ["near"], "APT": ["aptos"], "ARB": ["arbitrum"],
    "OP": ["optimism"], "FIL": ["filecoin"], "AAVE": ["aave"], "SUI": ["sui"], "TON": ["the-open-network"],
    "HBAR": ["hedera-hashgraph", "hedera"], "ETC": ["ethereum-classic"], "PEPE": ["pepe"],
    "USDT": ["tether"], "USDC": ["usd-coin"], "DAI": ["dai"],
}  # fmt: skip
_BY_NAME = {name: ticker for ticker, names in _COINS.items() for name in names}

STABLECOINS = frozenset({"USDT", "USDC", "DAI", "FDUSD", "TUSD", "USDE", "PYUSD"})
_QUOTES = ("FDUSD", "USDT", "USDC", "TUSD", "USD", "EUR", "GBP", "BTC", "ETH")
_TICKER = re.compile(r"[A-Z0-9]{1,15}")


@dataclass(frozen=True, slots=True)
class Pair:
    base: str
    quote: str

    def __str__(self) -> str:
        return f"{self.base}/{self.quote}"


def _ticker(text: str) -> str:
    ticker = _BY_NAME.get(text.lower(), text.upper())
    if not _TICKER.fullmatch(ticker):
        raise InvalidInput(f"'{text}' is not a valid asset. Use a ticker like BTC or a pair like BTC/USDT.")
    return ticker


def parse_pair(text: str, default_quote: str = "USDT") -> Pair:
    """Parse a user-supplied symbol. A bare asset gets `default_quote`."""
    text = text.strip()
    if text.lower() in _BY_NAME:  # before splitting, because names such as 'bitcoin-cash' contain '-'
        base, quote = _BY_NAME[text.lower()], default_quote
    elif parts := re.split(r"[/\-_:]", text):
        if len(parts) == 2:
            base, quote = _ticker(parts[0]), _ticker(parts[1])
        elif len(parts) == 1:
            base, quote = _split_joined(_ticker(text), default_quote)
        else:
            raise InvalidInput(f"'{text}' is not a valid pair. Use a form like BTC/USDT.")
    if base == quote:
        raise InvalidInput(f"'{text}' has the same base and quote asset.")
    return Pair(base, quote)


def _split_joined(ticker: str, default_quote: str) -> tuple[str, str]:
    """BTCUSDT -> BTC, USDT. A known ticker is never split, and a base needs two or more characters."""
    if ticker not in _COINS and ticker not in STABLECOINS:
        for quote in _QUOTES:
            if ticker.endswith(quote) and len(ticker) - len(quote) >= 2:
                # Only fiat-like quotes are unambiguous for unknown bases (WBTC is an asset, not W/BTC)
                if quote not in ("BTC", "ETH") or ticker[: -len(quote)] in _COINS:
                    return ticker[: -len(quote)], quote
    return ticker, default_quote


def coingecko_id(text: str) -> str:
    """BTC or bitcoin -> bitcoin. Unknown text is passed through as a CoinGecko ID."""
    text = text.strip()
    names = _COINS.get(text.upper())
    return names[0] if names else text.lower()
