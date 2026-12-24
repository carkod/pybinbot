from time import time
from pydantic import BaseModel, ConfigDict, Field

from pybinbot.models.routes import StandardResponse
from pybinbot.shared.enums import (
    AutotradeSettingsDocument,
    CloseConditions,
    ExchangeId,
    FiatCurrency,
)


class AutotradeSettingsSchema(BaseModel):
    id: AutotradeSettingsDocument = AutotradeSettingsDocument.settings
    close_condition: CloseConditions = Field(
        default=CloseConditions.timestamp,
    )
    autotrade: bool = Field(default=False)
    updated_at: float = Field(default_factory=lambda: time() * 1000)
    # Assuming 10 units of fiat is the minimum, adding a bit more to avoid MIN_NOTIONAL fail.
    base_order_size: float = Field(default=15)
    trailing: bool = Field(default=False)
    trailing_deviation: float = Field(default=3)
    trailing_profit: float = Field(default=2.4)
    stop_loss: float = Field(default=0)
    take_profit: float = Field(default=2.3)
    fiat: str = Field(
        default=FiatCurrency.USDT.value,
        description="Currency that funds bots. New values must be a FiatCurrency "
        "member; the writer (binbot's settings endpoint) enforces that. Reads "
        "accept any stored value, so a setting saved before the restriction "
        "still loads.",
    )
    max_request: int = Field(default=950)
    telegram_signals: bool = Field(default=True)
    max_active_autotrade_bots: int = Field(default=1)
    autoswitch: bool = Field(default=True)
    grid_allocation_pct: float = Field(default=1.0)
    grid_cash_reserve_pct: float = Field(default=0.01)
    grid_total_margin: float = Field(default=1.0)
    grid_level_count: int = Field(default=3)
    grid_max_active_ladders: int = Field(default=3)
    max_margin_per_ladder_pct: float = Field(default=0.25)
    enable_grid_ladders: bool = Field(
        default=False,
        description="Master switch for the grid-ladder strategy; off by default",
    )
    exchange_id: ExchangeId = Field(
        default=ExchangeId.KUCOIN,
        description="Exchange where autotrade bots will operate",
    )

    model_config = ConfigDict(extra="allow", from_attributes=True, use_enum_values=True)


class AutotradeSettingsResponse(StandardResponse):
    data: AutotradeSettingsSchema


AutotradeSettings = AutotradeSettingsSchema
