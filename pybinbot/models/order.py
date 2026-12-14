from pydantic import BaseModel, Field
from pybinbot.shared.enums import DealType, OrderStatus
from pybinbot.shared.types import Amount
from pybinbot.models.deal import PositionSizeOrder, ConditionalCloseOrder


class OrderBase(BaseModel):
    order_type: str = Field(
        description=(
            "Because every exchange has different naming, we should keep it as a "
            "str rather than OrderType enum"
        )
    )
    time_in_force: str
    timestamp: int = Field(default=0)
    order_id: int | str = Field(
        description=(
            "Because every exchange has id type, we should keep it as loose as "
            "possible. Int is for backwards compatibility"
        )
    )
    client_oid: str | None = None
    requested_qty: float = Field(default=0, ge=0)
    stop_price: float = Field(default=0, ge=0)
    order_side: str = Field(
        description=(
            "Because every exchange has different naming, we should keep it as a "
            "str rather than OrderType enum"
        )
    )
    pair: str
    qty: float
    status: OrderStatus
    price: float
    deal_type: DealType
    model_config = {
        "from_attributes": True,
        "use_enum_values": True,
        "json_schema_extra": {
            "description": (
                "Most fields are optional. Deal field is generated internally, "
                "orders are filled up by Exchange"
            ),
            "examples": [
                {
                    "order_type": "LIMIT",
                    "time_in_force": "GTC",
                    "timestamp": 0,
                    "order_id": 0,
                    "order_side": "BUY",
                    "pair": "",
                    "qty": 0,
                    "status": "",
                    "price": 0,
                }
            ],
        },
    }


class DealModel(BaseModel):
    position_size_pct: float = Field(default=25, gt=0, le=100)
    position_size_reference_price: float = Field(default=0, ge=0)
    position_size_order: PositionSizeOrder | None = Field(default=None)
    conditional_close_order: ConditionalCloseOrder | None = Field(default=None)
    entry_client_oid: str | None = Field(default=None)
    recovery_cancelled: bool = Field(default=False)

    base_order_size: Amount = Field(default=0, gt=-1)
    current_price: Amount = Field(default=0)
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
