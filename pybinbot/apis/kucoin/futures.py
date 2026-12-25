import logging
from decimal import Decimal
from math import isfinite
from pybinbot import KucoinKlineIntervals, OrderType, OrderStatus, DealType
from pybinbot.shared.enums import (
    ExchangeId,
    OrderSide,
    Position,
    StopDirection,
    TimeInForce,
    TriggerPriceType,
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
from pybinbot.apis.kucoin.futures_public import Kline, KucoinFuturesPublicApi
from requests import HTTPError, request
from uuid import uuid4
from time import sleep, time
from typing import Literal
from pybinbot.models.order import OrderBase
from kucoin_universal_sdk.generate.futures.order import (
    AddOrderReqBuilder,
    GetOrderByOrderIdReqBuilder,
    GetOrderByClientOidReqBuilder,
    GetTradeHistoryReqBuilder,
    GetTradeHistoryResp,
    GetTradeHistoryReq,
)
from kucoin_universal_sdk.generate.futures.order.model_add_order_req import AddOrderReq
from kucoin_universal_sdk.generate.futures.order.model_get_order_by_order_id_resp import (
    GetOrderByOrderIdResp,
)
from kucoin_universal_sdk.generate.account.transfer.model_flex_transfer_req import (
    FlexTransferReq,
    FlexTransferReqBuilder,
)
from kucoin_universal_sdk.generate.futures.market import (
    GetKlinesReqBuilder,
    GetMarkPriceReqBuilder,
    GetPartOrderBookReqBuilder,
    GetSymbolReqBuilder,
    GetSymbolResp,
    GetTickerReqBuilder,
)
from kucoin_universal_sdk.generate.futures.fundingfees import (
    GetPublicFundingHistoryReqBuilder,
)
from kucoin_universal_sdk.generate.account.transfer.model_flex_transfer_resp import (
    FlexTransferResp,
)
from kucoin_universal_sdk.generate.futures.positions.model_modify_margin_leverage_req import (
    ModifyMarginLeverageReqBuilder,
)
from kucoin_universal_sdk.generate.futures.positions.model_modify_margin_leverage_resp import (
    ModifyMarginLeverageResp,
)
from kucoin_universal_sdk.generate.futures.positions.model_get_position_details_req import (
    GetPositionDetailsReqBuilder,
)
from kucoin_universal_sdk.generate.futures.positions.model_get_position_details_resp import (
    GetPositionDetailsResp,
)
from kucoin_universal_sdk.generate.futures.positions.model_get_position_list_data import (
    GetPositionListData,
)
from kucoin_universal_sdk.generate.futures.positions.model_get_position_list_req import (
    GetPositionListReqBuilder,
)
from kucoin_universal_sdk.generate.futures.positions import (
    SwitchMarginModeReq,
    SwitchMarginModeReqBuilder,
    SwitchMarginModeResp,
)
from kucoin_universal_sdk.generate.futures.order import (
    CancelAllOrdersV3ReqBuilder,
    CancelOrderByIdReqBuilder,
    CancelOrderByIdResp,
)
from kucoin_universal_sdk.model.common import RestError
from pybinbot.apis.kucoin.exceptions import KucoinOrderRejected, is_order_rejection
from kucoin_universal_sdk.generate.account.account import (
    GetFuturesAccountReqBuilder,
    GetFuturesAccountResp,
)
from kucoin_universal_sdk.generate.futures.positions.model_get_isolated_margin_risk_limit_resp import (
    GetIsolatedMarginRiskLimitData,
)
from kucoin_universal_sdk.generate.futures.positions.model_get_isolated_margin_risk_limit_req import (
    GetIsolatedMarginRiskLimitReqBuilder,
)
from kucoin_universal_sdk.generate.futures.order.model_get_stop_order_list_resp import (
    GetStopOrderListItems,
)
from kucoin_universal_sdk.generate.futures.order import (
    GetOrderListReq,
    GetOrderListReqBuilder,
    GetStopOrderListReqBuilder,
)
from kucoin_universal_sdk.generate.futures.order.model_batch_cancel_orders_req import (
    BatchCancelOrdersReqBuilder,
)
from kucoin_universal_sdk.generate.futures.order.model_batch_cancel_orders_resp import (
    BatchCancelOrdersResp,
)
from kucoin_universal_sdk.generate.account.deposit import (
    GetDepositHistoryReq,
    GetDepositHistoryReqBuilder,
    GetDepositHistoryResp,
)

from pybinbot.models.derivatives import (
    FundingRateHistoryPoint,
    FuturesContractMarketData,
)

MarginModeName = Literal["ISOLATED", "CROSS"]
# Pages of 100 searched in each order list before an order counts as missing.
MAX_ORDER_LIST_PAGES = 10
ORDER_NOT_FOUND_PHRASES = (
    "order not found",
    "order not exist",
    "order does not exist",
    "getorder.ordernotexist",
)


def is_order_not_found(exc: RestError) -> bool:
    """KuCoin reports an unknown or purged order with code 100001 and a
    "not found" message. The same code also covers invalid parameters, so the
    code alone does not mean the order is missing."""
    return str(exc.response.code) == "100001" and any(
        phrase in str(exc.response.message).lower()
        for phrase in ORDER_NOT_FOUND_PHRASES
    )


KUCOIN_STOP_PRICE_TYPE = {
    TriggerPriceType.trade_price: AddOrderReq.StopPriceTypeEnum.TRADE_PRICE,
    TriggerPriceType.mark_price: AddOrderReq.StopPriceTypeEnum.MARK_PRICE,
    TriggerPriceType.index_price: AddOrderReq.StopPriceTypeEnum.INDEX_PRICE,
}


def _kucoin_side(side: AddOrderReq.SideEnum | OrderSide) -> AddOrderReq.SideEnum:
    if isinstance(side, OrderSide):
        return AddOrderReq.SideEnum(side.value.lower())
    return side


def _kucoin_stop(stop: AddOrderReq.StopEnum | StopDirection) -> AddOrderReq.StopEnum:
    if isinstance(stop, StopDirection):
        return AddOrderReq.StopEnum(stop.value.lower())
    return stop


def _kucoin_time_in_force(
    time_in_force: AddOrderReq.TimeInForceEnum | TimeInForce,
) -> AddOrderReq.TimeInForceEnum:
    if isinstance(time_in_force, TimeInForce):
        if time_in_force == TimeInForce.fok:
            raise NotImplementedError("KuCoin futures does not support FOK orders")
        return AddOrderReq.TimeInForceEnum(time_in_force.value)
    return time_in_force


def _kucoin_stop_price_type(
    stop_price_type: AddOrderReq.StopPriceTypeEnum | TriggerPriceType,
) -> AddOrderReq.StopPriceTypeEnum:
    if isinstance(stop_price_type, TriggerPriceType):
        return KUCOIN_STOP_PRICE_TYPE[stop_price_type]
    return stop_price_type


class KucoinFutures(KucoinFuturesPublicApi):
    """
    Thin wrapper over the KuCoin futures API. Trading decisions (exit
    pricing, fallbacks, retries) belong to the caller. Public endpoints that
    the Universal SDK lacks or gets wrong come from KucoinFuturesPublicApi.
    """

    exchange_id = ExchangeId.KUCOIN

    def __init__(self, key: str, secret: str, passphrase: str) -> None:
        self.DEFAULT_LEVERAGE = 3
        self.DEFAULT_MULTIPLIER = 1
        super().__init__(
            key=key,
            secret=secret,
            passphrase=passphrase,
        )
        self.setup_futures_api()

    def get_symbol_info(self, symbol: str) -> GetSymbolResp:
        req = GetSymbolReqBuilder().set_symbol(symbol).build()
        return self.futures_market_api.get_symbol(req)

    def get_active_contracts(self) -> list[FuturesContractMarketData]:
        """Return all active futures contracts through the Universal SDK."""
        response = self.futures_market_api.get_all_symbols()
        return [
            FuturesContractMarketData.model_validate(
                {
                    "symbol": contract.symbol,
                    "settle_currency": contract.settle_currency,
                    "is_inverse": bool(contract.is_inverse),
                    "expire_date": contract.expire_date,
                    "multiplier": contract.multiplier,
                    "open_interest": contract.open_interest,
                    "mark_price": contract.mark_price,
                    "index_price": contract.index_price,
                    "funding_fee_rate": contract.funding_fee_rate,
                    "funding_rate_granularity": contract.funding_rate_granularity,
                    "turnover_24h": contract.turnover_of24h,
                }
            )
            for contract in response.data or []
            if contract.symbol is not None
            and contract.multiplier is not None
            and contract.open_interest is not None
        ]

    def get_public_funding_history(
        self,
        symbol: str,
        start_at: int,
        end_at: int,
    ) -> list[FundingRateHistoryPoint]:
        """Return settled funding rates through the Universal SDK."""
        if not symbol.strip():
            raise ValueError("symbol must not be empty")
        if start_at > end_at:
            raise ValueError("start_at must be less than or equal to end_at")
        request_data = (
            GetPublicFundingHistoryReqBuilder()
            .set_symbol(symbol.upper().strip())
            .set_from_(start_at)
            .set_to(end_at)
            .build()
        )
        response = self.futures_funding_fees_api.get_public_funding_history(
            request_data
        )
        return [
            FundingRateHistoryPoint.model_validate(item, from_attributes=True)
            for item in response.data or []
            if item.funding_rate is not None
        ]

    def get_ticker_price(self, symbol: str) -> float:
        """Return the last traded futures price from the contract ticker."""
        req = GetTickerReqBuilder().set_symbol(symbol).build()
        response = self.futures_market_api.get_ticker(req)
        if response is None:
            raise ValueError(f"KuCoin futures ticker returned no response for {symbol}")
        if response.price is None:
            raise ValueError(
                f"KuCoin futures ticker returned no price for {symbol}: {response!r}"
            )
        price = float(response.price)
        if not isfinite(price) or price <= 0:
            raise ValueError(
                f"KuCoin futures ticker returned an invalid price for {symbol}"
            )
        return price

    def get_mark_price(self, symbol: str) -> float:
        req = GetMarkPriceReqBuilder().set_symbol(symbol).build()
        response = self.futures_market_api.get_mark_price(req)
        if response is None:
            raise ValueError(
                f"KuCoin futures mark price returned no response for {symbol}"
            )
        if response.value is None:
            raise ValueError(
                f"KuCoin futures mark price returned no value for {symbol}: {response!r}"
            )
        return float(response.value)

    def get_all_stop_loss_orders(self, symbol: str) -> list[GetStopOrderListItems]:
        """
        Get all open stop loss orders for a symbol.
        """
        req = GetStopOrderListReqBuilder().set_symbol(symbol).build()
        book = self.futures_order_api.get_stop_order_list(req)
        self.check_rate_limit(
            book.common_response.rate_limit.remaining, "get_stop_order_list"
        )
        return book.items or []

    def cancel_all_futures_orders(self, symbol: str) -> list[str]:
        """Cancel all open futures orders, optionally filtered by symbol.

        Uses the futures Cancel All Orders V3 endpoint, which supports
        an optional symbol filter. This cancels standard (non-stop)
        futures orders in bulk, rather than one order_id at a time.
        """
        request = CancelAllOrdersV3ReqBuilder().set_symbol(symbol).build()
        # We intentionally ignore the detailed response; any errors will
        # be raised via the transport layer.
        response = self.futures_order_api.cancel_all_orders_v3(request)
        return response.cancelled_order_ids

    def cancel_futures_order(self, order_id: str) -> CancelOrderByIdResp:
        """Cancel a standard futures order by exchange order id."""
        request = CancelOrderByIdReqBuilder().set_order_id(order_id).build()
        return self.futures_order_api.cancel_order_by_id(request)

    def retrieve_order(self, order_id: str) -> GetOrderByOrderIdResp:
        """
        Get order status/details by order_id.
        """
        builder = GetOrderByOrderIdReqBuilder().set_order_id(order_id)
        request = builder.build()
        resp = self.futures_order_api.get_order_by_order_id(request)
        return resp

    def retrieve_order_by_client_oid(self, client_oid: str):
        request = GetOrderByClientOidReqBuilder().set_client_oid(client_oid).build()
        return self.futures_order_api.get_order_by_client_oid(request)

    def get_order_execution(
        self, order_id: str, symbol: str | None = None
    ) -> tuple[float, float, int]:
        """Confirmed cumulative fills, weighted price and last execution time.

        `symbol` is unused here: KuCoin looks orders up by id alone. It is part
        of the FuturesExchange interface because OKX needs it."""
        quantity = 0.0
        price = 0.0
        executed_at = 0
        try:
            details = self.retrieve_order(order_id)
            quantity = float(details.filled_size or 0)
            price = float(details.avg_deal_price or 0)
            executed_at = int(details.end_at or details.updated_at or 0)
        except RestError as exc:
            if not is_order_not_found(exc):
                raise
        if quantity > 0 and price > 0:
            return quantity, price, executed_at

        fills_by_id = {}
        page = 1
        while True:
            response = self.get_fills(
                order_id=order_id, current_page=page, page_size=100
            )
            for fill in response.items or []:
                if str(fill.order_id) == order_id:
                    fills_by_id[str(fill.trade_id)] = fill
            if not response.items or page >= (response.total_page or 1):
                break
            page += 1
        filled_quantity = sum(float(fill.size or 0) for fill in fills_by_id.values())
        notional = sum(
            float(fill.size or 0) * float(fill.price or 0)
            for fill in fills_by_id.values()
        )
        if filled_quantity < quantity or filled_quantity <= 0 or notional <= 0:
            return quantity, 0, 0
        executed_at = max(
            int(fill.trade_time) // 1_000_000
            if fill.trade_time
            else int(fill.created_at or 0)
            for fill in fills_by_id.values()
        )
        return filled_quantity, notional / filled_quantity, executed_at

    def transfer_main_to_futures(
        self, currency: str, amount: float
    ) -> FlexTransferResp:
        """
        Transfer funds from main account to futures account.
        """
        client_oid = str(uuid4())
        req = (
            FlexTransferReqBuilder()
            .set_client_oid(client_oid)
            .set_currency(currency)
            .set_amount(str(amount))
            .set_type(FlexTransferReq.TypeEnum.INTERNAL)
            .set_from_account_type(FlexTransferReq.FromAccountTypeEnum.MAIN)
            .set_to_account_type(FlexTransferReq.ToAccountTypeEnum.CONTRACT)
            .build()
        )
        return self.transfer_api.flex_transfer(req)

    def transfer_trade_to_futures(
        self, currency: str, amount: float
    ) -> FlexTransferResp:
        """
        Transfer funds from trade (spot) account to futures account.
        """
        client_oid = str(uuid4())
        req = (
            FlexTransferReqBuilder()
            .set_client_oid(client_oid)
            .set_currency(currency)
            .set_amount(str(amount))
            .set_type(FlexTransferReq.TypeEnum.INTERNAL)
            .set_from_account_type(FlexTransferReq.FromAccountTypeEnum.TRADE)
            .set_to_account_type(FlexTransferReq.ToAccountTypeEnum.CONTRACT)
            .build()
        )
        return self.transfer_api.flex_transfer(req)

    def get_klines(
        self,
        symbol: str,
        interval: str,
        limit: int = 500,
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> list[Kline]:
        """
        Get raw klines/candlestick data from KuCoin Futures.

        Returns Binance-compatible format:
        [open_time_ms, open, high, low, close, volume, close_time_ms]
        """

        # --- Interval ---
        interval_enum = KucoinKlineIntervals(interval)
        granularity = interval_enum.to_minutes()  # e.g., 15
        interval_ms = granularity * 60 * 1000

        builder = GetKlinesReqBuilder().set_symbol(symbol).set_granularity(granularity)

        if start_time:
            builder.set_from_(int(start_time))

        if end_time:
            builder.set_to(int(end_time))

        request = builder.build()
        response = self.futures_market_api.get_klines(request)
        self.check_rate_limit(
            response.common_response.rate_limit.remaining, "get_klines"
        )

        # --- Parse response ---
        klines: list[Kline] = []
        for kline in response.data:
            open_time_ms = int(kline[0])
            open_price = float(kline[1])
            high_price = float(kline[2])
            low_price = float(kline[3])
            close_price = float(kline[4])
            volume = float(kline[5])

            close_time_ms = open_time_ms + interval_ms - 1

            klines.append(
                [
                    open_time_ms,
                    open_price,
                    high_price,
                    low_price,
                    close_price,
                    volume,
                    close_time_ms,
                ]
            )

        # Safety: ensure sorted
        klines.sort(key=lambda x: x[0])

        return klines[-limit:]

    def get_ui_klines(
        self,
        symbol: str,
        interval: str,
        limit: int | None = None,
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> list[Kline]:
        interval_enum = KucoinKlineIntervals(interval)
        is_five_minute_interval = interval_enum == KucoinKlineIntervals.FIVE_MINUTES
        if limit is None:
            limit = 800 if is_five_minute_interval else 500
        if not is_five_minute_interval:
            return self.get_klines(
                symbol=symbol,
                interval=interval,
                limit=limit,
                start_time=start_time,
                end_time=end_time,
            )
        interval_minutes = interval_enum.to_minutes()
        interval_ms = interval_minutes * 60 * 1000

        if end_time is None:
            now_ms = int(time() * 1000)
            end_time = now_ms - (now_ms % interval_ms)

        if start_time is None:
            window_multiplier = (
                3
                if interval_minutes == KucoinKlineIntervals.FIVE_MINUTES.to_minutes()
                else 1
            )
            start_time = int(end_time) - (limit * window_multiplier * interval_ms)

        try:
            params: dict[str, str | int] = {
                "type": interval,
                "begin": int(start_time) // 1000,
                "end": int(end_time) // 1000,
                "symbol": symbol,
            }
            response = request(
                method="GET",
                url="https://www.kucoin.com/_api_kumex/kumex-kline/v3/kline/history",
                params=params,
                timeout=15,
            )
            if response.status_code == 429:
                logging.warning(
                    "KuCoin dashboard klines rate limit hit (429) for %s %s — backing off 5 s",
                    symbol,
                    interval,
                )
                raise HTTPError(response=response)
            if response.status_code >= 400:
                raise HTTPError(response=response)

            content = response.json()
            if content["code"] != "200":
                raise ValueError(
                    f"Unexpected KuCoin dashboard response code: {content.get('code')}"
                )

            klines: list[Kline] = []
            for kline in content["data"]:
                open_time_ms = int(kline[0]) * 1000
                close_time_ms = open_time_ms + interval_ms - 1
                klines.append(
                    [
                        open_time_ms,
                        float(kline[1]),
                        float(kline[2]),
                        float(kline[3]),
                        float(kline[4]),
                        float(kline[5]),
                        close_time_ms,
                    ]
                )

            klines.sort(key=lambda x: x[0])
            return klines
        except Exception:
            return self.get_klines(
                symbol=symbol,
                interval=interval,
                limit=limit,
                start_time=start_time,
                end_time=end_time,
            )

    def set_futures_leverage(
        self, symbol: str, leverage: int
    ) -> ModifyMarginLeverageResp:
        """Set cross-margin leverage for a futures symbol.

        This uses the Kucoin futures positions API `modify_margin_leverage` endpoint.
        """
        req = (
            ModifyMarginLeverageReqBuilder()
            .set_symbol(symbol)
            .set_leverage(str(leverage))
            .build()
        )
        return self.futures_positions_api.modify_margin_leverage(req)

    def set_futures_margin_mode(
        self, symbol: str, margin_mode: SwitchMarginModeReq.MarginModeEnum
    ) -> SwitchMarginModeResp:
        """Set margin mode (ISOLATED or CROSS) for a futures symbol.

        This uses the dedicated futures positions margin-mode endpoint.
        """
        req = (
            SwitchMarginModeReqBuilder()
            .set_symbol(symbol)
            .set_margin_mode(margin_mode)
            .build()
        )
        return self.futures_positions_api.switch_margin_mode(req)

    def get_futures_position(self, symbol: str) -> GetPositionDetailsResp:
        """
        Get current futures position details for a symbol.
        """
        req = GetPositionDetailsReqBuilder().set_symbol(symbol).build()
        resp = self.futures_positions_api.get_position_details(req)
        self.check_rate_limit(
            resp.common_response.rate_limit.remaining, "get_position_details"
        )
        return resp

    def get_futures_positions(self, currency: str) -> list[GetPositionListData]:
        """
        Get every open futures position settled in one currency, in one request.

        The account uses one-way position mode (positionSide BOTH), so each
        symbol has at most one row, and a symbol that is not in the list has no
        open position.

        The SDK (kucoin-universal-sdk 1.3.2) accepts only positionSide BOTH.
        When a row does not decode, for example a hedge-mode LONG or SHORT row,
        its transport hides the error and returns no rows. An empty list would
        then say "no open positions", so this raises when KuCoin sent rows that
        the SDK did not decode.
        """
        req = GetPositionListReqBuilder().set_currency(currency).build()
        resp = self.futures_positions_api.get_position_list(req)
        self.check_rate_limit(
            resp.common_response.rate_limit.remaining, "get_position_list"
        )
        if resp.data is None and resp.common_response.data:
            raise ValueError(
                "KuCoin returned futures positions that could not be decoded; "
                "only one-way position mode (positionSide BOTH) is supported"
            )
        return resp.data or []

    def place_futures_limit_order(
        self,
        *,
        symbol: str,
        side: AddOrderReq.SideEnum | OrderSide,
        size: float,
        leverage: int,
        price: float,
        reduce_only: bool = False,
        time_in_force: AddOrderReq.TimeInForceEnum
        | TimeInForce = AddOrderReq.TimeInForceEnum.GOOD_TILL_CANCELED,
        post_only: bool = False,
        client_oid: str | None = None,
    ) -> OrderBase:
        """Place an isolated limit entry or reduce-only exit.

        Use GTC for resting orders and IOC for an immediate close leg. The
        returned status and fills come from a best-effort order detail lookup.
        """
        req = (
            AddOrderReqBuilder()
            .set_client_oid(client_oid or str(uuid4()))
            .set_symbol(symbol)
            .set_side(_kucoin_side(side))
            .set_type(AddOrderReq.TypeEnum.LIMIT)
            .set_size(int(size))
            .set_leverage(str(leverage))
            .set_price(str(price))
            .set_reduce_only(reduce_only)
            .set_close_order(False)
            .set_time_in_force(_kucoin_time_in_force(time_in_force))
            .set_post_only(post_only)
            .build()
        )
        return self._submit_futures_order(req, requested_qty=size)

    def place_futures_stop_limit_order(
        self,
        *,
        symbol: str,
        side: AddOrderReq.SideEnum | OrderSide,
        size: float,
        leverage: int,
        price: float,
        stop: AddOrderReq.StopEnum | StopDirection,
        stop_price: float,
        stop_price_type: AddOrderReq.StopPriceTypeEnum
        | TriggerPriceType = AddOrderReq.StopPriceTypeEnum.TRADE_PRICE,
        client_oid: str | None = None,
    ) -> OrderBase:
        """Place isolated reduce-only stop-loss, trailing or take-profit protection.

        The trigger and limit price are distinct. Trigger direction is explicit
        because stop loss and take profit use opposite directions for one side.
        Returns NEW on acknowledgement; consumers reconcile subsequent fills.
        """
        req = (
            AddOrderReqBuilder()
            .set_client_oid(client_oid or str(uuid4()))
            .set_symbol(symbol)
            .set_side(_kucoin_side(side))
            .set_type(AddOrderReq.TypeEnum.LIMIT)
            .set_size(int(size))
            .set_leverage(str(leverage))
            .set_price(str(price))
            .set_reduce_only(True)
            .set_close_order(False)
            .set_stop(_kucoin_stop(stop))
            .set_stop_price(str(stop_price))
            .set_stop_price_type(_kucoin_stop_price_type(stop_price_type))
            .build()
        )
        return self._submit_futures_order(req, requested_qty=size)

    def place_futures_stop_market_order(
        self,
        *,
        symbol: str,
        side: AddOrderReq.SideEnum | OrderSide,
        size: float,
        leverage: int,
        stop: AddOrderReq.StopEnum | StopDirection,
        stop_price: float,
        stop_price_type: AddOrderReq.StopPriceTypeEnum
        | TriggerPriceType = AddOrderReq.StopPriceTypeEnum.TRADE_PRICE,
        client_oid: str | None = None,
    ) -> OrderBase:
        """Place isolated reduce-only protection that closes at market on trigger.

        Returns NEW on acknowledgement; consumers reconcile subsequent fills.
        """
        req = (
            AddOrderReqBuilder()
            .set_client_oid(client_oid or str(uuid4()))
            .set_symbol(symbol)
            .set_side(_kucoin_side(side))
            .set_type(AddOrderReq.TypeEnum.MARKET)
            .set_size(int(size))
            .set_leverage(str(leverage))
            .set_reduce_only(True)
            .set_close_order(False)
            .set_stop(_kucoin_stop(stop))
            .set_stop_price(str(stop_price))
            .set_stop_price_type(_kucoin_stop_price_type(stop_price_type))
            .build()
        )
        return self._submit_futures_order(req, requested_qty=size)

    def place_futures_market_order(
        self,
        *,
        symbol: str,
        side: AddOrderReq.SideEnum | OrderSide,
        size: float,
        leverage: int,
        client_oid: str | None = None,
    ) -> OrderBase:
        """Place an isolated reduce-only market exit for the requested contracts.

        The returned status and fills come from a best-effort order detail lookup.
        """
        req = (
            AddOrderReqBuilder()
            .set_client_oid(client_oid or str(uuid4()))
            .set_symbol(symbol)
            .set_side(_kucoin_side(side))
            .set_type(AddOrderReq.TypeEnum.MARKET)
            .set_size(int(size))
            .set_leverage(str(leverage))
            .set_reduce_only(True)
            .set_close_order(False)
            .build()
        )
        return self._submit_futures_order(req, requested_qty=size)

    # DEPRECATED: compatibility only. AI agents and new code must use
    # place_futures_limit_order, place_futures_stop_limit_order,
    # place_futures_stop_market_order or place_futures_market_order instead.
    def place_futures_order(
        self,
        symbol: str,
        side: AddOrderReq.SideEnum,
        size: float,
        leverage: int = 2,
        order_type: OrderType = OrderType.limit,
        margin_mode: MarginModeName | None = "ISOLATED",
        reduce_only: bool = False,
        close_order: bool = False,
        price: float | None = None,
        stop: AddOrderReq.StopEnum | None = None,
        stop_price: float | None = None,
        stop_price_type: AddOrderReq.StopPriceTypeEnum | None = None,
        time_in_force: AddOrderReq.TimeInForceEnum | None = None,
        post_only: bool = False,
        client_oid: str | None = None,
    ) -> OrderBase:
        """Deprecated: use the explicit limit, stop-limit, stop-market or market method.

        Retains the original signature, including margin_mode, for backwards
        compatibility. The replacement methods always enforce ISOLATED margin.

        Conditional orders return NEW from the submission acknowledgement;
        the consumer must confirm status and fills through its order updates.

        Args:
            symbol: Futures contract symbol, e.g. "XBTUSDTM" or "BTC-USDT" depending on market.
            side: "buy" or "sell" (case-insensitive).
            size: Contract size (lot size) as float.
            price: Limit price as float; required for limit orders.
            leverage: Leverage multiplier.
            order_type: Internal OrderType (limit/market).
            margin_mode: Optional margin mode, "ISOLATED" or "CROSS".
            reduce_only: Optional reduce-only flag.
            close_order: Optional close-position flag.
            stop: Optional stop direction (DOWN/UP). Requires stop_price.
            stop_price: Optional stop trigger price. Required when stop is set.
            stop_price_type: Optional stop price type (TP/MP/IP). Defaults to
                last traded price (TP) for all conditional orders. An explicit
                value overrides the default. Has no effect without stop.
            post_only: Whether a limit order must rest as maker liquidity.
            client_oid: Caller-owned idempotency key; generated when omitted.
        """

        client_oid = client_oid or str(uuid4())

        if order_type == OrderType.limit:
            type_enum = AddOrderReq.TypeEnum.LIMIT
        else:
            type_enum = AddOrderReq.TypeEnum.MARKET

        builder = (
            AddOrderReqBuilder()
            .set_client_oid(client_oid)
            .set_symbol(symbol)
            .set_side(side)
            .set_type(type_enum)
        )

        if leverage is not None:
            builder = builder.set_leverage(str(leverage))

        if price is not None:
            builder = builder.set_price(str(price))

        builder = builder.set_size(int(size))

        if reduce_only is not None:
            builder = builder.set_reduce_only(reduce_only)

        if close_order is not None:
            builder = builder.set_close_order(close_order)

        if time_in_force is not None:
            builder = builder.set_time_in_force(time_in_force)

        if post_only:
            if order_type != OrderType.limit:
                raise ValueError("post_only is only valid for limit orders")
            builder = builder.set_post_only(True)

        # Optional stop-loss / take-profit trigger parameters
        if stop is not None:
            if stop_price is None:
                raise ValueError("stop_price must be provided when stop is set")
            if stop_price_type is None:
                stop_price_type = AddOrderReq.StopPriceTypeEnum.TRADE_PRICE
            builder = builder.set_stop(stop)
            builder = builder.set_stop_price(str(stop_price))
            builder = builder.set_stop_price_type(stop_price_type)

        return self._submit_futures_order(
            builder.build(), requested_qty=size, margin_mode=margin_mode
        )

    def _submit_futures_order(
        self,
        req: AddOrderReq,
        *,
        requested_qty: float,
        margin_mode: MarginModeName | None = "ISOLATED",
    ) -> OrderBase:
        """Submit a built SDK request and normalize acknowledgement or order details.

        Only the deprecated compatibility method overrides margin_mode. Explicit
        order methods always use the isolated default.
        """
        symbol, side, type_enum, client_oid = (
            req.symbol,
            req.side,
            req.type,
            req.client_oid,
        )
        if symbol is None or side is None or type_enum is None or client_oid is None:
            raise ValueError(
                "Futures request requires symbol, side, type and clientOid"
            )
        if margin_mode is not None:
            self.set_futures_margin_mode(
                symbol, SwitchMarginModeReq.MarginModeEnum[margin_mode]
            )

        stop_price = float(req.stop_price) if req.stop_price is not None else 0
        time_in_force = req.time_in_force
        try:
            order_resp = self.futures_order_api.add_order(req)
        except RestError as exc:
            if is_order_rejection(exc):
                raise KucoinOrderRejected(exc.response, str(exc)) from exc
            raise

        if not order_resp or not order_resp.order_id:
            raise RuntimeError(
                f"Order submission was not acknowledged for {symbol} (clientOid {client_oid})"
            )

        if req.stop is not None:
            # Conditional orders are acknowledged here; the consumer's order
            # updates owns all later lookups and fill confirmation. KuCoin may
            # not expose a newly accepted stop in its detail endpoint yet.
            return OrderBase(
                order_type=type_enum.value,
                time_in_force=(
                    time_in_force.value if time_in_force is not None else "GTC"
                ),
                timestamp=int(time() * 1000),
                order_id=order_resp.order_id,
                client_oid=client_oid,
                requested_qty=requested_qty,
                stop_price=stop_price,
                order_side=side.value,
                pair=symbol,
                qty=0,
                price=0,
                status=OrderStatus.NEW,
                deal_type=DealType.base_order,
            )

        # Small delay to allow order to be processed and show up in order details endpoint;
        sleep(5)
        try:
            # Fetch order details as source of truth for status/fills
            order_details = self.retrieve_order(order_resp.order_id)
            # status it he only enum field to help with db consistency
            status = OrderStatus.map_from_kucoin_status(order_details.status.value)
            filled_size = float(order_details.filled_size or 0)
            price_used = float(order_details.avg_deal_price or 0)
            # KuCoin's "done" also covers canceled remainders after a partial
            # fill (for example IOC exits). Only a fill covering the submitted
            # contract count is FILLED; retain actual qty/price on cancellation.
            if status == OrderStatus.FILLED and (
                filled_size <= 0 or (req.size is not None and filled_size < req.size)
            ):
                status = OrderStatus.CANCELED
            timestamp = order_details.created_at
            order_type_value = order_details.type.value
            time_in_force_value = order_details.time_in_force
            order_side_value = order_details.side.value

        except RestError as e:
            if float(e.response.code) == 100001:
                # Order not yet visible in details endpoint — fall back to
                # the request inputs we already have (do NOT touch order_details,
                # which is unbound here).
                status = OrderStatus.NEW
                filled_size = 0
                price_used = 0
                timestamp = int(time() * 1000)
                order_type_value = type_enum.value
                time_in_force_value = (
                    AddOrderReq.TimeInForceEnum.GOOD_TILL_CANCELED.value
                )
                order_side_value = side.value
            else:
                raise e

        return OrderBase(
            order_type=order_type_value,
            time_in_force=time_in_force_value,
            timestamp=timestamp,
            order_id=order_resp.order_id,
            client_oid=client_oid,
            requested_qty=requested_qty,
            stop_price=stop_price,
            order_side=order_side_value,
            pair=symbol,
            qty=filled_size,
            price=price_used,
            status=status,
            deal_type=DealType.base_order,
        )

    def get_futures_balance(self, fiat: str) -> GetFuturesAccountResp:
        """
        Get futures account balances.
        """
        req = GetFuturesAccountReqBuilder().set_currency(fiat).build()
        return self.futures_account_api.get_futures_account(req)

    def get_max_allowed_leverage(self, symbol: str, position_notional: float) -> int:
        """
        Returns the maximum leverage allowed for the given symbol
        based on intended position size.
        """

        # 1️⃣ Fetch risk limit tiers
        req = GetIsolatedMarginRiskLimitReqBuilder().set_symbol(symbol).build()
        tiers = self.futures_positions_api.get_isolated_margin_risk_limit(req)

        if not tiers.data:
            raise ValueError(f"No isolated margin risk tiers returned for {symbol}")

        # 2️⃣ Sort tiers by min risk limit ascending
        tiers_sorted: list[GetIsolatedMarginRiskLimitData] = sorted(
            tiers.data, key=lambda t: t.min_risk_limit or 0
        )

        # 3️⃣ Find the tier that matches the position size
        for tier in tiers_sorted:
            max_risk = Decimal(str(tier.max_risk_limit or 0))
            min_risk = Decimal(str(tier.min_risk_limit or 0))
            if min_risk <= position_notional <= max_risk:
                # Use initial_margin to compute max allowed leverage
                if tier.initial_margin:
                    max_leverage = int(Decimal("1") / Decimal(str(tier.initial_margin)))
                    return max_leverage
        # Fallback to last tier
        last_tier = tiers_sorted[-1]
        return int(Decimal("1") / Decimal(str(last_tier.initial_margin)))

    def batch_cancel_stop_loss_orders(self, so_ids: list[str]) -> BatchCancelOrdersResp:
        """
        Cancel multiple stop loss orders by their IDs.
        """
        req = BatchCancelOrdersReqBuilder().set_order_ids_list(so_ids).build()
        return self.futures_order_api.batch_cancel_orders(req)

    def get_fills(
        self,
        order_id: str | None = None,
        symbol: str | None = None,
        side: GetTradeHistoryReq.SideEnum | None = None,
        order_type: GetTradeHistoryReq.TypeEnum | None = None,
        trade_types: str | None = None,
        start_at: int | None = None,
        end_at: int | None = None,
        current_page: int | None = None,
        page_size: int | None = None,
    ) -> GetTradeHistoryResp:
        """Fetch trade fills via GET /api/v1/fills."""

        builder = GetTradeHistoryReqBuilder()

        if order_id is not None:
            builder = builder.set_order_id(order_id)
        if symbol is not None:
            builder = builder.set_symbol(symbol)
        if side is not None:
            builder = builder.set_side(side)
        if order_type is not None:
            builder = builder.set_type(order_type)
        if trade_types is not None:
            builder = builder.set_trade_types(trade_types)
        if start_at is not None:
            builder = builder.set_start_at(start_at)
        if end_at is not None:
            builder = builder.set_end_at(end_at)
        if current_page is not None:
            builder = builder.set_current_page(current_page)
        if page_size is not None:
            builder = builder.set_page_size(page_size)

        req = builder.build()
        response = self.futures_order_api.get_trade_history(req)
        # Some SDK responses retain the payload but omit the decoded items.
        if (
            response.items is None
            and response.common_response is not None
            and isinstance(response.common_response.data, dict)
        ):
            decoded = GetTradeHistoryResp.model_validate(response.common_response.data)
            decoded.common_response = response.common_response
            return decoded
        return response

    def get_open_interest(self, symbol: str) -> str:
        """
        Get the current open interest (in lots) for a futures symbol.

        KuCoin does not expose a dedicated /api/v1/contracts/openInterest
        endpoint.  Open interest is returned as part of the contract details
        from GET /api/v1/contracts/{symbol}, so this method wraps
        ``get_symbol_info`` and extracts the ``open_interest`` field.

        Args:
            symbol: Futures contract symbol, e.g. "XBTUSDTM".

        Returns:
            Open interest as a string representing lots.

        Raises:
            ValueError: If open interest data is not available for the symbol.
        """
        info = self.get_symbol_info(symbol)
        if info.open_interest is None:
            raise ValueError(f"open_interest not available for symbol {symbol}")
        return info.open_interest

    def get_deposit_history(
        self,
        currency: str | None = None,
        status: GetDepositHistoryReq.StatusEnum | None = None,
        start_at: int | None = None,
        end_at: int | None = None,
        current_page: int | None = None,
        page_size: int | None = None,
    ) -> GetDepositHistoryResp:
        """
        Get deposit history.

        Args:
            currency: Filter by currency (optional).
            status: Filter by status - PROCESSING, SUCCESS, or FAILURE (optional).
            start_at: Start time in milliseconds (optional).
            end_at: End time in milliseconds (optional).
            current_page: Current request page (optional).
            page_size: Number of results per request, min 10, max 500 (optional).

        Returns:
            GetDepositHistoryResp with paginated deposit history items.
        """
        builder = GetDepositHistoryReqBuilder()

        if currency is not None:
            builder = builder.set_currency(currency)
        if status is not None:
            builder = builder.set_status(status)
        if start_at is not None:
            builder = builder.set_start_at(start_at)
        if end_at is not None:
            builder = builder.set_end_at(end_at)
        if current_page is not None:
            builder = builder.set_current_page(current_page)
        if page_size is not None:
            builder = builder.set_page_size(page_size)

        req = builder.build()
        return self.deposit_api.get_deposit_history(req)

    # ------------------------------------------------------------------
    # FuturesExchange interface: exchange-neutral views of the SDK calls above.
    # The SDK-typed methods stay for existing callers.
    # ------------------------------------------------------------------
    def get_contract_spec(self, symbol: str) -> ContractSpec:
        info = self.get_symbol_info(symbol)
        if info.is_inverse:
            raise NotImplementedError(
                f"KuCoin {symbol} is an inverse contract; only linear is supported"
            )
        return ContractSpec(
            symbol=symbol,
            settle_currency=info.settle_currency or "",
            multiplier=abs(float(info.multiplier or 0)),
            lot_size=float(info.lot_size or 0),
            # KuCoin has no separate minimum: one lot is the smallest order.
            min_size=float(info.lot_size or 0),
            tick_size=float(info.tick_size or 0),
            max_leverage=int(info.max_leverage) if info.max_leverage else None,
            maker_fee_rate=(
                float(info.maker_fee_rate) if info.maker_fee_rate is not None else None
            ),
            taker_fee_rate=(
                float(info.taker_fee_rate) if info.taker_fee_rate is not None else None
            ),
        )

    def get_order_book(self, symbol: str, depth: int = 20) -> OrderBookSnapshot:
        # KuCoin serves the part order book in two sizes only.
        size = "20" if depth <= 20 else "100"
        req = GetPartOrderBookReqBuilder().set_symbol(symbol).set_size(size).build()
        book = self.futures_market_api.get_part_order_book(req)
        return OrderBookSnapshot(
            symbol=symbol,
            bids=[(float(level[0]), float(level[1])) for level in book.bids or []][
                :depth
            ],
            asks=[(float(level[0]), float(level[1])) for level in book.asks or []][
                :depth
            ],
            timestamp=int(book.ts or 0) // 1_000_000,
        )

    def get_balance(self, currency: str) -> FuturesBalance:
        account = self.get_futures_balance(currency)
        return FuturesBalance(
            currency=currency,
            available=float(account.available_balance or 0),
            equity=float(account.account_equity or 0),
        )

    @staticmethod
    def _normalize_position(
        data: GetPositionDetailsResp | GetPositionListData,
    ) -> FuturesPosition | None:
        if data.is_open is False:
            return None
        if data.current_qty is None or data.symbol is None:
            # None from get_position means "flat, confirmed"; a payload
            # without a quantity is not that.
            raise ValueError(
                f"KuCoin sent a position without current_qty or symbol: {data!r}"
            )
        quantity = float(data.current_qty)
        if quantity == 0:
            return None
        return FuturesPosition(
            symbol=data.symbol,
            side=Position.long if quantity > 0 else Position.short,
            quantity=abs(quantity),
            entry_price=float(data.avg_entry_price or 0),
            mark_price=float(data.mark_price) if data.mark_price else None,
            leverage=float(data.real_leverage) if data.real_leverage else None,
            liquidation_price=(
                float(data.liquidation_price) if data.liquidation_price else None
            ),
            unrealised_pnl=(
                float(data.unrealised_pnl) if data.unrealised_pnl is not None else None
            ),
            opened_at=int(data.opening_timestamp) if data.opening_timestamp else None,
            commission=(
                float(data.current_comm) if data.current_comm is not None else None
            ),
        )

    def get_position(self, symbol: str) -> FuturesPosition | None:
        return self._normalize_position(self.get_futures_position(symbol))

    def list_positions(self, currency: str) -> list[FuturesPosition]:
        positions = (
            self._normalize_position(data)
            for data in self.get_futures_positions(currency)
            if data.is_open is False or data.current_qty is not None
        )
        return [position for position in positions if position is not None]

    def get_order(
        self,
        symbol: str,
        order_id: str | None = None,
        client_oid: str | None = None,
    ) -> ExchangeOrder | None:
        """KuCoin looks orders up by id alone; `symbol` is only a fallback
        when the payload has none. `exchange_status` keeps KuCoin's own word
        (open or done): `done` covers filled, cancelled and a fill KuCoin has
        not reported yet, which `cancel_requested` and `filled_size` tell
        apart."""
        if order_id is None and client_oid is None:
            raise ValueError("order_id or client_oid is required")
        try:
            if order_id is not None:
                details = self.retrieve_order(order_id)
            else:
                assert client_oid is not None
                details = self.retrieve_order_by_client_oid(client_oid)
        except RestError as exc:
            if not is_order_not_found(exc):
                raise
            if order_id is not None or client_oid is None:
                return None
            return self._find_by_client_oid(symbol, client_oid)
        if not details.id:
            # A missing id is not "not found": the caller must not record it.
            raise ValueError(f"KuCoin sent an order without an id: {details!r}")
        status = OrderStatus.map_from_kucoin_status(details.status.value)
        filled_size = float(details.filled_size or 0)
        size = float(details.size or 0)
        # "done" also covers a canceled remainder after a partial fill.
        if status == OrderStatus.FILLED and (filled_size <= 0 or filled_size < size):
            status = OrderStatus.CANCELED
        return ExchangeOrder(
            order_id=str(details.id),
            client_oid=details.client_oid,
            symbol=details.symbol or symbol,
            side=OrderSide(details.side.value.upper()),
            order_type=details.type.value,
            status=status,
            size=size,
            filled_size=filled_size,
            avg_price=float(details.avg_deal_price or 0),
            price=float(details.price or 0),
            reduce_only=bool(details.reduce_only),
            time_in_force=str(details.time_in_force or "GTC"),
            # KuCoin sends "stop": "" on a plain order.
            is_conditional=bool(details.stop and details.stop.value),
            trigger_price=float(details.stop_price or 0),
            created_at=int(details.created_at or 0),
            updated_at=int(details.updated_at or 0),
            exchange_status=details.status.value,
            is_active=details.is_active,
            triggered=details.stop_triggered,
            cancel_requested=details.cancel_exist,
            closed_at=int(details.end_at) if details.end_at else None,
        )

    def _find_by_client_oid(self, symbol: str, client_oid: str) -> ExchangeOrder | None:
        """KuCoin's client id lookup can miss an order that exists: a resting
        stop, or an order that has triggered or finished. Search the stop
        list, then the active and finished orders, and read a match by id."""
        stop = next(
            (
                order
                for order in self.list_protective_orders(symbol)
                if order.client_oid == client_oid
            ),
            None,
        )
        if stop is not None:
            # An untriggered stop is still resting: nothing has filled yet.
            return ExchangeOrder(
                order_id=stop.order_id,
                client_oid=stop.client_oid,
                symbol=stop.symbol,
                side=stop.side,
                order_type="market" if stop.limit_price is None else "limit",
                status=OrderStatus.NEW,
                size=stop.size or 0,
                price=stop.limit_price or 0,
                reduce_only=bool(stop.reduce_only),
                is_conditional=True,
                trigger_price=stop.trigger_price,
                created_at=stop.created_at,
                exchange_status="open",
                is_active=True,
                triggered=False,
            )
        for status in (
            GetOrderListReq.StatusEnum.ACTIVE,
            GetOrderListReq.StatusEnum.DONE,
        ):
            page = 1
            while page <= MAX_ORDER_LIST_PAGES:
                request = (
                    GetOrderListReqBuilder()
                    .set_symbol(symbol)
                    .set_status(status)
                    .set_current_page(page)
                    .set_page_size(100)
                    .build()
                )
                history = self.futures_order_api.get_order_list(request)
                match = next(
                    (
                        row
                        for row in history.items or []
                        if row.client_oid == client_oid and row.id
                    ),
                    None,
                )
                if match is not None:
                    return self.get_order(symbol, order_id=str(match.id))
                if page >= (history.total_page or 1):
                    break
                page += 1
        return None

    def list_fills(
        self,
        symbol: str,
        order_id: str | None = None,
        *,
        start_at: int | None = None,
        end_at: int | None = None,
    ) -> list[Fill]:
        """Fills of one order, or of the symbol in a time window (ms). KuCoin
        can ignore the window when an order id is set, so the window is also
        checked here, on every page."""
        fills: dict[str, Fill] = {}
        page = 1
        while True:
            response = self.get_fills(
                order_id=order_id,
                symbol=symbol,
                start_at=start_at,
                end_at=end_at,
                current_page=page,
                page_size=100,
            )
            for fill in response.items or []:
                if order_id is not None and str(fill.order_id) != order_id:
                    continue
                if fill.trade_id is None or fill.order_id is None or fill.side is None:
                    raise ValueError(f"KuCoin sent an incomplete fill: {fill!r}")
                # trade_time is in nanoseconds
                fill_time = (
                    int(fill.trade_time) // 1_000_000
                    if fill.trade_time
                    else int(fill.created_at or 0)
                )
                if (start_at is not None and fill_time < start_at) or (
                    end_at is not None and fill_time > end_at
                ):
                    continue
                fills[str(fill.trade_id)] = Fill(
                    order_id=str(fill.order_id),
                    trade_id=str(fill.trade_id),
                    symbol=fill.symbol or symbol,
                    side=OrderSide(str(getattr(fill.side, "value", fill.side)).upper()),
                    size=float(fill.size or 0),
                    price=float(fill.price or 0),
                    fee=float(fill.fee or 0),
                    time=fill_time,
                    order_type=(
                        str(getattr(fill.order_type, "value", fill.order_type))
                        if fill.order_type is not None
                        else None
                    ),
                )
            if not response.items or page >= (response.total_page or 1):
                break
            page += 1
        return list(fills.values())

    def list_protective_orders(self, symbol: str) -> list[ProtectiveOrder]:
        orders: list[ProtectiveOrder] = []
        for item in self.get_all_stop_loss_orders(symbol):
            stop = str(getattr(item.stop, "value", item.stop or ""))
            if not stop or not item.id or item.side is None:
                continue
            is_market = str(getattr(item.type, "value", item.type)).lower() == "market"
            orders.append(
                ProtectiveOrder(
                    order_id=str(item.id),
                    client_oid=item.client_oid,
                    symbol=symbol,
                    # The SDK types the stop list's side as a plain string.
                    side=OrderSide(str(getattr(item.side, "value", item.side)).upper()),
                    size=float(item.size) if item.size is not None else None,
                    trigger_price=float(item.stop_price or 0),
                    trigger_direction=StopDirection(stop.upper()),
                    limit_price=None if is_market else float(item.price or 0),
                    reduce_only=item.reduce_only,
                    created_at=int(item.created_at or 0),
                )
            )
        return orders

    def cancel_order(self, symbol: str, order_id: str) -> bool:
        """True when KuCoin acknowledged the cancel. `symbol` is unused:
        KuCoin cancels by id alone."""
        response = self.cancel_futures_order(order_id)
        return order_id in (response.cancelled_order_ids or [])

    def cancel_protective_orders(self, symbol: str, order_ids: list[str]) -> list[str]:
        """The ids KuCoin acknowledged (code 200). `symbol` is unused: KuCoin
        cancels by id alone."""
        if not order_ids:
            return []
        response = self.batch_cancel_stop_loss_orders(order_ids)
        return [
            str(item.order_id)
            for item in response.data or []
            if item.order_id is not None and str(item.code) == "200"
        ]
