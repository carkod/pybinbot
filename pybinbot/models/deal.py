from typing import Literal

from pydantic import BaseModel, Field, field_validator

from pybinbot.shared.types import Amount
from pybinbot.shared.enums import DealType


class PositionSizeOrder(BaseModel):
    client_oid: str
    # Old persisted intents have an uncertain submission outcome.
    submission_phase: Literal["prepared", "submitting"] = "submitting"
    not_found_count: int = Field(default=0, ge=0)
    not_found_since_ms: int = Field(default=0, ge=0)
    reducing: bool
    quantity_before: float = Field(gt=0)
    entry_price_before: float = Field(gt=0)
    requested_qty: float = Field(gt=0)
    signal_price: float = Field(gt=0)


class ConditionalCloseOrder(BaseModel):
    """Durable submission intent, including an acknowledgement lost in transit."""

    client_oid: str
    requested_qty: float = Field(gt=0)
    stop_price: float = Field(gt=0)
    order_id: str | None = Field(default=None)
    deal_type: DealType = DealType.stop_loss
    not_found_count: int = Field(default=0, ge=0)
    not_found_since_ms: int = Field(default=0, ge=0)


class DealBase(BaseModel):
    """Operational deal data model with numeric fields."""

    position_size_pct: float = Field(default=25, gt=0, le=100)
    position_size_reference_price: float = Field(default=0, ge=0)
    position_size_order: PositionSizeOrder | None = Field(default=None)
    conditional_close_order: ConditionalCloseOrder | None = Field(default=None)
    entry_client_oid: str | None = Field(default=None)
    recovery_cancelled: bool = Field(default=False)

    base_order_size: Amount = Field(
        default=0, gt=-1, description="For Futures, this is the number of contracts"
    )
    current_price: Amount = Field(
        default=0,
        description="Current price of the symbol. This can come from a ticker or in Futures this would be the mark price",
    )
    take_profit_price: Amount = Field(default=0)
    trailing_stop_loss_price: Amount = Field(
        default=0,
        description=(
            "take_profit but for trailing, to avoid confusion, "
            "trailing_profit_price always be > trailing_stop_loss_price"
        ),
    )
    trailing_profit_price: Amount = Field(default=0)
    stop_loss_price: Amount = Field(
        default=0,
        description=(
            "Actual stop loss trigger price protecting the position, derived from "
            "the budgeted bot.stop_loss: from entry_price for planned immediate "
            "entries, otherwise from the fill (opening_price)."
        ),
    )
    total_interests: float = Field(default=0, gt=-1)
    total_commissions: float = Field(default=0, gt=-1)
    margin_loan_id: int = Field(
        default=0,
        ge=0,
        description=(
            "Txid from Binance. This is used to check if there is a loan, "
            "0 means no loan"
        ),
    )
    margin_repay_id: int = Field(
        default=0, ge=0, description="= 0, it has not been repaid"
    )
    opening_price: Amount = Field(
        default=0,
        description=(
            "replaces previous buy_price or short_sell_price/margin_short_sell_price"
        ),
    )
    opening_qty: Amount = Field(
        default=0,
        description=(
            "Historical quantity filled by the opening order. Unlike "
            "current_position_qty, this does not shrink after partial exits or ADL."
        ),
    )
    current_position_qty: Amount = Field(
        default=0,
        ge=0,
        description=(
            "Remaining open position quantity reported by the exchange. Unlike "
            "opening_qty, this can shrink after partial exits or ADL and becomes "
            "zero when the position is flat."
        ),
    )
    opening_timestamp: int = Field(default=0)
    closing_price: Amount = Field(
        default=0,
        description=(
            "replaces previous sell_price or short_sell_price/margin_short_sell_price"
        ),
    )
    closing_qty: Amount = Field(
        default=0,
        description=(
            "replaces previous sell_qty or short_sell_qty/margin_short_sell_qty"
        ),
    )
    closing_timestamp: int = Field(
        default=0,
        description=("replaces previous buy_timestamp or margin/short_sell timestamps"),
    )

    @field_validator("margin_loan_id", mode="before")
    @classmethod
    def validate_margin_loan_id(cls, value):
        if isinstance(value, float):
            return int(value)
        else:
            return value

    @field_validator("margin_loan_id", mode="after")
    @classmethod
    def cast_float(cls, value):
        if isinstance(value, float):
            return int(value)
        else:
            return value
