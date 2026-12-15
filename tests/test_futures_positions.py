"""One request reads every open futures position, so callers that check many
symbols make one KuCoin call instead of one call per symbol."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
from kucoin_universal_sdk.generate.futures.positions.model_get_position_list_data import (
    GetPositionListData,
)
from requests import Timeout

from pybinbot import BinbotApi, KucoinFutures
from pybinbot.apis.binbot.exceptions import BinbotErrors


def _make_futures() -> Any:
    """Bypass KucoinFutures.__init__ to avoid SDK side effects."""
    futures: Any = object.__new__(KucoinFutures)
    futures.futures_positions_api = MagicMock()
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
    futures = _make_futures()
    positions = [
        GetPositionListData(symbol="FOLKSUSDTM", current_qty=-17),
        GetPositionListData(symbol="XBTUSDTM", current_qty=3),
    ]
    futures.futures_positions_api.get_position_list.return_value = SimpleNamespace(
        data=positions,
        common_response=SimpleNamespace(rate_limit=SimpleNamespace(remaining=1999)),
    )

    assert futures.get_futures_positions("USDT") == positions
    futures.futures_positions_api.get_position_list.assert_called_once()
    request = futures.futures_positions_api.get_position_list.call_args.args[0]
    assert request.currency == "USDT"
    futures.check_rate_limit.assert_called_once_with(1999, "get_position_list")


def test_kucoin_position_list_without_open_positions_is_empty():
    futures = _make_futures()
    futures.futures_positions_api.get_position_list.return_value = SimpleNamespace(
        data=None,
        common_response=SimpleNamespace(rate_limit=SimpleNamespace(remaining=1999)),
    )

    assert futures.get_futures_positions("USDT") == []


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


def test_binbot_positions_read_rejects_error_responses(api):
    api.request.return_value = {"message": "Read rejected", "error": 1}
    with pytest.raises(BinbotErrors):
        api.get_futures_positions()


def test_binbot_positions_read_timeouts_propagate_without_retries(api):
    api.request.side_effect = Timeout("Unavailable")
    with pytest.raises(Timeout):
        api.get_futures_positions()
    api.request.assert_called_once()
