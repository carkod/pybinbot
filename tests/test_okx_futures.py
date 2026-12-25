"""OKX futures client: sizing, order shape, conditional orders and state.

The SDK objects are faked with raw OKX-shaped dicts. No request leaves the
machine.
"""

from types import SimpleNamespace
from time import time
from typing import Any
from unittest.mock import Mock, patch

import pytest

from pybinbot import OkxOrderRejected, OrderRejected
from pybinbot import (
    FuturesExchange,
    KucoinFutures,
    OkxAccountErrors,
    OkxErrors,
    OkxFutures,
    OkxRest,
    OrderSide,
    OrderStatus,
    Position,
    StopDirection,
    TimeInForce,
    TriggerPriceType,
)

SYMBOL = "BTC-USDC-SWAP"
INSTRUMENT = {
    "instId": SYMBOL,
    "ctType": "linear",
    "settleCcy": "USDC",
    "ctVal": "0.01",
    "ctMult": "1",
    "lotSz": "1",
    "minSz": "1",
    "tickSz": "0.1",
    "lever": "50",
}


def ok(data: list[Any] | None = None) -> dict[str, Any]:
    return {"code": "0", "msg": "", "data": data or []}


def failed(code: str, message: str = "") -> dict[str, Any]:
    return {"code": code, "msg": message, "data": []}


def normal_order(**overrides: Any) -> dict[str, Any]:
    row = {
        "ordId": "111",
        "clOrdId": "abc",
        "instId": SYMBOL,
        "side": "buy",
        "ordType": "limit",
        "state": "live",
        "sz": "5",
        "accFillSz": "0",
        "avgPx": "",
        "px": "100",
        "reduceOnly": "false",
        "cTime": "1000",
        "uTime": "1000",
    }
    row.update(overrides)
    return row


@pytest.fixture
def api() -> Any:
    client: Any = object.__new__(OkxFutures)
    client.rate_limiter = SimpleNamespace(wait=lambda: None)
    client._specs = {}
    client._net_mode_verified = False
    client.public_api = SimpleNamespace(
        get_instruments=Mock(return_value=ok([INSTRUMENT])),
        get_mark_price=Mock(return_value=ok([{"markPx": "100"}])),
    )
    client.account_api = SimpleNamespace(
        get_account_config=Mock(return_value=ok([{"posMode": "net_mode"}])),
        set_leverage=Mock(return_value=ok([{"lever": "3"}])),
        get_positions=Mock(return_value=ok([])),
        get_account_balance=Mock(return_value=ok([])),
    )
    client.trade_api = SimpleNamespace(
        place_order=Mock(return_value=ok([{"ordId": "111", "sCode": "0"}])),
        place_algo_order=Mock(return_value=ok([{"algoId": "777", "sCode": "0"}])),
        get_order=Mock(return_value=ok([normal_order()])),
        get_algo_order_details=Mock(return_value=ok([])),
        get_fills=Mock(return_value=ok([])),
        get_fills_history=Mock(return_value=ok([])),
        order_algos_list=Mock(return_value=ok([])),
        get_order_list=Mock(return_value=ok([])),
        cancel_order=Mock(return_value=ok([{"ordId": "111"}])),
        cancel_multiple_orders=Mock(return_value=ok([])),
        cancel_algo_order=Mock(return_value=ok([])),
    )
    client.market_api = SimpleNamespace(get_history_candlesticks=Mock())
    return client


class TestContractSpec:
    def test_multiplier_is_contract_value_times_multiplier(self, api: Any) -> None:
        instrument = {**INSTRUMENT, "ctVal": "0.01", "ctMult": "2"}
        api.public_api.get_instruments.return_value = ok([instrument])

        spec = api.get_contract_spec(SYMBOL)

        assert spec.multiplier == pytest.approx(0.02)
        assert spec.settle_currency == "USDC"
        assert spec.max_leverage == 50

    def test_inverse_contracts_are_rejected(self, api: Any) -> None:
        api.public_api.get_instruments.return_value = ok(
            [{**INSTRUMENT, "ctType": "inverse"}]
        )

        with pytest.raises(NotImplementedError):
            api.get_contract_spec(SYMBOL)

    def test_spec_is_cached(self, api: Any) -> None:
        api.get_contract_spec(SYMBOL)
        api.get_contract_spec(SYMBOL)

        api.public_api.get_instruments.assert_called_once()


class TestSizing:
    def test_size_rounds_down_to_a_whole_lot(self, api: Any) -> None:
        api.public_api.get_instruments.return_value = ok(
            [{**INSTRUMENT, "lotSz": "0.1", "minSz": "0.1"}]
        )

        assert api._format_size(SYMBOL, 1.37) == "1.3"

    def test_size_below_minimum_is_rejected(self, api: Any) -> None:
        with pytest.raises(ValueError, match="below"):
            api._format_size(SYMBOL, 0.4)

    def test_price_is_rounded_to_the_tick(self, api: Any) -> None:
        assert api._format_price(SYMBOL, 100.04) == "100"
        assert api._format_price(SYMBOL, 100.06) == "100.1"


class TestNormalOrders:
    def test_entry_sets_leverage_and_uses_isolated_margin(self, api: Any) -> None:
        order = api.place_futures_limit_order(
            symbol=SYMBOL,
            side=OrderSide.buy,
            size=5,
            leverage=3,
            price=100,
            client_oid="persisted-entry",
        )

        api.account_api.set_leverage.assert_called_once_with(
            lever="3", mgnMode="isolated", instId=SYMBOL
        )
        params = api.trade_api.place_order.call_args.kwargs
        assert params["tdMode"] == "isolated"
        assert params["ordType"] == "limit"
        assert params["sz"] == "5"
        assert params["px"] == "100"
        assert params["reduceOnly"] == "false"
        # OKX rejects dashes in a client order id.
        assert params["clOrdId"] == "persistedentry"
        assert order.order_id == "111"
        assert order.status == OrderStatus.NEW
        assert order.client_oid == "persistedentry"

    def test_net_mode_is_checked_once(self, api: Any) -> None:
        for _ in range(2):
            api.place_futures_limit_order(
                symbol=SYMBOL, side=OrderSide.buy, size=1, leverage=3, price=100
            )

        api.account_api.get_account_config.assert_called_once()

    def test_hedge_mode_account_fails_closed(self, api: Any) -> None:
        api.account_api.get_account_config.return_value = ok(
            [{"posMode": "long_short_mode"}]
        )

        with pytest.raises(OkxAccountErrors, match="net_mode"):
            api.place_futures_limit_order(
                symbol=SYMBOL, side=OrderSide.buy, size=1, leverage=3, price=100
            )

        api.trade_api.place_order.assert_not_called()

    @pytest.mark.parametrize(
        "kwargs,ord_type",
        [
            pytest.param({}, "limit", id="gtc"),
            pytest.param({"post_only": True}, "post_only", id="post-only"),
            pytest.param({"time_in_force": TimeInForce.ioc}, "ioc", id="ioc"),
            pytest.param({"time_in_force": TimeInForce.fok}, "fok", id="fok"),
        ],
    )
    def test_time_in_force_is_part_of_the_order_type(
        self, api: Any, kwargs: dict[str, Any], ord_type: str
    ) -> None:
        api.place_futures_limit_order(
            symbol=SYMBOL,
            side=OrderSide.sell,
            size=1,
            leverage=3,
            price=100,
            reduce_only=True,
            **kwargs,
        )

        assert api.trade_api.place_order.call_args.kwargs["ordType"] == ord_type

    def test_reduce_only_exit_does_not_change_leverage(self, api: Any) -> None:
        api.place_futures_market_order(
            symbol=SYMBOL, side=OrderSide.sell, size=5, leverage=3
        )

        api.account_api.set_leverage.assert_not_called()
        params = api.trade_api.place_order.call_args.kwargs
        assert params["ordType"] == "market"
        assert params["reduceOnly"] == "true"
        assert "px" not in params

    def test_filled_order_reports_actual_quantity_and_price(self, api: Any) -> None:
        api.trade_api.get_order.return_value = ok(
            [normal_order(state="filled", accFillSz="5", avgPx="99.5")]
        )

        order = api.place_futures_market_order(
            symbol=SYMBOL, side=OrderSide.sell, size=5, leverage=3
        )

        assert order.status == OrderStatus.FILLED
        assert order.qty == 5
        assert order.price == 99.5

    def test_canceled_partial_fill_keeps_fill_and_is_not_filled(self, api: Any) -> None:
        api.trade_api.get_order.return_value = ok(
            [normal_order(state="canceled", accFillSz="2", avgPx="99")]
        )

        order = api.place_futures_limit_order(
            symbol=SYMBOL,
            side=OrderSide.sell,
            size=5,
            leverage=3,
            price=99,
            reduce_only=True,
            time_in_force=TimeInForce.ioc,
        )

        assert order.status == OrderStatus.CANCELED
        assert order.qty == 2

    def test_order_not_visible_yet_is_reported_new(self, api: Any) -> None:
        api.trade_api.get_order.return_value = failed("51603")
        api.trade_api.get_algo_order_details.return_value = failed("51603")

        order = api.place_futures_limit_order(
            symbol=SYMBOL, side=OrderSide.buy, size=5, leverage=3, price=100
        )

        assert order.status == OrderStatus.NEW
        assert order.qty == 0

    def test_unacknowledged_order_raises(self, api: Any) -> None:
        api.trade_api.place_order.return_value = ok([{"ordId": ""}])

        with pytest.raises(RuntimeError, match="not acknowledged"):
            api.place_futures_limit_order(
                symbol=SYMBOL, side=OrderSide.buy, size=5, leverage=3, price=100
            )

    @pytest.mark.parametrize("client_oid", ["with space", "x" * 33, "bad_id!"])
    def test_invalid_client_order_id_is_rejected(
        self, api: Any, client_oid: str
    ) -> None:
        with pytest.raises(ValueError, match="client order ids"):
            api.place_futures_limit_order(
                symbol=SYMBOL,
                side=OrderSide.buy,
                size=1,
                leverage=3,
                price=100,
                client_oid=client_oid,
            )


class TestRejections:
    @staticmethod
    def item_failure(code: str, message: str) -> dict[str, Any]:
        """The shape OKX answers a failed placement with: a top-level code 1
        and the real error in the item's sCode."""
        return {
            "code": "1",
            "msg": "All operations failed",
            "data": [{"ordId": "", "clOrdId": "abc", "sCode": code, "sMsg": message}],
        }

    def test_a_close_larger_than_the_position_is_a_rejection(self, api: Any) -> None:
        api.trade_api.place_order.return_value = self.item_failure(
            "51112", "close order size exceeds your available size"
        )

        with pytest.raises(OkxOrderRejected) as caught:
            api.place_futures_market_order(
                symbol=SYMBOL, side=OrderSide.sell, size=6, leverage=3
            )

        assert caught.value.code == "51112"

    def test_too_many_pending_stops_is_a_rejection(self, api: Any) -> None:
        api.trade_api.place_algo_order.return_value = self.item_failure(
            "51261", "pending stop order limit reached"
        )

        with pytest.raises(OkxOrderRejected) as caught:
            api.place_futures_stop_market_order(
                symbol=SYMBOL,
                side=OrderSide.sell,
                size=5,
                leverage=3,
                stop=StopDirection.down,
                stop_price=95,
            )

        assert caught.value.code == "51261"

    def test_a_trading_rule_code_is_a_rejection(self, api: Any) -> None:
        api.trade_api.place_order.return_value = self.item_failure(
            "51008", "low margin"
        )

        with pytest.raises(OkxOrderRejected) as caught:
            api.place_futures_limit_order(
                symbol=SYMBOL, side=OrderSide.buy, size=5, leverage=3, price=100
            )

        assert isinstance(caught.value, OrderRejected)
        assert caught.value.code == "51008"

    @pytest.mark.parametrize(
        "code", ["51149", "51016", "51784", "51603", "51999", "50001"]
    )
    def test_a_code_that_leaves_the_order_unknown_is_not_a_rejection(
        self, api: Any, code: str
    ) -> None:
        # 51149: the order timed out (neither success nor failure). 51016 and
        # 51784: the client order id exists or is still being processed.
        api.trade_api.place_order.return_value = self.item_failure(code, "unknown")

        with pytest.raises(OkxErrors) as caught:
            api.place_futures_limit_order(
                symbol=SYMBOL,
                side=OrderSide.buy,
                size=5,
                leverage=3,
                price=100,
                client_oid="abc",
            )

        assert not isinstance(caught.value, OrderRejected)
        # The code is kept so the caller can reconcile the submitted id.
        assert caught.value.code == code

    def test_a_service_code_is_not_a_rejection(self, api: Any) -> None:
        api.trade_api.place_algo_order.return_value = failed("50001", "down")

        with pytest.raises(OkxErrors) as caught:
            api.place_futures_stop_market_order(
                symbol=SYMBOL,
                side=OrderSide.sell,
                size=5,
                leverage=3,
                stop=StopDirection.down,
                stop_price=95,
            )

        assert not isinstance(caught.value, OrderRejected)


class TestConditionalOrders:
    @pytest.mark.parametrize(
        "side,stop,prefix",
        [
            pytest.param(OrderSide.sell, StopDirection.down, "sl", id="long-stop"),
            pytest.param(OrderSide.sell, StopDirection.up, "tp", id="long-target"),
            pytest.param(OrderSide.buy, StopDirection.up, "sl", id="short-stop"),
            pytest.param(OrderSide.buy, StopDirection.down, "tp", id="short-target"),
        ],
    )
    def test_trigger_direction_selects_stop_loss_or_take_profit(
        self, api: Any, side: OrderSide, stop: StopDirection, prefix: str
    ) -> None:
        order = api.place_futures_stop_limit_order(
            symbol=SYMBOL,
            side=side,
            size=5,
            leverage=3,
            price=99.5,
            stop=stop,
            stop_price=100,
        )

        params = api.trade_api.place_algo_order.call_args.kwargs
        assert params["ordType"] == "conditional"
        assert params["reduceOnly"] == "true"
        assert params[f"{prefix}TriggerPx"] == "100"
        assert params[f"{prefix}OrdPx"] == "99.5"
        assert params[f"{prefix}TriggerPxType"] == "last"
        other = "tp" if prefix == "sl" else "sl"
        assert f"{other}TriggerPx" not in params
        assert order.order_id == "777"
        assert order.status == OrderStatus.NEW
        assert order.stop_price == 100

    def test_stop_market_order_closes_at_market(self, api: Any) -> None:
        api.place_futures_stop_market_order(
            symbol=SYMBOL,
            side=OrderSide.sell,
            size=5,
            leverage=3,
            stop=StopDirection.down,
            stop_price=95,
            stop_price_type=TriggerPriceType.mark_price,
        )

        params = api.trade_api.place_algo_order.call_args.kwargs
        assert params["slOrdPx"] == "-1"
        assert params["slTriggerPxType"] == "mark"

    def test_conditional_order_does_not_change_leverage(self, api: Any) -> None:
        api.place_futures_stop_market_order(
            symbol=SYMBOL,
            side=OrderSide.sell,
            size=5,
            leverage=3,
            stop=StopDirection.down,
            stop_price=95,
        )

        api.account_api.set_leverage.assert_not_called()

    def test_list_protective_orders_maps_trigger_direction(self, api: Any) -> None:
        api.trade_api.order_algos_list.return_value = ok(
            [
                {
                    "algoId": "1",
                    "instId": SYMBOL,
                    "side": "sell",
                    "sz": "5",
                    "slTriggerPx": "95",
                    "slOrdPx": "94.5",
                    "reduceOnly": "true",
                },
                {
                    "algoId": "2",
                    "instId": SYMBOL,
                    "side": "sell",
                    "sz": "5",
                    "tpTriggerPx": "110",
                    "tpOrdPx": "-1",
                    "reduceOnly": "true",
                },
                {
                    "algoId": "3",
                    "instId": SYMBOL,
                    "side": "buy",
                    "sz": "5",
                    "slTriggerPx": "105",
                    "slOrdPx": "-1",
                    "reduceOnly": "true",
                },
                {
                    "algoId": "4",
                    "instId": SYMBOL,
                    "side": "buy",
                    "sz": "5",
                    "slTriggerPx": "105",
                    "reduceOnly": "false",
                },
            ]
        )

        orders = {o.order_id: o for o in api.list_protective_orders(SYMBOL)}

        # Every resting trigger order is listed; callers check reduce_only.
        assert set(orders) == {"1", "2", "3", "4"}
        assert orders["1"].reduce_only is True
        assert orders["4"].reduce_only is False
        assert orders["1"].trigger_direction == StopDirection.down
        assert orders["1"].limit_price == 94.5
        assert orders["2"].trigger_direction == StopDirection.up
        assert orders["2"].limit_price is None
        assert orders["3"].trigger_direction == StopDirection.up

    def test_cancel_protective_orders_batches_by_ten(self, api: Any) -> None:
        api.cancel_protective_orders(SYMBOL, [str(i) for i in range(23)])

        sizes = [
            len(call.args[0]) for call in api.trade_api.cancel_algo_order.call_args_list
        ]
        assert sizes == [10, 10, 3]
        first = api.trade_api.cancel_algo_order.call_args_list[0].args[0][0]
        assert first == {"instId": SYMBOL, "algoId": "0"}


class TestOrderState:
    def test_normal_order_state(self, api: Any) -> None:
        api.trade_api.get_order.return_value = ok(
            [normal_order(state="partially_filled", accFillSz="2", avgPx="100")]
        )

        order = api.get_order(SYMBOL, order_id="111")

        assert order.status == OrderStatus.PARTIALLY_FILLED
        assert order.filled_size == 2
        assert not order.is_conditional

    def test_order_keeps_okx_state_facts(self, api: Any) -> None:
        api.trade_api.get_order.return_value = ok([normal_order(state="live")])

        live = api.get_order(SYMBOL, order_id="111")

        assert live.exchange_status == "live"
        assert live.is_active is True
        assert live.closed_at is None

        api.trade_api.get_order.return_value = ok(
            [normal_order(state="canceled", uTime="2000")]
        )

        canceled = api.get_order(SYMBOL, order_id="111")

        assert canceled.exchange_status == "canceled"
        assert canceled.is_active is False
        assert canceled.closed_at == 2000

    def test_order_lookup_needs_an_identifier(self, api: Any) -> None:
        with pytest.raises(ValueError):
            api.get_order(SYMBOL)

    def test_unknown_order_is_none(self, api: Any) -> None:
        api.trade_api.get_order.return_value = failed("51603")
        api.trade_api.get_algo_order_details.return_value = failed("51603")

        assert api.get_order(SYMBOL, order_id="missing") is None

    def test_other_errors_are_not_swallowed(self, api: Any) -> None:
        api.trade_api.get_order.return_value = failed("50001", "service down")

        with pytest.raises(OkxErrors) as caught:
            api.get_order(SYMBOL, order_id="111")

        assert caught.value.code == "50001"

    def test_resting_conditional_order_is_new(self, api: Any) -> None:
        api.trade_api.get_order.return_value = failed("51603")
        api.trade_api.get_algo_order_details.return_value = ok(
            [
                {
                    "algoId": "777",
                    "algoClOrdId": "algo1",
                    "instId": SYMBOL,
                    "side": "sell",
                    "sz": "5",
                    "slTriggerPx": "95",
                    "slOrdPx": "-1",
                    "reduceOnly": "true",
                    "state": "live",
                }
            ]
        )

        order = api.get_order(SYMBOL, order_id="777")

        assert order.is_conditional
        assert order.status == OrderStatus.NEW
        assert order.is_active is True
        assert order.triggered is False
        assert order.trigger_price == 95
        assert order.order_type == "market"

    def test_triggered_conditional_order_reports_the_created_orders_fill(
        self, api: Any
    ) -> None:
        algo = {
            "algoId": "777",
            "instId": SYMBOL,
            "side": "sell",
            "sz": "5",
            "slTriggerPx": "95",
            "slOrdPx": "-1",
            "reduceOnly": "true",
            "state": "effective",
            "ordId": "222",
        }
        created = normal_order(
            ordId="222", side="sell", state="filled", accFillSz="5", avgPx="94.8"
        )

        def get_order(instId: str, ordId: str = "", clOrdId: str = "") -> Any:
            return ok([created]) if ordId == "222" else failed("51603")

        api.trade_api.get_order.side_effect = get_order
        api.trade_api.get_algo_order_details.return_value = ok([algo])

        order = api.get_order(SYMBOL, order_id="777")

        assert order.linked_order_id == "222"
        assert order.status == OrderStatus.FILLED
        assert order.triggered is True
        assert order.filled_size == 5
        assert order.avg_price == 94.8

    def test_execution_falls_back_to_fills(self, api: Any) -> None:
        api.trade_api.get_order.return_value = ok(
            [normal_order(state="filled", accFillSz="5", avgPx="")]
        )
        api.trade_api.get_fills.return_value = ok(
            [
                {
                    "ordId": "111",
                    "tradeId": "t1",
                    "billId": "b1",
                    "instId": SYMBOL,
                    "side": "buy",
                    "fillSz": "2",
                    "fillPx": "100",
                    "fee": "-0.01",
                    "fillTime": "5000",
                },
                {
                    "ordId": "111",
                    "tradeId": "t2",
                    "billId": "b2",
                    "instId": SYMBOL,
                    "side": "buy",
                    "fillSz": "3",
                    "fillPx": "110",
                    "fee": "-0.02",
                    "fillTime": "6000",
                },
            ]
        )

        quantity, price, executed_at = api.get_order_execution("111", SYMBOL)

        assert quantity == 5
        assert price == pytest.approx((2 * 100 + 3 * 110) / 5)
        assert executed_at == 6000

    def test_unconfirmed_execution_reports_no_price(self, api: Any) -> None:
        api.trade_api.get_order.return_value = ok(
            [normal_order(state="filled", accFillSz="5", avgPx="")]
        )

        assert api.get_order_execution("111", SYMBOL) == (5, 0, 0)

    def test_fee_paid_is_reported_as_a_positive_cost(self, api: Any) -> None:
        api.trade_api.get_fills.return_value = ok(
            [
                {
                    "ordId": "111",
                    "tradeId": "t1",
                    "billId": "b1",
                    "instId": SYMBOL,
                    "side": "sell",
                    "fillSz": "1",
                    "fillPx": "100",
                    "fee": "-0.05",
                    "ts": "5000",
                }
            ]
        )

        fills = api.list_fills(SYMBOL, "111")

        assert fills[0].fee == pytest.approx(0.05)
        assert fills[0].side == OrderSide.sell


def okx_fill(**overrides: Any) -> dict[str, Any]:
    row = {
        "ordId": "111",
        "tradeId": "t1",
        "billId": "b1",
        "instId": SYMBOL,
        "side": "buy",
        "fillSz": "2",
        "fillPx": "100",
        "fee": "-0.01",
        "fillTime": "5000",
    }
    row.update(overrides)
    return row


class TestFills:
    def test_a_window_merges_recent_fills_and_history(self, api: Any) -> None:
        api.trade_api.get_fills.return_value = ok(
            [
                okx_fill(tradeId="t3", billId="b3", fillTime="9000"),
                okx_fill(ordId="112", tradeId="t2", billId="b2", fillTime="6000"),
            ]
        )
        # History repeats t2 and has an older fill of the same window.
        api.trade_api.get_fills_history.return_value = ok(
            [
                okx_fill(ordId="112", tradeId="t2", billId="b2", fillTime="6000"),
                okx_fill(tradeId="t1", billId="b1", fillTime="5600"),
                okx_fill(tradeId="t0", billId="b0", fillTime="4000"),
            ]
        )

        fills = api.list_fills(SYMBOL, start_at=5500, end_at=8000)

        # Every order's fills inside the window, once each, newest first.
        assert [(f.order_id, f.trade_id, f.time) for f in fills] == [
            ("112", "t2", 6000),
            ("111", "t1", 5600),
        ]
        params = api.trade_api.get_fills.call_args.kwargs
        assert (params["ordId"], params["begin"], params["end"]) == (
            "",
            "5500",
            "8000",
        )

    def test_an_order_spanning_both_endpoints_keeps_every_fill(self, api: Any) -> None:
        api.trade_api.get_fills.return_value = ok([okx_fill(tradeId="t2")])
        api.trade_api.get_fills_history.return_value = ok(
            [okx_fill(tradeId="t2"), okx_fill(tradeId="t1", fillTime="1000")]
        )

        fills = api.list_fills(SYMBOL, order_id="111")

        assert [f.trade_id for f in fills] == ["t2", "t1"]

    def test_a_recent_window_does_not_read_history(self, api: Any) -> None:
        start = int(time() * 1000) - 60 * 60 * 1000
        api.trade_api.get_fills.return_value = ok(
            [okx_fill(fillTime=str(start + 1000))]
        )

        assert len(api.list_fills(SYMBOL, start_at=start)) == 1
        api.trade_api.get_fills_history.assert_not_called()

    def test_history_paging_stops_before_the_window(self, api: Any) -> None:
        page = [
            okx_fill(tradeId=f"t{i}", billId=f"b{i}", fillTime=str(5000 - i))
            for i in range(100)
        ]
        api.trade_api.get_fills_history.return_value = ok(page)

        api.list_fills(SYMBOL, start_at=4950)

        # The page reaches past the window start, so no older page is read.
        assert api.trade_api.get_fills_history.call_count == 1

    def test_an_incomplete_fill_raises(self, api: Any) -> None:
        api.trade_api.get_fills.return_value = ok([okx_fill(tradeId="")])

        with pytest.raises(ValueError, match="incomplete fill"):
            api.list_fills(SYMBOL, order_id="111")


class TestPositions:
    def test_net_mode_short_position(self, api: Any) -> None:
        api.account_api.get_positions.return_value = ok(
            [
                {
                    "instId": SYMBOL,
                    "pos": "-7",
                    "posSide": "net",
                    "avgPx": "100",
                    "markPx": "99",
                    "lever": "3",
                    "liqPx": "130",
                    "upl": "1.5",
                    "cTime": "1000",
                    "ccy": "USDC",
                }
            ]
        )

        position = api.get_position(SYMBOL)

        assert position.side == Position.short
        assert position.quantity == 7
        assert position.entry_price == 100
        assert position.liquidation_price == 130

    def test_flat_position_is_none(self, api: Any) -> None:
        api.account_api.get_positions.return_value = ok(
            [{"instId": SYMBOL, "pos": "0", "posSide": "net"}]
        )

        assert api.get_position(SYMBOL) is None

    def test_hedge_mode_row_is_not_decoded(self, api: Any) -> None:
        api.account_api.get_positions.return_value = ok(
            [{"instId": SYMBOL, "pos": "2", "posSide": "long"}]
        )

        with pytest.raises(OkxAccountErrors, match="hedge"):
            api.get_position(SYMBOL)

    def test_list_positions_filters_by_margin_currency_in_one_request(
        self, api: Any
    ) -> None:
        api.account_api.get_positions.return_value = ok(
            [
                {"instId": SYMBOL, "pos": "2", "posSide": "net", "ccy": "USDC"},
                {
                    "instId": "ETH-USDT-SWAP",
                    "pos": "3",
                    "posSide": "net",
                    "ccy": "USDT",
                },
            ]
        )

        positions = api.list_positions("USDC")

        assert [p.symbol for p in positions] == [SYMBOL]
        api.account_api.get_positions.assert_called_once()

    def test_balance_uses_available_equity(self, api: Any) -> None:
        api.account_api.get_account_balance.return_value = ok(
            [
                {
                    "details": [
                        {"ccy": "USDC", "availEq": "40.5", "availBal": "50", "eq": "60"}
                    ]
                }
            ]
        )

        balance = api.get_balance("USDC")

        assert balance.available == 40.5
        assert balance.equity == 60

    def test_missing_currency_is_a_zero_balance(self, api: Any) -> None:
        api.account_api.get_account_balance.return_value = ok([{"details": []}])

        balance = api.get_balance("USDC")

        assert balance.available == 0
        assert balance.equity == 0


class TestMarketData:
    def test_completed_klines_skip_open_and_unconfirmed_bars(self, api: Any) -> None:
        interval = 15 * 60_000
        now = 10 * interval + 5_000
        # Newest first, as OKX returns them.
        api.market_api.get_history_candlesticks.return_value = ok(
            [
                [str(10 * interval), "5", "5", "5", "5", "1", "1", "1", "0"],
                [str(9 * interval), "4", "4", "4", "4", "1", "1", "40", "1"],
                [str(8 * interval), "3", "3", "3", "3", "1", "1", "30", "1"],
                [str(7 * interval), "2", "2", "2", "2", "1", "1", "20", "0"],
            ]
        )

        klines = api.get_completed_klines(SYMBOL, 15, 5, now)

        assert [k[0] for k in klines] == [8 * interval, 9 * interval]
        assert klines[-1] == [9 * interval, 4, 4, 4, 4, 1, 40]

    def test_completed_klines_return_only_the_requested_count(self, api: Any) -> None:
        interval = 60_000
        rows = [
            [str(i * interval), "1", "1", "1", "1", "1", "1", "1", "1"]
            for i in range(9, 0, -1)
        ]
        api.market_api.get_history_candlesticks.return_value = ok(rows)

        klines = api.get_completed_klines(SYMBOL, 1, 3, 10 * interval)

        assert [k[0] for k in klines] == [7 * interval, 8 * interval, 9 * interval]

    def test_klines_accept_kucoin_interval_names(self, api: Any) -> None:
        interval = 15 * 60_000
        api.market_api.get_history_candlesticks.return_value = ok(
            [[str(interval), "1", "2", "0.5", "1.5", "9", "9", "9", "1"]]
        )

        klines = api.get_ui_klines(SYMBOL, "15min", limit=10)

        assert klines == [[interval, 1, 2, 0.5, 1.5, 9, 2 * interval - 1]]
        assert api.market_api.get_history_candlesticks.call_args.kwargs["bar"] == "15m"

    def test_klines_without_a_limit_read_500_candles(self, api: Any) -> None:
        interval = 15 * 60_000
        page = [[str(i * interval)] + ["1"] * 8 for i in range(300, 200, -1)]
        api.market_api.get_history_candlesticks.side_effect = [ok(page)] * 6

        klines = api.get_ui_klines(SYMBOL, "15min")

        # Five pages of 100 reach the default of 500 candles.
        assert api.market_api.get_history_candlesticks.call_count == 5
        assert len(klines) == 100

    def test_funding_history_pages_back_and_filters_the_window(self, api: Any) -> None:
        api.public_api.funding_rate_history = Mock(
            side_effect=[
                ok(
                    [
                        {
                            "fundingTime": str(t),
                            "realizedRate": "0.0001",
                            "fundingRate": "0",
                        }
                        for t in range(1000, 900, -1)
                    ]
                ),
                ok([{"fundingTime": "900", "realizedRate": "0.0002"}]),
            ]
        )

        points = api.get_public_funding_history(SYMBOL, 899, 1000)

        assert points[0].timepoint == 900
        assert points[0].funding_rate == 0.0002
        assert points[-1].timepoint == 1000
        assert len(points) == 101

    def test_funding_history_rejects_a_reversed_window(self, api: Any) -> None:
        with pytest.raises(ValueError):
            api.get_public_funding_history(SYMBOL, 10, 1)

    def test_max_leverage_uses_the_tier_for_the_position(self, api: Any) -> None:
        api.public_api.get_position_tiers = Mock(
            return_value=ok(
                [
                    {"minSz": "0", "maxSz": "100", "maxLever": "50"},
                    {"minSz": "100", "maxSz": "1000", "maxLever": "20"},
                ]
            )
        )
        # 5000 notional / (100 mark * 0.01 multiplier) = 5000 contracts
        assert api.get_max_allowed_leverage(SYMBOL, 5000) == 20
        # 50 notional -> 50 contracts
        assert api.get_max_allowed_leverage(SYMBOL, 50) == 50


class TestCancellation:
    def test_cancel_reports_the_acknowledgement(self, api: Any) -> None:
        assert api.cancel_order(SYMBOL, "111") is True
        assert api.cancel_order(SYMBOL, "999") is False

    def test_cancel_protective_orders_returns_acknowledged_ids(self, api: Any) -> None:
        api.trade_api.cancel_algo_order.return_value = ok(
            [{"algoId": "1", "sCode": "0"}, {"algoId": "2", "sCode": "0"}]
        )

        assert api.cancel_protective_orders(SYMBOL, ["1", "2"]) == ["1", "2"]
        assert api.cancel_protective_orders(SYMBOL, []) == []
        api.trade_api.cancel_algo_order.assert_called_once()

    def test_cancel_all_cancels_normal_orders_only(self, api: Any) -> None:
        api.trade_api.get_order_list.side_effect = [
            ok([{"ordId": "1"}, {"ordId": "2"}]),
        ]

        cancelled = api.cancel_all_futures_orders(SYMBOL)

        assert cancelled == ["1", "2"]
        api.trade_api.cancel_multiple_orders.assert_called_once_with(
            [{"instId": SYMBOL, "ordId": "1"}, {"instId": SYMBOL, "ordId": "2"}]
        )
        api.trade_api.cancel_algo_order.assert_not_called()


class TestTransport:
    @staticmethod
    def rest() -> Any:
        rest: Any = object.__new__(OkxRest)
        rest.rate_limiter = SimpleNamespace(wait=Mock())
        return rest

    def test_error_code_raises(self) -> None:
        rest = self.rest()

        with pytest.raises(OkxErrors) as caught:
            rest.call(lambda: failed("50119", "API key doesn't exist"))

        assert caught.value.code == "50119"
        assert "doesn't exist" in caught.value.message

    def test_item_error_in_a_successful_batch_raises(self) -> None:
        rest = self.rest()
        response = ok([{"ordId": "1", "sCode": "51008", "sMsg": "insufficient margin"}])

        with pytest.raises(OkxErrors) as caught:
            rest.call(lambda: response)

        assert caught.value.code == "51008"

    def test_rate_limit_answer_is_retried(self) -> None:
        rest = self.rest()
        fn = Mock(side_effect=[failed("50011"), ok([{"a": 1}])])

        with patch("pybinbot.apis.okx.rest.time.sleep"):
            data = rest.call(fn)

        assert data == [{"a": 1}]
        assert fn.call_count == 2

    def test_rate_limit_retries_stop(self) -> None:
        rest = self.rest()
        fn = Mock(return_value=failed("50011", "too many"))

        with patch("pybinbot.apis.okx.rest.time.sleep"), pytest.raises(OkxErrors):
            rest.call(fn)

        assert fn.call_count == OkxRest.MAX_RETRIES + 1

    def test_demo_trading_is_never_the_default(self) -> None:
        with patch("pybinbot.apis.okx.rest.AccountAPI") as account:
            for name in ("TradeAPI", "MarketAPI", "PublicAPI", "TradingDataAPI"):
                patcher = patch(f"pybinbot.apis.okx.rest.{name}")
                patcher.start()
            try:
                OkxRest("key", "secret", "pass")
            finally:
                patch.stopall()

        kwargs = account.call_args.kwargs
        assert kwargs["flag"] == "0"
        assert kwargs["domain"] == "https://eea.okx.com"


class TestInterface:
    def test_okx_client_implements_the_futures_interface(self) -> None:
        client: FuturesExchange = object.__new__(OkxFutures)

        assert isinstance(client, FuturesExchange)

    def test_kucoin_client_implements_the_futures_interface(self) -> None:
        client: FuturesExchange = object.__new__(KucoinFutures)

        assert isinstance(client, FuturesExchange)


def test_okx_account_errors_are_okx_errors() -> None:
    error = OkxAccountErrors("must use net_mode")

    assert isinstance(error, OkxErrors)
    assert error.endpoint == "verify_account"
