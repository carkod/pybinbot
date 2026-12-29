"""Paper trading bots use the same bot model and calls as live bots, against
binbot's /paper-trading routes, so they never touch live bots."""

from unittest.mock import Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from pybinbot import (
    AutotradeSettingsSchema,
    BinbotApi,
    BotBase,
    BotModel,
    BotResponse,
    MarketType,
    Status,
)

BASE = "https://production.example"


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(BinbotApi, "_login_service_account", Mock())
    client = BinbotApi(BASE, "service@example.test", "test-password")
    monkeypatch.setattr(
        client, "request", Mock(return_value={"message": "ok", "data": None})
    )
    return client


def test_create_paper_bot_posts_only_the_fields_that_were_set(api):
    bot = BotBase(pair="BTC", market_type=MarketType.FUTURES, stop_loss=3.5)

    result = api.create_paper_bot(bot)

    call = api.request.call_args.kwargs
    assert call["url"] == f"{BASE}/paper-trading"
    assert call["method"] == "POST"
    assert call["json"] == {"pair": "BTC", "market_type": "FUTURES", "stop_loss": 3.5}
    assert isinstance(result, BotResponse)


def test_edit_paper_bot_puts_only_the_named_fields(api):
    bot_id = uuid4()

    api.edit_paper_bot(bot_id, stop_loss=2.5, trailing=False)

    call = api.request.call_args.kwargs
    assert call["url"] == f"{BASE}/paper-trading/{bot_id}"
    assert call["method"] == "PUT"
    assert call["json"] == {"stop_loss": 2.5, "trailing": False}


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ({"stop_los": 1}, TypeError),
        ({"stop_loss": None}, ValueError),
        ({"stop_loss": 150}, ValidationError),
    ],
)
def test_edit_paper_bot_validates_fields_like_a_live_edit(api, fields, error):
    with pytest.raises(error):
        api.edit_paper_bot(uuid4(), **fields)
    api.request.assert_not_called()


def test_activate_paper_bot_posts_to_the_paper_activate_route(api):
    api.request.return_value = {"message": "Activated", "data": {"id": "bot-1"}}

    result = api.activate_paper_bot("bot-1")

    assert result.message == "Activated"
    assert api.request.call_args.kwargs == {
        "url": f"{BASE}/paper-trading/activate/bot-1",
        "method": "POST",
    }


def test_deactivate_paper_bot_posts_to_the_paper_deactivate_route(api):
    api.deactivate_paper_bot("bot-1", algorithmic_close=True)

    assert api.request.call_args.kwargs == {
        "method": "POST",
        "url": f"{BASE}/paper-trading/deactivate/bot-1",
        "params": {"algorithmic_close": True},
    }


def test_get_paper_bots_pages_the_paper_list_with_the_live_filters(api):
    first = BotModel(id=uuid4(), pair="BTC", status=Status.active)
    second = BotModel(id=uuid4(), pair="ETH", status=Status.active)
    api.request.side_effect = [
        {"message": "Bots found", "data": [bot.model_dump(mode="json") for bot in page]}
        for page in ([first, second], [second], [])
    ]

    result = api.get_paper_bots(status=Status.active, start_date=100, page_size=2)

    assert result == [first, second]
    calls = [call.kwargs for call in api.request.call_args_list]
    assert [call["url"] for call in calls] == [f"{BASE}/paper-trading"] * 2
    assert calls[0]["params"] == {
        "include_closed": False,
        "status": "active",
        "start_date": 100,
        "limit": 2,
        "offset": 0,
    }
    assert calls[1]["params"]["offset"] == 2


def test_get_paper_active_pairs_reads_the_paper_route(api):
    api.request.return_value = {"message": "ok", "data": ["BTC", "xyz:TSLA"]}

    assert api.get_paper_active_pairs() == ["BTC", "xyz:TSLA"]
    assert api.request.call_args.kwargs["url"] == f"{BASE}/paper-trading/active-pairs"


def test_get_paper_active_pairs_is_empty_when_binbot_returns_none(api):
    assert api.get_paper_active_pairs() == []


def test_get_paper_autotrade_settings_reads_the_paper_settings(api):
    settings = AutotradeSettingsSchema(max_active_autotrade_bots=4)
    api.request.return_value = {"data": settings.model_dump(mode="json")}

    result = api.get_paper_autotrade_settings()

    assert result.max_active_autotrade_bots == 4
    assert api.request.call_args.kwargs == {
        "url": f"{BASE}/autotrade-settings/paper-trading"
    }
