from typing import Literal, get_args
from uuid import UUID

from pydantic import (
    BaseModel,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from pybinbot.shared.enums import (
    BinanceKlineIntervals,
    CloseConditions,
    EntryMode,
    MarketType,
    Position,
    QuoteAssets,
    Status,
)
from pybinbot.shared.timestamps import timestamp, ts_to_humandate
from pybinbot.shared.types import Amount

DEFAULT_ENTRY_EXPIRY_MS = 15 * 60 * 1000


class RecoveryParams(BaseModel):
    reversal_path: Literal["source", "recovery"] = "source"
    source_contracts: float = Field(default=0, ge=0)
    source_loss_fiat: float = Field(default=0, ge=0)
    stop_loss_pct: float = Field(default=0, ge=0)
    source_bot_id: UUID | None = None
    source_close_order_id: str | None = None


class BotBase(BaseModel):
    pair: str
    signal_id: int | None = None
    fiat: str = Field(default="USDC")
    quote_asset: QuoteAssets = Field(default=QuoteAssets.USDC)
    fiat_order_size: Amount = Field(
        default=0, ge=0, description="Min Binance 0.0001 BNB approx 15USD"
    )
    futures_leverage: int = Field(
        default=1, ge=1, le=5, description="Leverage for this futures bot (1x–5x)"
    )
    candlestick_interval: BinanceKlineIntervals = Field(
        default=BinanceKlineIntervals.fifteen_minutes
    )
    close_condition: CloseConditions = Field(default=CloseConditions.timestamp)
    cooldown: int = Field(
        default=0,
        ge=0,
        description="cooldown period in minutes before opening next bot with same pair",
    )
    created_at: float = Field(default_factory=timestamp)
    updated_at: float = Field(default_factory=timestamp)
    entry_mode: EntryMode = Field(default=EntryMode.immediate, validate_default=True)
    entry_price: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    entry_expires_at: float = Field(
        default_factory=lambda data: data["created_at"] + DEFAULT_ENTRY_EXPIRY_MS,
        gt=0,
        allow_inf_nan=False,
        description="Absolute entry deadline in Unix milliseconds; defaults to creation + 15 minutes",
    )
    dynamic_position_sizing: bool = Field(default=False)
    logs: list = Field(default=[])
    mode: str = Field(default="manual")
    market_type: MarketType = Field(default=MarketType.SPOT)
    name: str = Field(
        default="terminal",
        description="Algorithm name or 'terminal' if executed from React app",
    )
    status: Status = Field(default=Status.inactive)
    stop_loss: Amount = Field(
        default=0,
        ge=-1,
        le=101,
        description=(
            "Budgeted stop loss percent, measured from entry_price for planned "
            "immediate entries and from the fill otherwise. Its risk budget is "
            "fiat_order_size * futures_leverage * stop_loss / 100; planned futures "
            "entries cap contracts so the loss at the stop stays within it. The "
            "actual stop is deal.stop_loss_price."
        ),
    )
    recovery_params: RecoveryParams | None = None
    take_profit: Amount = Field(default=0, ge=-1, le=101)
    trailing: bool = Field(default=False)
    trailing_deviation: Amount = Field(
        default=0,
        ge=-1,
        le=101,
        description="Trailing activation (first take profit hit)",
    )
    trailing_profit: Amount = Field(default=0, ge=-1, le=101)
    position: Position = Field(default=Position.long)
    model_config = {
        "from_attributes": True,
        "use_enum_values": True,
        "json_schema_extra": {
            "description": "Most fields are optional. Deal and orders fields are generated internally and filled by Exchange",
            "examples": [
                {
                    "pair": "BNBUSDT",
                    "fiat": "USDC",
                    "quote_asset": "USDC",
                    "fiat_order_size": 15,
                    "candlestick_interval": "15m",
                    "close_condition": "timestamp",
                    "cooldown": 0,
                    "created_at": 1702999999.0,
                    "updated_at": 1702999999.0,
                    "logs": [],
                    "mode": "manual",
                    "market_type": "SPOT",
                    "name": "Default bot",
                    "status": "inactive",
                    "stop_loss": 0,
                    "take_profit": 2.3,
                    "trailing": True,
                    "trailing_deviation": 0.63,
                    "trailing_profit": 2.3,
                    "recovery_params": None,
                    "position": "long",
                }
            ],
        },
    }

    @field_validator("entry_mode", mode="before")
    @classmethod
    def default_entry_mode(cls, value):
        return EntryMode.immediate if value is None else value

    @field_validator("entry_expires_at", mode="before")
    @classmethod
    def default_entry_expiry(cls, value, info: ValidationInfo):
        return (
            info.data["created_at"] + DEFAULT_ENTRY_EXPIRY_MS
            if value is None
            else value
        )

    @model_validator(mode="after")
    def validate_conditional_entry(self):
        if self.entry_mode == EntryMode.conditional_limit:
            if self.entry_price is None or self.entry_price <= 0:
                raise ValueError(
                    "Conditional limit entry requires a positive entry_price"
                )
            if self.market_type != MarketType.FUTURES:
                raise ValueError("Conditional limit entry currently requires futures")
        return self

    @model_validator(mode="after")
    def validate_dynamic_position_sizing(self):
        if self.dynamic_position_sizing:
            if self.recovery_params is not None:
                raise ValueError(
                    "Dynamic position sizing and recovery are mutually exclusive"
                )
            if self.market_type != MarketType.FUTURES:
                raise ValueError("Dynamic position sizing requires futures")
            if not 0 < self.stop_loss < 100 or self.take_profit <= 0:
                raise ValueError(
                    "Dynamic sizing requires 0 < stop_loss < 100 and take_profit > 0"
                )
            if self.trailing_profit <= 0 or not 0 < self.trailing_deviation < 100:
                raise ValueError(
                    "Dynamic sizing requires trailing_profit and trailing_deviation for fallback"
                )
        return self

    @field_validator("pair")
    @classmethod
    def check_pair_not_empty(cls, v):
        assert v != "", "Pair field must be filled."
        return v

    def add_log(self, message: str) -> str:
        timestamped_message = f"[{ts_to_humandate(timestamp())}] {message}"
        self.logs.append(timestamped_message)
        return self.logs[-1]


# BotBase fields that accept None; for every other field None is an error.
NULLABLE_BOT_FIELDS = frozenset(
    name
    for name, field in BotBase.model_fields.items()
    if type(None) in get_args(field.annotation)
)


class BotUpdate(BotBase):
    """A sparse edit of a bot: only the fields you pass are changed.

    It is a BotBase, so every field keeps BotBase's type, limits and validators
    and cannot drift from it. BotBase fills defaults for what you leave out and
    Binbot would write them all, resetting the rest of a saved bot; here the
    defaults exist only on the instance, and `model_fields_set` (used with
    `exclude_unset`) says which fields were really passed.
    """

    # The one required BotBase field; an edit need not repeat it.
    pair: str = ""

    # BotBase checks these across fields, against defaults for anything not
    # passed. A partial edit has to be judged against the saved bot instead, so
    # the server runs the real BotBase rules on the merged result.
    @model_validator(mode="after")
    def validate_conditional_entry(self):
        return self

    @model_validator(mode="after")
    def validate_dynamic_position_sizing(self):
        return self
