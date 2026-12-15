"""One request reads every open futures position, so callers that check many
symbols make one KuCoin call instead of one call per symbol."""

import json
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
from pydantic import ValidationError
from kucoin_universal_sdk.generate.futures.positions.model_get_position_list_data import (
    GetPositionListData,
)
from kucoin_universal_sdk.generate.futures.positions.model_get_position_list_resp import (
    GetPositionListResp,
)
from kucoin_universal_sdk.internal.infra.default_transport import DefaultTransport
from requests import Response, Timeout

from pybinbot import BinbotApi, KucoinFutures
from pybinbot.apis.binbot.exceptions import BinbotErrors


def _make_futures(rows: list[dict] | None) -> Any:
    """Return KuCoin's wire-format position list through the SDK's own decoder.

    KucoinFutures.__init__ is bypassed to avoid SDK side effects. The response
    still goes through DefaultTransport.process_response, which is where the
    SDK hides decode errors.
    """
    wire = Response()
    wire.status_code = 200
    wire.headers.update({"gw-ratelimit-remaining": "1999"})
    wire._content = json.dumps({"code": "200000", "data": rows}).encode()
    transport: Any = object.__new__(DefaultTransport)
    futures: Any = object.__new__(KucoinFutures)
    futures.futures_positions_api = MagicMock()
    futures.futures_positions_api.get_position_list.side_effect = lambda _request: (
        transport.process_response(wire, GetPositionListResp())
    )
    futures.check_rate_limit = MagicMock()
    return futures


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(BinbotApi, "_login_service_account", Mock())
    client = BinbotApi(
        "https://production.example", "service@example.test", "test-password"
    )
    monkeypatch.setattr(client, "request", Mock())
    return client


def test_kucoin_position_list_reads_every_position_of_a_currency_in_one_call():
    futures = _make_futures(
        [
            {"symbol": "FOLKSUSDTM", "currentQty": -17, "positionSide": "BOTH"},
            {"symbol": "XBTUSDTM", "currentQty": 3, "positionSide": "BOTH"},
        ]
    )

    result = futures.get_futures_positions("USDT")

    assert [(p.symbol, p.current_qty) for p in result] == [
        ("FOLKSUSDTM", -17),
        ("XBTUSDTM", 3),
    ]
    futures.futures_positions_api.get_position_list.assert_called_once()
    request = futures.futures_positions_api.get_position_list.call_args.args[0]
    assert request.currency == "USDT"
    futures.check_rate_limit.assert_called_once_with(1999, "get_position_list")


@pytest.mark.parametrize("rows", [[], None])
def test_kucoin_position_list_without_open_positions_is_empty(rows):
    assert _make_futures(rows).get_futures_positions("USDT") == []


def test_hedge_mode_rows_raise_instead_of_reading_as_no_positions():
    # The SDK decoder accepts only BOTH and its transport hides the failure,
    # which would otherwise report an account with open positions as flat.
    futures = _make_futures(
        [
            {"symbol": "XBTUSDTM", "currentQty": 3, "positionSide": "LONG"},
            {"symbol": "XBTUSDTM", "currentQty": -2, "positionSide": "SHORT"},
        ]
    )
    with pytest.raises(ValueError, match="one-way position mode"):
        futures.get_futures_positions("USDT")


def test_binbot_positions_read_returns_typed_positions_in_one_request(api):
    api.request.return_value = {
        "message": "Positions found",
        "data": [
            {"symbol": "FOLKSUSDTM", "current_qty": -17},
            {"symbol": "XBTUSDTM", "current_qty": 3},
        ],
    }

    result = api.get_futures_positions()

    assert all(isinstance(position, GetPositionListData) for position in result)
    assert [(p.symbol, p.current_qty) for p in result] == [
        ("FOLKSUSDTM", -17),
        ("XBTUSDTM", 3),
    ]
    api.request.assert_called_once_with(
        url="https://production.example/order/kucoin/futures/positions",
        timeout=(5, 30),
    )


def test_hedge_mode_rows_fail_instead_of_being_read_as_one_way_positions(api):
    # One symbol with two hedge-mode rows must not become one netted position.
    api.request.return_value = {
        "message": "Positions found",
        "data": [
            {"symbol": "XBTUSDTM", "current_qty": 3, "positionSide": "LONG"},
            {"symbol": "XBTUSDTM", "current_qty": -2, "positionSide": "SHORT"},
        ],
    }
    with pytest.raises(ValidationError):
        api.get_futures_positions()


def test_binbot_positions_read_rejects_error_responses(api):
    api.request.return_value = {"message": "Read rejected", "error": 1}
    with pytest.raises(BinbotErrors):
        api.get_futures_positions()


def test_binbot_positions_read_timeouts_propagate_without_retries(api):
    api.request.side_effect = Timeout("Unavailable")
    with pytest.raises(Timeout):
        api.get_futures_positions()
    api.request.assert_called_once()
