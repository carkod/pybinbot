from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from requests import Timeout

from pybinbot import BinbotApi, BotModel, ExchangeId, Status, SymbolModel
from pybinbot.apis.binbot.exceptions import BinbotErrors
from pybinbot.models.signals import SignalListRecord
from kucoin_universal_sdk.generate.futures.positions.model_get_position_details_resp import (
    GetPositionDetailsResp,
)


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(BinbotApi, "_login_service_account", Mock())
    client = BinbotApi(
        "https://production.example", "service@example.test", "test-password"
    )
    monkeypatch.setattr(client, "request", Mock())
    return client


def test_get_bots_returns_typed_deduplicated_bots_from_every_page(api):
    first = BotModel(id=uuid4(), pair="XBTUSDTM", status=Status.active)
    second = BotModel(id=uuid4(), pair="ETHUSDTM", status=Status.active)
    third = BotModel(id=uuid4(), pair="SOLUSDTM", status=Status.active)
    api.request.side_effect = [
        {"message": "Bots found", "data": [bot.model_dump(mode="json") for bot in page]}
        for page in ([first, second], [second, third], [])
    ]
    result = api.get_bots(
        status=Status.active,
        bot_name="terminal",
        start_date=100,
        end_date=200,
        page_size=2,
    )
    assert result == [first, second, third]
    assert [call.kwargs["params"]["offset"] for call in api.request.call_args_list] == [
        0,
        2,
        4,
    ]
    for call in api.request.call_args_list:
        assert call.kwargs["url"] == "https://production.example/bot"
        assert call.kwargs["timeout"] == (5, 30)
        assert call.kwargs["params"] == {
            "include_closed": False,
            "status": "active",
            "bot_name": "terminal",
            "start_date": 100,
            "end_date": 200,
            "limit": 2,
            "offset": call.kwargs["params"]["offset"],
        }


def test_get_bots_can_include_closed_bots_without_a_status_filter(api):
    api.request.return_value = {"message": "Bots found", "data": []}
    assert api.get_bots(include_closed=True) == []
    assert api.request.call_args.kwargs["params"] == {
        "include_closed": True,
        "limit": 200,
        "offset": 0,
    }


@pytest.mark.parametrize("size", [0, -1])
def test_get_bots_rejects_invalid_page_sizes_before_requesting(api, size):
    with pytest.raises(ValueError, match="page_size"):
        api.get_bots(page_size=size)
    api.request.assert_not_called()


@pytest.mark.parametrize("quantity", [-17, 0, 12])
def test_get_futures_position_returns_typed_signed_or_flat_positions(api, quantity):
    api.request.return_value = {
        "message": "Position found",
        "data": {"symbol": "FOLKSUSDTM", "current_qty": quantity},
    }
    result = api.get_futures_position("folksusdtm")
    assert isinstance(result, GetPositionDetailsResp)
    assert result.symbol == "FOLKSUSDTM"
    assert result.current_qty == quantity
    api.request.assert_called_once_with(
        url="https://production.example/order/kucoin/futures/position/FOLKSUSDTM",
        timeout=(5, 30),
    )


def test_get_signals_sends_typed_filters_and_returns_indicator_payloads(api):
    since = datetime(2026, 12, 2, 12, tzinfo=UTC)
    until = datetime(2026, 12, 2, 13, tzinfo=UTC)
    record = {
        "id": 42,
        "algorithm_name": "skyfall",
        "symbol": "FOLKSUSDTM",
        "generated_at": since.isoformat(),
        "direction": "short",
        "indicators": {"derivatives_positioning": {"timestamp": since.timestamp()}},
    }
    api.request.return_value = {"message": "Signals found", "data": [record]}
    result = api.get_signals(
        symbol="folksusdtm",
        algorithm_name="skyfall",
        current_regime="DOWN",
        autotrade=False,
        since=since,
        until=until,
        limit=20,
        offset=5,
    )
    assert len(result) == 1
    assert isinstance(result[0], SignalListRecord)
    assert result[0].indicators == record["indicators"]
    assert result[0].generated_at == since
    api.request.assert_called_once_with(
        url="https://production.example/signals",
        timeout=(5, 30),
        params={
            "symbol": "FOLKSUSDTM",
            "algorithm_name": "skyfall",
            "current_regime": "DOWN",
            "autotrade": False,
            "since": since.isoformat(),
            "until": until.isoformat(),
            "limit": 20,
            "offset": 5,
            "include_payload": True,
        },
    )


def test_get_signals_accepts_summary_records_without_optional_payloads(api):
    api.request.return_value = {
        "message": "Signals found",
        "data": [
            {
                "id": 1,
                "algorithm_name": "skyfall",
                "symbol": "XBTUSDTM",
                "generated_at": "2026-12-02T12:00:00Z",
                "direction": "short",
            }
        ],
    }
    result = api.get_signals(include_payload=False)
    assert result[0].indicators is None
    assert api.request.call_args.kwargs["params"] == {
        "limit": 100,
        "offset": 0,
        "include_payload": False,
    }


@pytest.mark.parametrize("kwargs", [{"limit": 0}, {"limit": 1001}, {"offset": -1}])
def test_get_signals_enforces_the_api_pagination_bounds(api, kwargs):
    with pytest.raises(ValueError, match="Signals require"):
        api.get_signals(**kwargs)
    api.request.assert_not_called()


@pytest.mark.parametrize(
    "method,args",
    [("get_bots", ()), ("get_signals", ()), ("get_futures_position", ("XBTUSDTM",))],
)
def test_typed_reads_reject_error_responses_instead_of_returning_empty_data(
    api, method, args
):
    api.request.return_value = {"message": "Read rejected", "error": 1}
    with pytest.raises(BinbotErrors):
        getattr(api, method)(*args)
    api.request.assert_called_once()


@pytest.mark.parametrize(
    "method,args",
    [("get_bots", ()), ("get_signals", ()), ("get_futures_position", ("XBTUSDTM",))],
)
def test_typed_read_timeouts_propagate_without_retries(api, method, args):
    api.request.side_effect = Timeout("Unavailable")
    with pytest.raises(Timeout):
        getattr(api, method)(*args)
    api.request.assert_called_once()


def test_invalid_signal_rows_cannot_be_returned_as_typed_signals(api):
    api.request.return_value = {"message": "Signals found", "data": [{"id": 1}]}
    with pytest.raises(ValidationError):
        api.get_signals()


@pytest.mark.parametrize(
    "active,params",
    [(None, None), (True, {"active": "true"}), (False, {"active": "false"})],
)
def test_get_symbols_filters_by_active_only_when_asked(api, active, params):
    api.request.return_value = {
        "message": "Successfully retrieved active symbols",
        "data": [{"id": "SOLUSDTM", "exchange_id": "kucoin", "active": True}],
    }

    symbols = api.get_symbols() if active is None else api.get_symbols(active=active)

    assert [symbol.id for symbol in symbols] == ["SOLUSDTM"]
    api.request.assert_called_once_with(
        url="https://production.example/symbols", params=params
    )


@pytest.mark.parametrize("active_pairs", [[], ["ADAUSDTM"]])
def test_excluded_symbols_include_blacklisted_pairs_with_or_without_active_bots(
    api, monkeypatch, active_pairs
):
    symbols = [
        SymbolModel(id="SOLUSDTM", exchange_id=ExchangeId.KUCOIN, base_asset="SOL"),
        SymbolModel(
            id="BANUSDTM", exchange_id=ExchangeId.KUCOIN, base_asset="BAN", active=False
        ),
        SymbolModel(
            id="SNXXUSDTM",
            exchange_id=ExchangeId.KUCOIN,
            base_asset="SNXX",
            active=False,
            blacklist_reason="Delisted from KuCoin futures",
        ),
        SymbolModel(id="ADAUSDTM", exchange_id=ExchangeId.KUCOIN, base_asset="ADA"),
    ]
    monkeypatch.setattr(api, "get_active_pairs", Mock(return_value=active_pairs))
    monkeypatch.setattr(api, "get_symbols", Mock(return_value=symbols))

    assert sorted(api.filter_excluded_symbols()) == sorted(
        ["BANUSDTM", "SNXXUSDTM", *active_pairs]
    )
