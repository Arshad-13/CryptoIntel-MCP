"""Settings, read from CRYPTOINTEL_* environment variables or a .env file in the data folder."""

import logging
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Literal

from platformdirs import user_data_path
from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

log = logging.getLogger(__name__)
LEGACY_DATA_DIR = user_data_path("cryptointel", appauthor=False)
# Windows gives Store apps, including Claude Desktop, a private copy of AppData. A dashboard started from a terminal
# would then open a different, empty account, so on Windows the data lives directly in the home folder.
DEFAULT_DATA_DIR = Path.home() / ".cryptointel" if sys.platform == "win32" else LEGACY_DATA_DIR
Venue = Literal["binance", "kraken", "coinbase"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CRYPTOINTEL_",
        env_file=(LEGACY_DATA_DIR / ".env", DEFAULT_DATA_DIR / ".env"),
        extra="ignore",
        populate_by_name=True,
    )

    # Never the launch folder: Claude Desktop may start the server in a protected directory
    data_dir: Path = DEFAULT_DATA_DIR
    venues: list[Venue] = ["binance", "kraken", "coinbase"]
    default_quote: str = "USDT"

    coingecko_api_key: SecretStr | None = Field(
        None, validation_alias=AliasChoices("CRYPTOINTEL_COINGECKO_API_KEY", "CRYPTO_API_KEY")
    )
    etherscan_api_key: SecretStr | None = Field(
        None, validation_alias=AliasChoices("CRYPTOINTEL_ETHERSCAN_API_KEY", "ETHERSCAN_API_KEY")
    )

    # Paper account
    starting_cash: float = Field(100_000, gt=0)
    fee_bps: float = Field(10, ge=0, le=1_000)
    max_order_usd: float = Field(25_000, gt=0)
    max_asset_fraction: float = Field(0.25, gt=0, le=1)
    max_daily_loss_fraction: float = Field(0.05, gt=0, le=1)
    max_quote_age_seconds: float = Field(10, gt=0)

    # Alerts
    alert_interval_seconds: float = Field(30, ge=5)
    alert_webhook_url: SecretStr | None = None
    ntfy_topic: SecretStr | None = None  # anyone who knows the topic can read it, so it works like a password
    ntfy_server: str = "https://ntfy.sh"
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: SecretStr | None = None

    # Off until the model clearly beats the heuristic on current data; see docs/MODEL.md
    enable_deeplob: bool = False

    @property
    def database_path(self) -> Path:
        return self.data_dir / "cryptointel.db"


def adopt_legacy_data(settings: Settings) -> None:
    """Copy, once, the account that version 2.0.0 kept in AppData. The original is left in place."""
    old, new = LEGACY_DATA_DIR / settings.database_path.name, settings.database_path
    if settings.data_dir != DEFAULT_DATA_DIR or DEFAULT_DATA_DIR == LEGACY_DATA_DIR or not old.exists():
        return
    new.parent.mkdir(parents=True, exist_ok=True)
    marker = new.parent / ".adopted-2.0"
    try:
        marker.touch(exist_ok=False)  # also keeps two servers from copying at the same time
    except FileExistsError:
        return
    try:
        # A dashboard may already have created an empty account here, but one that has been used must stay
        with closing(sqlite3.connect(new, timeout=5)) as target:
            if not _is_used(target):
                with closing(sqlite3.connect(old, timeout=5)) as source:
                    source.backup(target)  # includes changes a running server has not checkpointed yet
    except sqlite3.Error:
        marker.unlink()
        log.exception("The account in %s could not be copied", old)


def _is_used(db: sqlite3.Connection) -> bool:
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    return any(db.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone() for t in ("orders", "alert_rules") if t in tables)
