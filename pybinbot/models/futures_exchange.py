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


class FuturesBalance(BaseModel):
    currency: str
    available: float = Field(description="Margin that a new order can use")
    equity: float = Field(description="Balance plus unrealised PnL")


class FuturesPosition(BaseModel):
    """An open position. A flat position is not returned."""

    symbol: str
    side: Position
    quantity: float = Field(gt=0, description="Absolute contracts")
    entry_price: float
    mark_price: float | None = None
    leverage: float | None = None
    liquidation_price: float | None = None
    unrealised_pnl: float | None = None
    opened_at: int | None = None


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


class ProtectiveOrder(BaseModel):
    """A resting reduce-only conditional order (stop loss or take profit)."""

    order_id: str
    client_oid: str | None = None
    symbol: str
    side: OrderSide
    size: float = Field(ge=0)
    trigger_price: float = Field(ge=0)
    trigger_direction: StopDirection
    limit_price: float | None = Field(
        default=None, description="None means the order closes at market"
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
    time: int = Field(description="Execution time in milliseconds")


class OrderBookSnapshot(BaseModel):
    symbol: str
    bids: list[tuple[float, float]] = Field(
        description="(price, contracts), best first"
    )
    asks: list[tuple[float, float]] = Field(
        description="(price, contracts), best first"
    )
    timestamp: int = 0
