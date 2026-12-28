"""Exchange-neutral futures models.

Every futures client (KuCoin, OKX, Hyperliquid) returns these, so deal logic never reads an
exchange SDK type. Quantities are in contracts. Prices are floats. Times are
milliseconds since the Unix epoch.
"""

from pydantic import BaseModel, Field

from pybinbot.shared.enums import (
    OrderSide,
    OrderStatus,
    Position,
    StopDirection,
)


class ContractSpec(BaseModel):
    """Trading rules of one linear futures contract."""

    symbol: str
    settle_currency: str
    multiplier: float = Field(
        gt=0,
        description=(
            "Base asset units in one contract. Notional of a position is "
            "contracts * multiplier * price. Always apply it."
        ),
    )
    lot_size: float = Field(
        gt=0, description="Order size must be a multiple of this, in contracts"
    )
    min_size: float = Field(gt=0, description="Smallest order, in contracts")
    tick_size: float = Field(
        gt=0,
        description=(
            "Price step. With price_significant_figures set, this is the finest "
            "step; the real step at a price comes from tick_size_at_price."
        ),
    )
    max_leverage: int | None = Field(default=None, ge=1)
    price_significant_figures: int | None = Field(
        default=None,
        ge=1,
        description="Most significant figures a price may have (Hyperliquid: 5)",
    )
    min_notional: float = Field(
        default=0, ge=0, description="Smallest order value in the settle currency"
    )
    maker_fee_rate: float | None = Field(
        default=None,
        ge=0,
        description="Maker fee as a ratio of notional (0.0002 is 0.02%); "
        "None when the exchange does not publish it with the contract",
    )
    taker_fee_rate: float | None = Field(
        default=None,
        ge=0,
        description="Taker fee as a ratio of notional (0.0006 is 0.06%); "
        "None when the exchange does not publish it with the contract",
    )


class FuturesBalance(BaseModel):
    currency: str
    available: float = Field(description="Margin that a new order can use")
    equity: float = Field(description="Balance plus unrealised PnL")


class FuturesPosition(BaseModel):
    """An open position. A flat position is not returned: None from a client
    means the exchange confirmed the position is flat. A client raises when
    the exchange sends a payload it cannot read, so None never means
    "unknown"."""

    symbol: str
    side: Position
    quantity: float = Field(gt=0, description="Absolute contracts")
    entry_price: float
    mark_price: float | None = None
    leverage: float | None = None
    liquidation_price: float | None = None
    unrealised_pnl: float | None = None
    opened_at: int | None = None
    commission: float | None = Field(
        default=None,
        description="Fees paid on the open position so far (KuCoin currentComm); "
        "None when the exchange does not report it",
    )


class ExchangeOrder(BaseModel):
    """Current state of one order, normal or conditional."""

    order_id: str
    client_oid: str | None = None
    symbol: str
    side: OrderSide
    order_type: str
    status: OrderStatus
    size: float = Field(ge=0)
    filled_size: float = Field(default=0, ge=0)
    avg_price: float = Field(default=0, ge=0)
    price: float = Field(default=0, ge=0)
    reduce_only: bool = False
    time_in_force: str = "GTC"
    is_conditional: bool = False
    trigger_price: float = Field(default=0, ge=0)
    linked_order_id: str | None = Field(
        default=None,
        description=(
            "For a triggered conditional order, the normal order it created. "
            "Fills are on that order."
        ),
    )
    created_at: int = 0
    updated_at: int = 0
    exchange_status: str = Field(
        default="",
        description=(
            "The exchange's own status word (KuCoin open/done, OKX live/filled, "
            "Hyperliquid open/filled/marginCanceled). Use `status` for decisions; "
            "this keeps exchange-specific edge cases, such as a KuCoin `done` "
            "order that reports no fill, visible to the caller."
        ),
    )
    is_active: bool | None = Field(
        default=None,
        description="The exchange says the order can still fill (KuCoin isActive)",
    )
    triggered: bool | None = Field(
        default=None,
        description="A conditional order has fired (KuCoin stopTriggered)",
    )
    cancel_requested: bool | None = Field(
        default=None,
        description=(
            "A cancel was requested, or the unfilled remainder was cancelled "
            "(KuCoin cancelExist)"
        ),
    )
    closed_at: int | None = Field(
        default=None, description="When the order finished, in ms (KuCoin endAt)"
    )


class ProtectiveOrder(BaseModel):
    """A resting conditional (trigger) order: a stop loss or a take profit.
    Clients return every resting trigger order of the symbol; check
    `reduce_only` for the ones that can only close."""

    order_id: str
    client_oid: str | None = None
    symbol: str
    side: OrderSide
    size: float | None = Field(
        default=None,
        ge=0,
        description="Contracts; None when the exchange does not report a size",
    )
    trigger_price: float = Field(ge=0)
    trigger_direction: StopDirection
    limit_price: float | None = Field(
        default=None, description="None means the order closes at market"
    )
    reduce_only: bool | None = Field(
        default=None, description="None when the exchange does not report it"
    )
    created_at: int = 0


class Fill(BaseModel):
    order_id: str
    trade_id: str
    symbol: str
    side: OrderSide
    size: float
    price: float
    fee: float = 0
    closed_pnl: float | None = Field(
        default=None,
        description="Price P&L this fill closed, in the settlement currency. "
        "None where the exchange does not report it per fill.",
    )
    start_position: float | None = Field(
        default=None,
        description="Signed position size before this fill, negative when "
        "short. None where the exchange does not report it per fill.",
    )
    time: int = Field(description="Execution time in milliseconds")
    order_type: str | None = Field(
        default=None, description="limit or market, when the exchange reports it"
    )


class OrderBookSnapshot(BaseModel):
    symbol: str
    bids: list[tuple[float, float]] = Field(
        description="(price, contracts), best first"
    )
    asks: list[tuple[float, float]] = Field(
        description="(price, contracts), best first"
    )
    timestamp: int = 0
