"""KucoinFutures serves the exchange-neutral FuturesExchange interface.

The SDK-typed methods keep working; these tests cover the neutral inputs and
the normalized outputs that deal logic reads.
"""

from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

import pytest
from kucoin_universal_sdk.generate.futures.order import (
    AddOrderReq,
    BatchCancelOrdersResp,
    CancelOrderByIdResp,
    GetOrderByOrderIdResp,
    GetOrderListResp,
    GetStopOrderListItems,
    GetTradeHistoryResp,
)
from kucoin_universal_sdk.generate.futures.positions import (
    GetPositionDetailsResp,
    GetPositionListData,
)
from kucoin_universal_sdk.model.common import RestError

from pybinbot import (
    KucoinFutures,
    KucoinOrderRejected,
    OrderRejected,
    OrderSide,
    OrderStatus,
    Position,
    StopDirection,
    TimeInForce,
    TriggerPriceType,
)


@pytest.fixture
def api() -> Any:
    client: Any = object.__new__(KucoinFutures)
    client.set_futures_margin_mode = Mock()
    client.futures_order_api = SimpleNamespace(
        add_order=Mock(return_value=SimpleNamespace(order_id="exchange-order"))
    )
    client.retrieve_order = Mock(
        return_value=SimpleNamespace(
            status=SimpleNamespace(value="open"),
            filled_size="0",
            avg_deal_price="0",
            created_at=1000,
            type=AddOrderReq.TypeEnum.LIMIT,
            time_in_force="GTC",
            side=AddOrderReq.SideEnum.SELL,
        )
    )
    return client


def submitted(api: Any) -> AddOrderReq:
    return api.futures_order_api.add_order.call_args.args[0]


# Payloads as KuCoin sends them (camelCase JSON), read through the SDK's own
# models so the tests see the same types the adapter does in production.
def position_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "symbol": "XBTUSDTM",
        "isOpen": True,
        "currentQty": -4,
        "avgEntryPrice": 100.0,
        "markPrice": 99.0,
        "realLeverage": 2.5,
        "liquidationPrice": 130.0,
        "unrealisedPnl": 1.0,
        "openingTimestamp": 5000,
        "currentComm": 0.06,
    }
    payload.update(overrides)
    return payload


def order_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": "o1",
        "clientOid": "c1",
        "symbol": "XBTUSDTM",
        "status": "done",
        "filledSize": 2,
        "size": 5,
        "avgDealPrice": "100",
        "price": "100",
        "side": "sell",
        "type": "limit",
        "reduceOnly": True,
        "timeInForce": "IOC",
        # KuCoin sends an empty stop on a plain order.
        "stop": "",
        "createdAt": 1,
        "updatedAt": 2,
        "isActive": False,
        "cancelExist": True,
        "stopTriggered": False,
        "endAt": 3,
    }
    payload.update(overrides)
    return payload


def stop_item(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": "s1",
        "clientOid": "c",
        "side": "sell",
        "size": 5,
        "stop": "down",
        "stopPrice": "95",
        "price": "94",
        "type": "limit",
        "reduceOnly": True,
        "createdAt": 7,
    }
    payload.update(overrides)
    return payload


def fill_item(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "tradeId": "t1",
        "orderId": "o1",
        "symbol": "XBTUSDTM",
        "side": "buy",
        "size": 2,
        "price": "100",
        "fee": "0.1",
        "tradeTime": 1_700_000_000_000_000_000,
        "orderType": "market",
    }
    payload.update(overrides)
    return payload


def kucoin_error(code: str, message: str) -> RestError:
    return RestError(
        SimpleNamespace(code=code, message=message),  # type: ignore[arg-type]
        message,
    )


class TestNeutralOrderInputs:
    def test_limit_order_accepts_neutral_enums(self, api: Any) -> None:
        with patch("pybinbot.apis.kucoin.futures.sleep"):
            api.place_futures_limit_order(
                symbol="XBTUSDTM",
                side=OrderSide.sell,
                size=3,
                leverage=2,
                price=100,
                reduce_only=True,
                time_in_force=TimeInForce.ioc,
            )

        req = submitted(api)
        assert req.side == AddOrderReq.SideEnum.SELL
        assert req.time_in_force == AddOrderReq.TimeInForceEnum.IMMEDIATE_OR_CANCEL

    def test_fok_is_not_supported_on_kucoin(self, api: Any) -> None:
        with pytest.raises(NotImplementedError, match="FOK"):
            api.place_futures_limit_order(
                symbol="XBTUSDTM",
                side=OrderSide.sell,
                size=3,
                leverage=2,
                price=100,
                time_in_force=TimeInForce.fok,
            )

        api.futures_order_api.add_order.assert_not_called()

    @pytest.mark.parametrize(
        "stop_price_type,expected",
        [
            (TriggerPriceType.trade_price, AddOrderReq.StopPriceTypeEnum.TRADE_PRICE),
            (TriggerPriceType.mark_price, AddOrderReq.StopPriceTypeEnum.MARK_PRICE),
            (TriggerPriceType.index_price, AddOrderReq.StopPriceTypeEnum.INDEX_PRICE),
        ],
    )
    def test_stop_orders_accept_neutral_enums(
        self,
        api: Any,
        stop_price_type: TriggerPriceType,
        expected: AddOrderReq.StopPriceTypeEnum,
    ) -> None:
        api.place_futures_stop_limit_order(
            symbol="XBTUSDTM",
            side=OrderSide.sell,
            size=3,
            leverage=2,
            price=99,
            stop=StopDirection.down,
            stop_price=100,
            stop_price_type=stop_price_type,
        )

        req = submitted(api)
        assert req.side == AddOrderReq.SideEnum.SELL
        assert req.stop == AddOrderReq.StopEnum.DOWN
        assert req.stop_price_type == expected

    def test_stop_market_and_market_accept_neutral_enums(self, api: Any) -> None:
        api.place_futures_stop_market_order(
            symbol="XBTUSDTM",
            side=OrderSide.buy,
            size=3,
            leverage=2,
            stop=StopDirection.up,
            stop_price=100,
        )
        stop_req = submitted(api)
        with patch("pybinbot.apis.kucoin.futures.sleep"):
            api.place_futures_market_order(
                symbol="XBTUSDTM", side=OrderSide.buy, size=3, leverage=2
            )
        market_req = submitted(api)

        assert stop_req.side == AddOrderReq.SideEnum.BUY
        assert stop_req.stop == AddOrderReq.StopEnum.UP
        assert market_req.side == AddOrderReq.SideEnum.BUY

    def test_sdk_enums_still_work(self, api: Any) -> None:
        api.place_futures_stop_limit_order(
            symbol="XBTUSDTM",
            side=AddOrderReq.SideEnum.SELL,
            size=3,
            leverage=2,
            price=99,
            stop=AddOrderReq.StopEnum.DOWN,
            stop_price=100,
        )

        req = submitted(api)
        assert req.side == AddOrderReq.SideEnum.SELL
        assert req.stop == AddOrderReq.StopEnum.DOWN
        assert req.stop_price_type == AddOrderReq.StopPriceTypeEnum.TRADE_PRICE


class TestNormalizedViews:
    def test_contract_spec(self, api: Any) -> None:
        api.get_symbol_info = Mock(
            return_value=SimpleNamespace(
                is_inverse=False,
                settle_currency="USDT",
                multiplier=0.001,
                lot_size=1,
                tick_size=0.1,
                max_leverage=100,
                maker_fee_rate=0.0002,
                taker_fee_rate=0.0006,
            )
        )

        spec = api.get_contract_spec("XBTUSDTM")

        assert spec.multiplier == 0.001
        assert spec.min_size == 1
        assert spec.max_leverage == 100
        assert spec.taker_fee_rate == 0.0006
        assert spec.maker_fee_rate == 0.0002

    def test_inverse_contract_is_rejected(self, api: Any) -> None:
        api.get_symbol_info = Mock(return_value=SimpleNamespace(is_inverse=True))

        with pytest.raises(NotImplementedError):
            api.get_contract_spec("XBTUSDM")

    def test_short_position(self, api: Any) -> None:
        api.get_futures_position = Mock(
            return_value=GetPositionDetailsResp.from_dict(position_payload())
        )

        position = api.get_position("XBTUSDTM")

        assert position.side == Position.short
        assert position.quantity == 4
        assert position.entry_price == 100
        assert position.commission == 0.06

    def test_closed_position_is_none(self, api: Any) -> None:
        api.get_futures_position = Mock(
            return_value=GetPositionDetailsResp.from_dict(
                position_payload(isOpen=False, currentQty=0)
            )
        )

        assert api.get_position("XBTUSDTM") is None

    def test_position_without_a_quantity_is_not_read_as_flat(self, api: Any) -> None:
        payload = position_payload()
        del payload["currentQty"]
        api.get_futures_position = Mock(
            return_value=GetPositionDetailsResp.from_dict(payload)
        )

        # None means "flat, confirmed"; a payload without a quantity is not.
        with pytest.raises(ValueError, match="current_qty"):
            api.get_position("XBTUSDTM")

    def test_list_positions_drops_flat_rows(self, api: Any) -> None:
        no_quantity = position_payload(symbol="SOLUSDTM")
        del no_quantity["currentQty"]
        api.get_futures_positions = Mock(
            return_value=[
                GetPositionListData.from_dict(position_payload(currentQty=2)),
                GetPositionListData.from_dict(
                    position_payload(symbol="ETHUSDTM", isOpen=False, currentQty=0)
                ),
                GetPositionListData.from_dict(no_quantity),
            ]
        )

        positions = api.list_positions("USDT")

        assert [p.symbol for p in positions] == ["XBTUSDTM"]
        assert positions[0].side == Position.long

    def test_balance(self, api: Any) -> None:
        api.get_futures_balance = Mock(
            return_value=SimpleNamespace(available_balance=40.0, account_equity=55.0)
        )

        balance = api.get_balance("USDT")

        assert (balance.available, balance.equity) == (40.0, 55.0)

    def test_get_order_maps_status_and_partial_cancel(self, api: Any) -> None:
        api.retrieve_order = Mock(
            return_value=GetOrderByOrderIdResp.from_dict(order_payload())
        )

        order = api.get_order("XBTUSDTM", order_id="o1")

        # "done" with an unfilled remainder is a cancel, not a fill.
        assert order.status == OrderStatus.CANCELED
        assert order.filled_size == 2
        assert order.side == OrderSide.sell
        assert not order.is_conditional

    def test_get_order_keeps_kucoin_facts_for_exact_rules(self, api: Any) -> None:
        api.retrieve_order = Mock(
            return_value=GetOrderByOrderIdResp.from_dict(
                order_payload(
                    filledSize=0,
                    stop="down",
                    stopPrice="95",
                    stopTriggered=True,
                )
            )
        )

        order = api.get_order("XBTUSDTM", order_id="o1")

        # Deal rules read KuCoin's own word: "done" with no fill and no
        # cancel request can be a fill KuCoin has not reported yet.
        assert order.exchange_status == "done"
        assert order.is_active is False
        assert order.cancel_requested is True
        assert order.triggered is True
        assert order.closed_at == 3
        assert order.is_conditional
        assert order.trigger_price == 95

    def test_full_fill_is_filled(self, api: Any) -> None:
        api.retrieve_order = Mock(
            return_value=GetOrderByOrderIdResp.from_dict(
                order_payload(filledSize=5, cancelExist=False)
            )
        )

        order = api.get_order("XBTUSDTM", order_id="o1")

        assert order.status == OrderStatus.FILLED
        assert order.cancel_requested is False

    def test_an_order_without_an_id_raises(self, api: Any) -> None:
        payload = order_payload()
        del payload["id"]
        api.retrieve_order = Mock(return_value=GetOrderByOrderIdResp.from_dict(payload))

        with pytest.raises(ValueError, match="without an id"):
            api.get_order("XBTUSDTM", order_id="o1")

    def test_unknown_order_is_none(self, api: Any) -> None:
        api.retrieve_order = Mock(
            side_effect=kucoin_error("100001", "error.getOrder.orderNotExist")
        )

        assert api.get_order("XBTUSDTM", order_id="missing") is None

    def test_a_bare_100001_is_not_a_missing_order(self, api: Any) -> None:
        # KuCoin also uses 100001 for invalid parameters.
        api.retrieve_order = Mock(side_effect=kucoin_error("100001", "Parameter error"))

        with pytest.raises(RestError):
            api.get_order("XBTUSDTM", order_id="o1")

    def test_a_client_id_miss_finds_the_resting_stop(self, api: Any) -> None:
        api.retrieve_order_by_client_oid = Mock(
            side_effect=kucoin_error("100001", "order not exist")
        )
        api.get_all_stop_loss_orders = Mock(
            return_value=[GetStopOrderListItems.from_dict(stop_item(clientOid="tp"))]
        )

        order = api.get_order("XBTUSDTM", client_oid="tp")

        assert (order.order_id, order.status, order.is_conditional) == (
            "s1",
            OrderStatus.NEW,
            True,
        )
        assert order.trigger_price == 95

    def test_a_client_id_miss_finds_a_finished_order_by_id(self, api: Any) -> None:
        api.retrieve_order_by_client_oid = Mock(
            side_effect=kucoin_error("100001", "order not exist")
        )
        api.get_all_stop_loss_orders = Mock(return_value=[])
        listed = GetOrderListResp.from_dict(
            {"totalPage": 1, "items": [{"id": "o7", "clientOid": "tp"}]}
        )
        empty = GetOrderListResp.from_dict({"totalPage": 1, "items": []})
        api.futures_order_api = SimpleNamespace(
            get_order_list=Mock(side_effect=[empty, listed])
        )
        api.retrieve_order = Mock(
            return_value=GetOrderByOrderIdResp.from_dict(
                order_payload(id="o7", clientOid="tp")
            )
        )

        order = api.get_order("XBTUSDTM", client_oid="tp")

        assert order.order_id == "o7"
        api.retrieve_order.assert_called_once_with("o7")
        statuses = [
            call.args[0].status.value
            for call in api.futures_order_api.get_order_list.call_args_list
        ]
        assert statuses == ["active", "done"]

    def test_a_client_id_nowhere_is_none(self, api: Any) -> None:
        api.retrieve_order_by_client_oid = Mock(
            side_effect=kucoin_error("100001", "order not exist")
        )
        api.get_all_stop_loss_orders = Mock(return_value=[])
        empty = GetOrderListResp.from_dict({"totalPage": 1, "items": []})
        api.futures_order_api = SimpleNamespace(get_order_list=Mock(return_value=empty))

        assert api.get_order("XBTUSDTM", client_oid="tp") is None

    def test_a_refused_order_is_an_order_rejection(self, api: Any) -> None:
        api.futures_order_api.add_order = Mock(
            side_effect=kucoin_error("300009", "No open positions to close")
        )

        with pytest.raises(KucoinOrderRejected) as caught:
            api.place_futures_market_order(
                symbol="XBTUSDTM", side=OrderSide.sell, size=1, leverage=2
            )

        assert isinstance(caught.value, OrderRejected)
        assert isinstance(caught.value, RestError)

    def test_a_repeated_client_id_is_not_an_order_rejection(self, api: Any) -> None:
        # The first order with that id may exist and may still fill.
        api.futures_order_api.add_order = Mock(
            side_effect=kucoin_error("300018", "clientOid is repeated")
        )

        with pytest.raises(RestError) as caught:
            api.place_futures_market_order(
                symbol="XBTUSDTM",
                side=OrderSide.sell,
                size=1,
                leverage=2,
                client_oid="same-id",
            )

        assert not isinstance(caught.value, OrderRejected)
        assert str(caught.value.response.code) == "300018"

    def test_a_server_error_is_not_an_order_rejection(self, api: Any) -> None:
        api.futures_order_api.add_order = Mock(
            side_effect=kucoin_error("500000", "Internal error")
        )

        with pytest.raises(RestError) as caught:
            api.place_futures_market_order(
                symbol="XBTUSDTM", side=OrderSide.sell, size=1, leverage=2
            )

        assert not isinstance(caught.value, OrderRejected)

    def test_protective_orders_read_real_kucoin_stop_list_items(self, api: Any) -> None:
        api.get_all_stop_loss_orders = Mock(
            return_value=[
                GetStopOrderListItems.from_dict(stop_item()),
                GetStopOrderListItems.from_dict(
                    stop_item(id="s2", type="market", price=None, stop="up")
                ),
                GetStopOrderListItems.from_dict(stop_item(id="s3", reduceOnly=False)),
                GetStopOrderListItems.from_dict(stop_item(id="s4", size=None)),
                GetStopOrderListItems.from_dict(stop_item(id="s5", stop="")),
            ]
        )

        orders = {o.order_id: o for o in api.list_protective_orders("XBTUSDTM")}

        # Every resting trigger order is listed; callers check reduce_only.
        assert set(orders) == {"s1", "s2", "s3", "s4"}
        assert orders["s1"].side == OrderSide.sell
        assert orders["s1"].trigger_direction == StopDirection.down
        assert orders["s1"].limit_price == 94
        assert orders["s1"].size == 5
        assert orders["s1"].reduce_only is True
        assert orders["s2"].trigger_direction == StopDirection.up
        assert orders["s2"].limit_price is None
        assert orders["s3"].reduce_only is False
        assert orders["s4"].size is None

    def test_cancels_report_kucoin_acknowledgements(self, api: Any) -> None:
        api.cancel_futures_order = Mock(
            return_value=CancelOrderByIdResp.from_dict({"cancelledOrderIds": ["o1"]})
        )
        api.batch_cancel_stop_loss_orders = Mock(
            return_value=BatchCancelOrdersResp.from_dict(
                [
                    {"orderId": "s1", "code": "200"},
                    {"orderId": "s2", "code": "100004", "msg": "order not exist"},
                ]
            )
        )

        assert api.cancel_order("XBTUSDTM", "o1") is True
        assert api.cancel_order("XBTUSDTM", "o2") is False
        assert api.cancel_protective_orders("XBTUSDTM", ["s1", "s2"]) == ["s1"]

        # KuCoin cancels by id alone, so the symbol is not sent.
        api.cancel_futures_order.assert_called_with("o2")
        api.batch_cancel_stop_loss_orders.assert_called_once_with(["s1", "s2"])

    def test_no_protective_ids_sends_no_cancel(self, api: Any) -> None:
        api.batch_cancel_stop_loss_orders = Mock()

        assert api.cancel_protective_orders("XBTUSDTM", []) == []
        api.batch_cancel_stop_loss_orders.assert_not_called()

    def test_fills_by_symbol_and_time_window(self, api: Any) -> None:
        # One second either side of the fills' trade time (ms).
        window_start, window_end = 1_699_999_999_000, 1_700_000_001_000
        api.get_fills = Mock(
            side_effect=[
                GetTradeHistoryResp.from_dict(
                    {"currentPage": 1, "totalPage": 2, "items": [fill_item()]}
                ),
                GetTradeHistoryResp.from_dict(
                    {
                        "currentPage": 2,
                        "totalPage": 2,
                        "items": [fill_item(tradeId="t2", orderId="o2", side="sell")],
                    }
                ),
            ]
        )

        fills = api.list_fills("XBTUSDTM", start_at=window_start, end_at=window_end)

        assert [(f.order_id, f.trade_id, f.side) for f in fills] == [
            ("o1", "t1", OrderSide.buy),
            ("o2", "t2", OrderSide.sell),
        ]
        # trade_time is in nanoseconds; Fill.time is in milliseconds.
        assert fills[0].time == 1_700_000_000_000
        assert fills[0].order_type == "market"
        api.get_fills.assert_called_with(
            order_id=None,
            symbol="XBTUSDTM",
            start_at=window_start,
            end_at=window_end,
            current_page=2,
            page_size=100,
        )

    def test_order_fills_outside_the_window_are_dropped(self, api: Any) -> None:
        # KuCoin can ignore the window when an order id is set.
        api.get_fills = Mock(
            side_effect=[
                GetTradeHistoryResp.from_dict(
                    {
                        "currentPage": 1,
                        "totalPage": 2,
                        "items": [fill_item(tradeTime=3_000_000_000)],
                    }
                ),
                GetTradeHistoryResp.from_dict(
                    {
                        "currentPage": 2,
                        "totalPage": 2,
                        "items": [fill_item(tradeId="t2", tradeTime=1_000_000_000)],
                    }
                ),
            ]
        )

        fills = api.list_fills("XBTUSDTM", "o1", start_at=500, end_at=2000)

        # Page 1 is all outside the window; page 2 is still read.
        assert [(f.trade_id, f.time) for f in fills] == [("t2", 1000)]

    def test_an_incomplete_fill_raises(self, api: Any) -> None:
        item = fill_item()
        del item["tradeId"]
        api.get_fills = Mock(
            return_value=GetTradeHistoryResp.from_dict(
                {"currentPage": 1, "totalPage": 1, "items": [item]}
            )
        )

        with pytest.raises(ValueError, match="incomplete fill"):
            api.list_fills("XBTUSDTM", order_id="o1")
