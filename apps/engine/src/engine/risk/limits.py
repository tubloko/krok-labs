"""The risk engine's limits: a versioned config file, changed only by a human (via git).

Loading is the risk package's only I/O and happens once, outside the checks; the rules
themselves receive the frozen RiskLimits value.
"""

from decimal import Decimal
from pathlib import Path
from tomllib import loads as parse_toml
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator


class RiskLimits(BaseModel):
    # Unknown keys are refused so a misspelled limit cannot silently fall back to its default.
    model_config = ConfigDict(frozen=True, extra="forbid")

    # The global kill switch: false blocks every new live entry. Shipping it false is the
    # point; turning it on is a deliberate, reviewed edit of risk.toml.
    live_trading_enabled: StrictBool = False
    max_order_notional_usdt: Decimal = Field(default=Decimal("50"), gt=0)
    # Spot has no leverage: the open positions can never be worth more than the equity.
    max_total_exposure_fraction: Decimal = Field(default=Decimal("1.0"), gt=0, le=1)
    price_sanity_band_fraction: Decimal = Field(default=Decimal("0.05"), gt=0, lt=1)
    daily_loss_limit_usdt: Decimal = Field(default=Decimal("20"), gt=0)
    max_entries_per_day: int = Field(default=10, ge=1)
    fee_buffer_fraction: Decimal = Field(default=Decimal("0.002"), ge=0, lt=1)
    # Account-drawdown kill switch: a fraction f blocks new entries once
    # equity < peak equity x (1 - f). On by default (0.35); None disables it, which should
    # only ever be a deliberate, reviewed choice.
    account_drawdown_kill_fraction: Decimal | None = Field(default=Decimal("0.35"), gt=0, lt=1)

    @field_validator("*", mode="before")
    @classmethod
    def limits_are_not_floats(cls, value: Any) -> Any:
        return refuse_float(value)


def refuse_float(value: Any) -> Any:
    """Limits are exact decimals (domain rule 1); a float means the TOML was parsed lossy."""
    if isinstance(value, float):
        raise ValueError(f"risk limits must be exact decimals, got the float {value!r}")
    return value


def load_risk_limits(path: Path) -> RiskLimits:
    return RiskLimits.model_validate(parse_toml(path.read_text(), parse_float=Decimal))
