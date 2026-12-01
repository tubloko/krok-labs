from datetime import date
from decimal import Decimal
from pathlib import Path
from tomllib import loads as parse_toml
from typing import Final, Self

from pydantic import BaseModel, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LOOPBACK_HOST: Final = "127.0.0.1"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="KROK_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://krok:krok@localhost:5432/krok"
    data_dir: Path = Path("data")
    artifacts_dir: Path = Path("artifacts")
    market_config_path: Path = Path("apps/engine/config/market.toml")
    risk_config_path: Path = Path("apps/engine/config/risk.toml")
    # Live trading credentials (domain rule 12): env only, and the key must be created
    # WITHOUT withdrawal rights. Testnet ships on so that nobody trades mainnet by accident;
    # mainnet needs an explicit KROK_BINANCE_TESTNET=false.
    binance_api_key: SecretStr | None = None
    binance_api_secret: SecretStr | None = None
    binance_testnet: bool = True
    # Falls back to the SDK's own ANTHROPIC_API_KEY when unset.
    anthropic_api_key: SecretStr | None = None
    ai_monthly_budget_usd: Decimal = Decimal("30")
    # Starting cash of each strategy's paper account, fixed when the scanner first opens it
    # (later changes do not touch existing accounts). Set it to the
    # cash you would give a live account, so paper quantities match live ones.
    paper_equity_usdt: Decimal = Decimal("200")
    # The engine API has no auth of its own; the web app is its only client. It binds to
    # loopback by default. 0.0.0.0 is safe ONLY inside a container on a compose network
    # that publishes no port for it (deploy/docker-compose.prod.yml); never expose this port.
    engine_api_host: str = LOOPBACK_HOST
    engine_api_port: int = Field(default=8777, ge=1, le=65535)
    # Empty means derived from the port; the web app reads the same URL from its own env.
    engine_api_base_url: str = ""
    # Telegram notifications (engine.notify.telegram) need both the bot token and the chat
    # id; either one unset keeps them disabled, the default everywhere but the VPS.
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None
    # The web app's public origin the notifications link to, e.g. https://203-0-113-7.sslip.io;
    # unset sends them without links.
    public_url: str | None = None
    # Written by deploy/deploy.sh and baked into the engine image (engine.release); absent
    # on development machines, where /v1/health then reports no release.
    release_file: Path = Path("RELEASE")

    @model_validator(mode="after")
    def derive_engine_api_base_url(self) -> Self:
        if not self.engine_api_base_url:
            self.engine_api_base_url = f"http://{LOOPBACK_HOST}:{self.engine_api_port}"
        return self


class MarketConfig(BaseModel):
    symbols: list[str]
    aggregated_timeframes: list[str]
    final_test_cutoff: date
    train_end: date

    @model_validator(mode="after")
    def split_dates_are_month_starts_in_order(self) -> Self:
        if self.final_test_cutoff.day != 1:
            raise ValueError("final_test.cutoff must be the first day of a month")
        if self.train_end.day != 1:
            raise ValueError("splits.train_end must be the first day of a month")
        if self.train_end >= self.final_test_cutoff:
            raise ValueError("splits.train_end must be strictly before final_test.cutoff")
        return self

    @classmethod
    def load(cls, path: Path) -> "MarketConfig":
        raw = parse_toml(path.read_text())
        return cls(
            symbols=raw["universe"]["symbols"],
            aggregated_timeframes=raw["timeframes"]["aggregated"],
            final_test_cutoff=raw["final_test"]["cutoff"],
            train_end=raw["splits"]["train_end"],
        )
