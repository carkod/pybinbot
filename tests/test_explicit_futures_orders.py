"""Order-specific APIs preserve execution and protection rules at submission."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch
from uuid import UUID

import pytest
from kucoin_universal_sdk.generate.futures.order import AddOrderReq
from kucoin_universal_sdk.generate.futures.positions import SwitchMarginModeReq

from pybinbot import KucoinFutures, OrderStatus, OrderType


@pytest.fixture
def api() -> Any:
    api: Any = object.__new__(KucoinFutures)
    api.set_futures_margin_mode = Mock()
    api.futures_order_api = SimpleNamespace(
        add_order=Mock(return_value=SimpleNamespace(order_id="exchange-order"))
    )
    api.retrieve_order = Mock(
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
    return api


@pytest.mark.parametrize(
    "reduce_only,time_in_force,post_only",
    [
        pytest.param(False, "GTC", False, id="resting-entry"),
        pytest.param(False, "GTC", True, id="passive-entry"),
        pytest.param(True, "GTC", False, id="grid-take-profit"),
        pytest.param(True, "IOC", False, id="immediate-close"),
    ],
)
def test_limit_orders_support_entries_and_reduce_only_exits(
    api: Any, reduce_only: bool, time_in_force: str, post_only: bool
) -> None:
    with patch("pybinbot.apis.kucoin.futures.sleep") as sleep:
        result = api.place_futures_limit_order(
            symbol="XBTUSDTM",
            side=AddOrderReq.SideEnum.SELL,
            size=8,
            leverage=4,
            price=97.5,
            reduce_only=reduce_only,
            time_in_force=AddOrderReq.TimeInForceEnum(time_in_force),
            post_only=post_only,
            client_oid="persisted-entry",
        )

    api.set_futures_margin_mode.assert_called_once_with(
        "XBTUSDTM", SwitchMarginModeReq.MarginModeEnum.ISOLATED
    )
    api.futures_order_api.add_order.assert_called_once()
    req = api.futures_order_api.add_order.call_args.args[0]
    assert req.symbol == "XBTUSDTM"
    assert req.side == AddOrderReq.SideEnum.SELL
    assert req.type == AddOrderReq.TypeEnum.LIMIT
    assert req.size == 8
    assert req.leverage == 4
    assert req.price == "97.5"
    assert req.reduce_only is reduce_only
    assert req.time_in_force.value == time_in_force
    assert req.post_only is post_only
    assert req.client_oid == "persisted-entry"
    assert req.stop is None
    assert req.stop_price is None
    assert req.stop_price_type is None
    sleep.assert_called_once_with(5)
    api.retrieve_order.assert_called_once_with("exchange-order")
    assert result.order_id == "exchange-order"
    assert result.client_oid == "persisted-entry"
    assert result.requested_qty == 8
    assert result.status == OrderStatus.NEW


@pytest.mark.parametrize(
    "method", ["place_futures_stop_limit_order", "place_futures_stop_market_order"]
)
@pytest.mark.parametrize(
    "side,stop",
    [
        pytest.param("sell", "down", id="long-stop-loss"),
        pytest.param("buy", "up", id="short-stop-loss"),
        pytest.param("sell", "up", id="long-take-profit"),
        pytest.param("buy", "down", id="short-take-profit"),
    ],
)
@pytest.mark.parametrize("trigger_type", [None, "MP", "IP"])
def test_conditional_exits_are_reduce_only_and_acknowledged_without_polling(
    api: Any, method: str, side: str, stop: str, trigger_type: str | None
) -> None:
    kwargs: dict[str, Any] = {
        "symbol": "XBTUSDTM",
        "side": AddOrderReq.SideEnum(side),
        "size": 8,
        "leverage": 4,
        "stop": AddOrderReq.StopEnum(stop),
        "stop_price": 98,
        "client_oid": "persisted-protection",
    }
    is_limit = method == "place_futures_stop_limit_order"
    if is_limit:
        kwargs["price"] = 97.5
    if trigger_type is not None:
        kwargs["stop_price_type"] = AddOrderReq.StopPriceTypeEnum(trigger_type)

    with patch("pybinbot.apis.kucoin.futures.sleep") as sleep:
        result = getattr(api, method)(**kwargs)

    api.set_futures_margin_mode.assert_called_once_with(
        "XBTUSDTM", SwitchMarginModeReq.MarginModeEnum.ISOLATED
    )
    api.futures_order_api.add_order.assert_called_once()
    req = api.futures_order_api.add_order.call_args.args[0]
    assert req.symbol == "XBTUSDTM"
    assert req.type == (
        AddOrderReq.TypeEnum.LIMIT if is_limit else AddOrderReq.TypeEnum.MARKET
    )
    assert req.price == ("97.5" if is_limit else None)
    assert req.size == 8
    assert req.leverage == 4
    assert req.side.value == side
    assert req.stop.value == stop
    assert req.stop_price == "98"
    assert req.stop_price_type.value == (trigger_type or "TP")
    assert req.reduce_only is True
    assert req.client_oid == "persisted-protection"
    assert result.order_id == "exchange-order"
    assert result.client_oid == "persisted-protection"
    assert result.requested_qty == 8
    assert result.stop_price == 98
    assert result.time_in_force == "GTC"
    assert result.status == OrderStatus.NEW
    assert result.qty == 0
    assert result.price == 0
    sleep.assert_not_called()
    api.retrieve_order.assert_not_called()


@pytest.mark.parametrize(
    "filled_size,expected_status",
    [(8, OrderStatus.FILLED), (3, OrderStatus.CANCELED), (0, OrderStatus.CANCELED)],
)
def test_market_exit_reduces_position_and_reports_confirmed_execution(
    api: Any, filled_size: int, expected_status: OrderStatus
) -> None:
    details = api.retrieve_order.return_value
    details.type = AddOrderReq.TypeEnum.MARKET
    details.status = SimpleNamespace(value="done")
    details.filled_size = str(filled_size)
    details.avg_deal_price = "97.25" if filled_size else "0"

    with patch("pybinbot.apis.kucoin.futures.sleep") as sleep:
        result = api.place_futures_market_order(
            symbol="XBTUSDTM", side=AddOrderReq.SideEnum.SELL, size=8, leverage=4
        )

    api.set_futures_margin_mode.assert_called_once_with(
        "XBTUSDTM", SwitchMarginModeReq.MarginModeEnum.ISOLATED
    )
    api.futures_order_api.add_order.assert_called_once()
    req = api.futures_order_api.add_order.call_args.args[0]
    assert req.symbol == "XBTUSDTM"
    assert req.side == AddOrderReq.SideEnum.SELL
    assert req.type == AddOrderReq.TypeEnum.MARKET
    assert req.size == 8
    assert req.leverage == 4
    assert req.reduce_only is True
    assert req.price is None
    assert req.stop is None
    assert UUID(req.client_oid)
    sleep.assert_called_once_with(5)
    api.retrieve_order.assert_called_once_with("exchange-order")
    assert result.client_oid == req.client_oid
    assert result.order_type == "market"
    assert result.status == expected_status
    assert result.qty == filled_size
    assert result.price == (97.25 if filled_size else 0)


@pytest.mark.parametrize("legacy", [False, True], ids=["limit-api", "legacy-api"])
@pytest.mark.parametrize(
    "size,filled_size,exchange_status,expected_status",
    [
        pytest.param(8, 0, "done", OrderStatus.CANCELED, id="unfilled-canceled"),
        pytest.param(8, 3, "done", OrderStatus.CANCELED, id="partial-fill-canceled"),
        pytest.param(8, 8, "done", OrderStatus.FILLED, id="fully-filled"),
        pytest.param(
            8.9, 8, "done", OrderStatus.FILLED, id="submitted-contracts-filled"
        ),
        pytest.param(
            8, 3, "match", OrderStatus.PARTIALLY_FILLED, id="partial-fill-still-live"
        ),
    ],
)
def test_ioc_exit_is_filled_only_when_all_submitted_contracts_fill(
    api: Any,
    legacy: bool,
    size: float,
    filled_size: int,
    exchange_status: str,
    expected_status: OrderStatus,
) -> None:
    details = api.retrieve_order.return_value
    details.status = SimpleNamespace(value=exchange_status)
    details.filled_size = str(filled_size)
    details.avg_deal_price = "97.25" if filled_size else "0"
    details.time_in_force = "IOC"
    kwargs: dict[str, Any] = {
        "symbol": "XBTUSDTM",
        "side": AddOrderReq.SideEnum.SELL,
        "size": size,
        "leverage": 4,
        "price": 97.5,
        "reduce_only": True,
        "time_in_force": AddOrderReq.TimeInForceEnum.IMMEDIATE_OR_CANCEL,
        "client_oid": "ioc-exit",
    }
    with patch("pybinbot.apis.kucoin.futures.sleep"):
        if legacy:
            result = api.place_futures_order(**kwargs, order_type=OrderType.limit)
        else:
            result = api.place_futures_limit_order(**kwargs)

    api.futures_order_api.add_order.assert_called_once()
    req = api.futures_order_api.add_order.call_args.args[0]
    assert req.size == int(size)
    assert req.time_in_force == AddOrderReq.TimeInForceEnum.IMMEDIATE_OR_CANCEL
    assert req.reduce_only is True
    assert result.status == expected_status
    assert result.qty == filled_size
    assert result.price == (97.25 if filled_size else 0)
    assert result.requested_qty == size
    assert result.order_id == "exchange-order"
    assert result.client_oid == "ioc-exit"


@pytest.mark.parametrize(
    "method,kwargs",
    [
        ("place_futures_limit_order", {"price": 97.5}),
        (
            "place_futures_stop_limit_order",
            {"price": 97.5, "stop": AddOrderReq.StopEnum.DOWN, "stop_price": 98},
        ),
        (
            "place_futures_stop_market_order",
            {"stop": AddOrderReq.StopEnum.DOWN, "stop_price": 98},
        ),
        ("place_futures_market_order", {}),
    ],
)
def test_unacknowledged_submission_does_not_create_another_order(
    api: Any, method: str, kwargs: dict[str, Any]
) -> None:
    api.futures_order_api.add_order.return_value = SimpleNamespace(order_id=None)
    with pytest.raises(RuntimeError, match="not acknowledged"):
        getattr(api, method)(
            symbol="XBTUSDTM",
            side=AddOrderReq.SideEnum.SELL,
            size=8,
            leverage=4,
            client_oid="persisted-before-call",
            **kwargs,
        )
    api.futures_order_api.add_order.assert_called_once()
    req = api.futures_order_api.add_order.call_args.args[0]
    assert req.client_oid == "persisted-before-call"
    api.retrieve_order.assert_not_called()


@pytest.mark.parametrize("margin_mode", ["ISOLATED", "CROSS", None])
def test_legacy_positional_margin_mode_remains_compatible(
    api: Any, margin_mode: str | None
) -> None:
    with patch("pybinbot.apis.kucoin.futures.sleep"):
        result = api.place_futures_order(
            "XBTUSDTM",
            AddOrderReq.SideEnum.SELL,
            8,
            4,
            OrderType.market,
            margin_mode,
            True,
            client_oid="legacy-client",
        )

    if margin_mode is None:
        api.set_futures_margin_mode.assert_not_called()
    else:
        api.set_futures_margin_mode.assert_called_once_with(
            "XBTUSDTM", SwitchMarginModeReq.MarginModeEnum[margin_mode]
        )
    api.futures_order_api.add_order.assert_called_once()
    req = api.futures_order_api.add_order.call_args.args[0]
    assert req.type == AddOrderReq.TypeEnum.MARKET
    assert req.size == 8
    assert req.leverage == 4
    assert req.reduce_only is True
    assert req.client_oid == "legacy-client"
    assert result.client_oid == "legacy-client"
