"""Read trade exports from Binance, Kraken and Coinbase, or a simple template. Files are data; nothing in them runs."""

import csv
import io
import re
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal

from ..errors import InvalidInput

MAX_BYTES = 20_000_000
MAX_PREAMBLE = 20
MAX_PROBLEMS = 10  # bad lines named in one message
TEMPLATE = "time,pair,side,quantity,price,fee,fee_asset"
EXAMPLE = "2026-01-31 14:05:00,BTC/USDT,buy,0.01,43000,0.43,USDT"
# Longest first, so that BTCFDUSD is not read as BTCFD/USD
QUOTES = sorted(
    "USDT USDC FDUSD TUSD BUSD USDP DAI USD EUR GBP AUD CAD CHF JPY TRY BRL BTC XBT ETH BNB SOL".split(), key=len, reverse=True
)  # fmt: skip
KRAKEN_NAMES = {
    "XBT": "BTC", "XXBT": "BTC", "XDG": "DOGE", "XXDG": "DOGE", "XETH": "ETH", "XETC": "ETC", "XLTC": "LTC", "XXRP": "XRP",
    "XXLM": "XLM", "XXMR": "XMR", "XZEC": "ZEC", "XREP": "REP", "XMLN": "MLN",
}  # fmt: skip
TICKER = re.compile(r"[A-Z0-9]{1,20}")
CONVERTED = re.compile(r"Converted ([\d.,]+) ([A-Z0-9]+) to ([\d.,]+) ([A-Z0-9]+)", re.IGNORECASE)


@dataclass(frozen=True)
class ImportedTrade:
    time: datetime
    base: str
    quote: str
    side: Literal["buy", "sell"]
    quantity: Decimal
    price: Decimal
    fee: Decimal
    fee_asset: str


@dataclass
class ParsedFile:
    format: str
    trades: list[ImportedTrade] = field(default_factory=list)
    skipped: Counter[str] = field(default_factory=Counter)


class _Skip(Exception):
    """A row that is valid but is not a spot trade."""


def _number(text: str | None) -> Decimal:
    cleaned = re.sub(r"[^\d.\-eE]", "", text or "") or "0"
    try:
        value = abs(Decimal(cleaned))
    except InvalidOperation:
        raise ValueError("a number could not be read") from None
    if not value.is_finite():
        raise ValueError("a number could not be read")
    return value


def _time(text: str) -> datetime:
    text = text.strip().removesuffix("UTC").strip()
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        raise ValueError("a time could not be read; use a form like 2026-01-31 14:05:00") from None
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


def _asset(text: str) -> str:
    name = text.strip().upper()
    if not TICKER.fullmatch(name):
        raise ValueError("an asset name could not be read")
    return name


def _side(text: str) -> Literal["buy", "sell"]:
    side = text.strip().lower()
    if side == "buy":
        return "buy"
    if side == "sell":
        return "sell"
    raise ValueError("the side must be buy or sell")


def split_pair(text: str) -> tuple[str, str]:
    name = text.strip().upper()
    if len(parts := re.split(r"[/\-_]", name)) == 2:
        return _asset(parts[0]), _asset(parts[1])
    for quote in QUOTES:
        if name.endswith(quote) and len(name) > len(quote):
            return _asset(name.removesuffix(quote)), quote
    raise ValueError("a trading pair could not be read; use a form like BTC/USDT")


def _with_asset(text: str) -> tuple[Decimal, str]:
    """0.00001BNB -> 0.00001, BNB"""
    match = re.fullmatch(r"([\d.,]+)\s*([A-Z0-9]*[A-Z][A-Z0-9]*)", text.strip().upper())
    if not match:
        raise ValueError("an amount could not be read")
    return _number(match[1]), match[2]


def _binance(row: dict[str, str]) -> ImportedTrade:
    if "Market" in row:
        base, quote = split_pair(row["Market"])
        fee, fee_asset = _number(row["Fee"]), _asset(row["Fee Coin"])
        side, quantity = _side(row["Type"]), _number(row["Amount"])
    else:
        base, quote = split_pair(row["Pair"])
        side, executed = _side(row["Side"]), row["Executed"].strip().upper()
        if not executed.endswith(base):  # the pair settles where the number ends for coins such as 1INCH
            raise ValueError("the executed amount does not match the pair")
        quantity = _number(executed.removesuffix(base))
        fee, fee_asset = _with_asset(row["Fee"])
    return ImportedTrade(_time(row["Date(UTC)"]), base, quote, side, quantity, _number(row["Price"]), fee, fee_asset)


def _kraken(row: dict[str, str]) -> ImportedTrade:
    if _number(row.get("margin")):
        raise _Skip("margin trade")
    name = row["pair"].strip().upper()
    if "/" not in name and len(name) == 8 and name[0] in "XZ" and name[4] in "XZ":  # XXBTZUSD
        base, quote = name[:4], name[5:] if name[4] == "Z" else name[4:]
    else:
        base, quote = split_pair(name)
    base, quote = KRAKEN_NAMES.get(base, base), KRAKEN_NAMES.get(quote, quote)
    return ImportedTrade(_time(row["time"]), base, quote, _side(row["type"]), _number(row["vol"]), _number(row["price"]),
                         _number(row["fee"]), quote)  # fmt: skip


def _coinbase(row: dict[str, str]) -> ImportedTrade:
    kind, asset, quantity = row["Transaction Type"].strip(), _asset(row["Asset"]), _number(row["Quantity Transacted"])
    currency = _asset(row.get("Price Currency") or row.get("Spot Price Currency") or "")
    fee = _number(row.get("Fees and/or Spread") or row.get("Fees"))
    if kind == "Convert":
        match = CONVERTED.search(row.get("Notes") or "")
        if not match:
            raise _Skip("Convert without details")
        sold, received = _number(match[1]), _number(match[3])
        return ImportedTrade(_time(row["Timestamp"]), _asset(match[4]), _asset(match[2]), "buy", received, sold / received, fee, currency)  # fmt: skip
    side = {"Buy": "buy", "Sell": "sell", "Advanced Trade Buy": "buy", "Advanced Trade Sell": "sell",
            "Advance Trade Buy": "buy", "Advance Trade Sell": "sell"}.get(kind)  # fmt: skip
    if side is None:
        raise _Skip(kind[:40] if kind.replace(" ", "").isalnum() else "other")
    # The listed price is rounded, so the exact one comes from the subtotal, which excludes fees
    return ImportedTrade(_time(row["Timestamp"]), asset, currency, _side(side), quantity, _number(row["Subtotal"]) / quantity,
                         fee, currency)  # fmt: skip


def _template(row: dict[str, str]) -> ImportedTrade:
    base, quote = split_pair(row["pair"])
    fee_asset = _asset(row["fee_asset"]) if (row.get("fee_asset") or "").strip() else quote
    return ImportedTrade(_time(row["time"]), base, quote, _side(row["side"]), _number(row["quantity"]), _number(row["price"]),
                         _number(row.get("fee")), fee_asset)  # fmt: skip


FORMATS: list[tuple[str, set[str], Callable[[dict[str, str]], ImportedTrade]]] = [
    ("Binance", {"Date(UTC)", "Pair", "Side", "Price", "Executed", "Amount", "Fee"}, _binance),
    ("Binance", {"Date(UTC)", "Market", "Type", "Price", "Amount", "Fee", "Fee Coin"}, _binance),
    ("Kraken", {"txid", "pair", "time", "type", "price", "cost", "fee", "vol", "margin"}, _kraken),
    ("Coinbase", {"Timestamp", "Transaction Type", "Asset", "Quantity Transacted", "Subtotal"}, _coinbase),
    ("Generic CSV", {"time", "pair", "side", "quantity", "price"}, _template),
]


def read_file(path_text: str) -> str:
    """Only local .csv files: a network path could send Windows credentials to whoever runs that server."""
    text = path_text.strip().strip('"')
    if text.startswith(("\\\\", "//")):
        raise InvalidInput("Network paths are not supported. Copy the file to this computer first.")
    path = Path(text).expanduser()
    if path.suffix.lower() != ".csv":
        raise InvalidInput("Only .csv files can be imported.")
    if not path.is_file():
        raise InvalidInput(
            "There is no file at that path. Give the full path, for example C:\\Users\\you\\Downloads\\trades.csv on Windows, "
            "/Users/you/Downloads/trades.csv on macOS or /home/you/Downloads/trades.csv on Linux."
        )
    if path.stat().st_size > MAX_BYTES:
        raise InvalidInput(f"The file is larger than {MAX_BYTES // 1_000_000} MB. Export a shorter period.")
    try:
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        raise InvalidInput("The file could not be read as UTF-8 text.") from None


def _rows(text: str) -> Iterator[tuple[int, list[str]]]:
    reader = csv.reader(io.StringIO(text))
    try:
        for row in reader:
            yield reader.line_num, [c.strip() for c in row]
    except csv.Error:
        raise InvalidInput("The file is not a valid CSV file.") from None


def parse(text: str) -> ParsedFile:
    rows = _rows(text)
    for index, (_, header) in enumerate(rows):  # Coinbase puts a few lines above the header
        found = next((f for f in FORMATS if f[1] <= set(header)), None)
        if found or index >= MAX_PREAMBLE:
            break
    else:
        found = None
    if found is None:
        # The contents are not repeated here: the path may have pointed at something that is not a trade export
        raise InvalidInput(
            "This is not a trade export I recognise. Supported: Binance spot trade history, Kraken trades and Coinbase "
            f"transactions. For anything else, make a CSV with this header: {TEMPLATE} (example row: {EXAMPLE})."
        )
    result, convert, problems = ParsedFile(found[0]), found[2], []
    for line, cells in rows:
        if not any(cells):
            continue
        try:
            trade = convert({**dict.fromkeys(header, ""), **dict(zip(header, cells, strict=False))})
            if trade.quantity <= 0 or trade.price <= 0 or trade.base == trade.quote:
                raise ValueError("quantity and price must be above zero")
        except _Skip as exc:
            result.skipped[str(exc)] += 1
        except (ValueError, ArithmeticError) as exc:
            problems.append(f"Line {line}: {exc or 'the row could not be read'}.")
        else:
            result.trades.append(trade)
    if problems:
        # Importing the rest would give wrong totals without anyone noticing
        more = f" {len(problems) - MAX_PROBLEMS} more lines have problems." if len(problems) > MAX_PROBLEMS else ""
        raise InvalidInput(f"{' '.join(problems[:MAX_PROBLEMS])}{more} Nothing was imported.")
    return result
