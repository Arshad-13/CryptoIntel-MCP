"""Settings, read from CRYPTOINTEL_* environment variables or a .env file in the data folder."""

from pathlib import Path
from typing import Literal

from platformdirs import user_data_path
from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_DATA_DIR = user_data_path("cryptointel", appauthor=False)
Venue = Literal["binance", "kraken", "coinbase"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CRYPTOINTEL_", env_file=DEFAULT_DATA_DIR / ".env", extra="ignore", populate_by_name=True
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

    # Off until the model clearly beats the heuristic on current data; see docs/MODEL.md
    enable_deeplob: bool = False

    @property
    def database_path(self) -> Path:
        return self.data_dir / "cryptointel.db"
