"""KucoinFutures serves the exchange-neutral FuturesExchange interface.

The SDK-typed methods keep working; these tests cover the neutral inputs and
the normalized outputs that deal logic reads.
"""

from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

import pytest
from kucoin_universal_sdk.generate.futures.order import AddOrderReq
from kucoin_universal_sdk.model.common import RestError

from pybinbot import (
    KucoinFutures,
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
            )
        )

        spec = api.get_contract_spec("XBTUSDTM")

        assert spec.multiplier == 0.001
        assert spec.min_size == 1
        assert spec.max_leverage == 100

    def test_inverse_contract_is_rejected(self, api: Any) -> None:
        api.get_symbol_info = Mock(return_value=SimpleNamespace(is_inverse=True))

        with pytest.raises(NotImplementedError):
            api.get_contract_spec("XBTUSDM")

    def test_short_position(self, api: Any) -> None:
        api.get_futures_position = Mock(
            return_value=SimpleNamespace(
                symbol="XBTUSDTM",
                is_open=True,
                current_qty=-4,
                avg_entry_price=100.0,
                mark_price=99.0,
                real_leverage=2.5,
                liquidation_price=130.0,
                unrealised_pnl=1.0,
                opening_timestamp=5000,
            )
        )

        position = api.get_position("XBTUSDTM")

        assert position.side == Position.short
        assert position.quantity == 4
        assert position.entry_price == 100

    def test_closed_position_is_none(self, api: Any) -> None:
        api.get_futures_position = Mock(
            return_value=SimpleNamespace(
                symbol="XBTUSDTM", is_open=False, current_qty=0
            )
        )

        assert api.get_position("XBTUSDTM") is None

    def test_list_positions_drops_flat_rows(self, api: Any) -> None:
        api.get_futures_positions = Mock(
            return_value=[
                SimpleNamespace(
                    symbol="XBTUSDTM",
                    is_open=True,
                    current_qty=2,
                    avg_entry_price=1.0,
                    mark_price=None,
                    real_leverage=None,
                    liquidation_price=None,
                    unrealised_pnl=None,
                    opening_timestamp=None,
                ),
                SimpleNamespace(symbol="ETHUSDTM", is_open=False, current_qty=0),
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
            return_value=SimpleNamespace(
                id="o1",
                client_oid="c1",
                status=SimpleNamespace(value="done"),
                filled_size=2,
                size=5,
                avg_deal_price=100.0,
                price=100.0,
                side=AddOrderReq.SideEnum.SELL,
                type=AddOrderReq.TypeEnum.LIMIT,
                reduce_only=True,
                time_in_force="IOC",
                stop=None,
                stop_price=None,
                created_at=1,
                updated_at=2,
            )
        )

        order = api.get_order("XBTUSDTM", order_id="o1")

        # "done" with an unfilled remainder is a cancel, not a fill.
        assert order.status == OrderStatus.CANCELED
        assert order.filled_size == 2
        assert order.side == OrderSide.sell
        assert not order.is_conditional

    def test_unknown_order_is_none(self, api: Any) -> None:
        error = RestError(
            SimpleNamespace(code="100001", message="not found"),  # type: ignore[arg-type]
            "order not found",
        )
        api.retrieve_order = Mock(side_effect=error)

        assert api.get_order("XBTUSDTM", order_id="missing") is None

    def test_protective_orders(self, api: Any) -> None:
        def item(**overrides: Any) -> SimpleNamespace:
            values = {
                "id": "s1",
                "client_oid": "c",
                "side": AddOrderReq.SideEnum.SELL,
                "size": 5,
                "stop": "down",
                "stop_price": "95",
                "price": "94",
                "type": "limit",
                "reduce_only": True,
                "created_at": 7,
            }
            values.update(overrides)
            return SimpleNamespace(**values)

        api.get_all_stop_loss_orders = Mock(
            return_value=[
                item(),
                item(id="s2", type="market", price=None, stop="up"),
                item(id="s3", reduce_only=False),
            ]
        )

        orders = {o.order_id: o for o in api.list_protective_orders("XBTUSDTM")}

        assert set(orders) == {"s1", "s2"}
        assert orders["s1"].trigger_direction == StopDirection.down
        assert orders["s1"].limit_price == 94
        assert orders["s2"].trigger_direction == StopDirection.up
        assert orders["s2"].limit_price is None

    def test_cancels_ignore_the_symbol(self, api: Any) -> None:
        api.cancel_futures_order = Mock()
        api.batch_cancel_stop_loss_orders = Mock()

        api.cancel_order("XBTUSDTM", "o1")
        api.cancel_protective_orders("XBTUSDTM", ["s1", "s2"])

        api.cancel_futures_order.assert_called_once_with("o1")
        api.batch_cancel_stop_loss_orders.assert_called_once_with(["s1", "s2"])
