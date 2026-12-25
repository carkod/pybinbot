"""The futures interface that every exchange client implements.

Binbot deal logic, streaming and binquant call only these methods, with the
same parameters on every exchange. `symbol` is always the name that exchange
uses for the contract (see `symbol_exchange.symbol`), never a composed name.

Order methods keep the explicit names from KucoinFutures. Orders are always
isolated margin and, for exits, reduce-only.
"""

from typing import Protocol, runtime_checkable

from pybinbot.models.derivatives import (
    FundingRateHistoryPoint,
    OpenInterestHistoryPoint,
)
from pybinbot.models.futures_exchange import (
    ContractSpec,
    ExchangeOrder,
    Fill,
    FuturesBalance,
    FuturesPosition,
    OrderBookSnapshot,
    ProtectiveOrder,
)
from pybinbot.models.order import OrderBase
from pybinbot.shared.enums import (
    ExchangeId,
    OrderSide,
    StopDirection,
    TimeInForce,
    TriggerPriceType,
)

Kline = list[int | float]


class OrderRejected(Exception):
    """The exchange refused an order, so nothing was placed.

    Every FuturesExchange client raises it from its order methods, as a
    subclass of that client's own error class (RestError on KuCoin, OkxErrors,
    HyperliquidErrors). A timeout or an unknown answer is not a rejection:
    the order may exist, so it raises the client's plain error instead.
    """


@runtime_checkable
class FuturesExchange(Protocol):
    exchange_id: ExchangeId

    # Contract rules and market data
    def get_contract_spec(self, symbol: str) -> ContractSpec: ...

    def get_ticker_price(self, symbol: str) -> float: ...

    def get_mark_price(self, symbol: str) -> float: ...

    def get_completed_klines(
        self, symbol: str, minutes: int, count: int, now_ms: int
    ) -> list[Kline]:
        """The `count` newest closed candles before `now_ms`, oldest first:
        [open_time_ms, open, high, low, close, volume, turnover]."""
        ...

    def get_ui_klines(
        self,
        symbol: str,
        interval: str,
        limit: int | None = None,
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> list[Kline]:
        """Candles as the exchange's own chart shows them, oldest first,
        including the one still open: [open_time_ms, open, high, low, close,
        volume, close_time_ms]. `interval` takes KuCoin names (15min, 1hour)."""
        ...

    def get_order_book(self, symbol: str, depth: int = 20) -> OrderBookSnapshot: ...

    def get_open_interest(self, symbol: str) -> str:
        """Open interest in contracts, as a string."""
        ...

    def get_public_funding_history(
        self, symbol: str, start_at: int, end_at: int
    ) -> list[FundingRateHistoryPoint]: ...

    def get_open_interest_history(
        self, symbol: str, *, start_at: int | None = None, end_at: int | None = None
    ) -> list[OpenInterestHistoryPoint]: ...

    def get_max_allowed_leverage(
        self, symbol: str, position_notional: float
    ) -> int: ...

    # Account
    def get_balance(self, currency: str) -> FuturesBalance: ...

    def get_position(self, symbol: str) -> FuturesPosition | None:
        """The open position, or None when flat."""
        ...

    def list_positions(self, currency: str) -> list[FuturesPosition]:
        """Every open position that settles in `currency`, in one request."""
        ...

    def set_futures_leverage(self, symbol: str, leverage: int) -> object:
        """Set isolated-margin leverage. The result is not used."""
        ...

    # Orders
    def place_futures_limit_order(
        self,
        *,
        symbol: str,
        side: OrderSide,
        size: float,
        leverage: int,
        price: float,
        reduce_only: bool = False,
        time_in_force: TimeInForce = TimeInForce.gtc,
        post_only: bool = False,
        client_oid: str | None = None,
    ) -> OrderBase: ...

    def place_futures_market_order(
        self,
        *,
        symbol: str,
        side: OrderSide,
        size: float,
        leverage: int,
        client_oid: str | None = None,
    ) -> OrderBase:
        """Reduce-only market exit."""
        ...

    def place_futures_stop_limit_order(
        self,
        *,
        symbol: str,
        side: OrderSide,
        size: float,
        leverage: int,
        price: float,
        stop: StopDirection,
        stop_price: float,
        stop_price_type: TriggerPriceType = TriggerPriceType.trade_price,
        client_oid: str | None = None,
    ) -> OrderBase:
        """Reduce-only conditional order that rests a limit order on trigger."""
        ...

    def place_futures_stop_market_order(
        self,
        *,
        symbol: str,
        side: OrderSide,
        size: float,
        leverage: int,
        stop: StopDirection,
        stop_price: float,
        stop_price_type: TriggerPriceType = TriggerPriceType.trade_price,
        client_oid: str | None = None,
    ) -> OrderBase:
        """Reduce-only conditional order that closes at market on trigger."""
        ...

    def get_order(
        self,
        symbol: str,
        order_id: str | None = None,
        client_oid: str | None = None,
    ) -> ExchangeOrder | None:
        """State of a normal or conditional order, or None when the exchange
        does not know it."""
        ...

    def get_order_execution(
        self, order_id: str, symbol: str
    ) -> tuple[float, float, int]:
        """Confirmed cumulative fill: (contracts, weighted price, last time ms).
        Price and time are 0 when the fills are not confirmed."""
        ...

    def list_fills(
        self,
        symbol: str,
        order_id: str | None = None,
        *,
        start_at: int | None = None,
        end_at: int | None = None,
    ) -> list[Fill]:
        """Fills of one order, or of the symbol in a time window (ms).
        Raises on a fill the exchange sent incomplete."""
        ...

    def list_protective_orders(self, symbol: str) -> list[ProtectiveOrder]:
        """Every resting trigger order of the symbol. Check `reduce_only`."""
        ...

    def cancel_order(self, symbol: str, order_id: str) -> bool:
        """Cancel one normal order. True when the exchange acknowledged it."""
        ...

    def cancel_all_futures_orders(self, symbol: str) -> list[str]:
        """Cancel every resting normal order. Returns the cancelled ids."""
        ...

    def cancel_protective_orders(self, symbol: str, order_ids: list[str]) -> list[str]:
        """Cancel conditional orders by id. Returns the ids the exchange
        acknowledged."""
        ...
