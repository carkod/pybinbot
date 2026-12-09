from unittest.mock import Mock
from uuid import uuid4

import pytest

from pydantic import ValidationError

from pybinbot import (
    NULLABLE_BOT_FIELDS,
    BinbotApi,
    BotBase,
    BotUpdate,
    MarketType,
    Position,
)


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(BinbotApi, "_login_service_account", Mock())
    client = BinbotApi(
        "https://production.example", "service@example.test", "test-password"
    )
    monkeypatch.setattr(
        client, "request", Mock(return_value={"message": "ok", "data": None})
    )
    return client


def test_create_bot_posts_only_the_fields_that_were_set(api):
    bot = BotBase(pair="SOLUSDTM", market_type=MarketType.FUTURES, stop_loss=3.5)

    api.create_bot(bot)

    call = api.request.call_args.kwargs
    assert call["url"] == "https://production.example/bot"
    assert call["method"] == "POST"
    assert call["json"] == {
        "pair": "SOLUSDTM",
        "market_type": "FUTURES",  # enums are JSON-ready
        "stop_loss": 3.5,
    }


def test_create_bot_leaves_leverage_to_binbot_unless_it_was_set(api):
    """Binbot uses the symbol's leverage only when the field is absent."""
    api.create_bot(BotBase(pair="SOLUSDTM", market_type=MarketType.FUTURES))

    assert "futures_leverage" not in api.request.call_args.kwargs["json"]


@pytest.mark.parametrize("how", ["constructor", "assignment", "validated"])
def test_an_explicit_1x_leverage_is_sent_however_it_was_set(api, how):
    if how == "constructor":
        bot = BotBase(pair="SOLUSDTM", futures_leverage=1)
    elif how == "assignment":
        bot = BotBase(pair="SOLUSDTM")
        bot.futures_leverage = 1
    else:
        bot = BotBase.model_validate({"pair": "SOLUSDTM", "futures_leverage": 1})

    api.create_bot(bot)

    assert api.request.call_args.kwargs["json"]["futures_leverage"] == 1


@pytest.mark.parametrize("as_uuid", [False, True])
def test_edit_bot_puts_only_the_named_fields(api, as_uuid):
    bot_id = uuid4()

    api.edit_bot(bot_id if as_uuid else str(bot_id), stop_loss=2.5, trailing=False)

    call = api.request.call_args.kwargs
    assert call["url"] == f"https://production.example/bot/{bot_id}"
    assert call["method"] == "PUT"
    # Nothing else is sent, so nothing else can be reset by Binbot.
    assert call["json"] == {"stop_loss": 2.5, "trailing": False}


def test_edit_bot_sends_enums_as_json_values(api):
    api.edit_bot(uuid4(), position=Position.short, market_type=MarketType.FUTURES)

    assert api.request.call_args.kwargs["json"] == {
        "position": "short",
        "market_type": "FUTURES",
    }


def test_a_field_that_may_be_empty_can_be_cleared_explicitly(api):
    api.edit_bot(uuid4(), recovery_params=None, entry_price=None)

    assert api.request.call_args.kwargs["json"] == {
        "recovery_params": None,
        "entry_price": None,
    }


@pytest.mark.parametrize("field", ["stop_los", "deal", "orders", "id"])
def test_edit_bot_rejects_an_unknown_field_before_any_request(api, field):
    with pytest.raises(TypeError, match=f"unknown bot fields: {field}"):
        api.edit_bot(uuid4(), **{field: 1})
    api.request.assert_not_called()


@pytest.mark.parametrize(
    "fields",
    [
        {"stop_loss": -5},
        {"stop_loss": 150},
        {"futures_leverage": 9},
        {"position": "sideways"},
        {"fiat_order_size": -1},
        {"pair": ""},
    ],
)
def test_edit_bot_validates_values_before_any_request(api, fields):
    with pytest.raises(ValidationError):
        api.edit_bot(uuid4(), **fields)
    api.request.assert_not_called()


@pytest.mark.parametrize("field", ["stop_loss", "name", "status", "trailing", "pair"])
def test_none_is_rejected_for_a_field_that_cannot_be_empty(api, field):
    with pytest.raises(ValueError, match="cannot be None"):
        api.edit_bot(uuid4(), **{field: None})
    api.request.assert_not_called()


def test_an_edit_with_no_fields_changes_nothing_and_is_still_a_valid_call(api):
    api.edit_bot(uuid4())

    assert api.request.call_args.kwargs["json"] == {}


def test_botupdate_is_a_botbase_so_it_cannot_drift_from_it():
    assert issubclass(BotUpdate, BotBase)
    assert set(BotUpdate.model_fields) == set(BotBase.model_fields)


def test_the_nullable_fields_come_from_botbase_itself():
    assert NULLABLE_BOT_FIELDS == {"signal_id", "entry_price", "recovery_params"}


def test_only_the_fields_passed_are_marked_as_set():
    update = BotUpdate(stop_loss=2.5)

    assert update.model_fields_set == {"stop_loss"}
    assert update.model_dump(exclude_unset=True) == {"stop_loss": 2.5}
    assert update.fiat == "USDC"  # a default exists on the instance, never sent


@pytest.mark.parametrize(
    "fields",
    [
        {"dynamic_position_sizing": True},
        {"entry_mode": "conditional_limit"},
        {"entry_mode": "conditional_limit", "entry_price": 100},
    ],
)
def test_cross_field_rules_do_not_judge_a_partial_edit_against_defaults(fields):
    """The server checks these on the merged bot; here they would misfire."""
    assert BotUpdate(**fields).model_fields_set == set(fields)


def test_an_empty_pair_is_still_rejected_but_leaving_it_out_is_fine():
    with pytest.raises(ValidationError, match="Pair field must be filled"):
        BotUpdate(pair="")
    assert "pair" not in BotUpdate(stop_loss=1).model_fields_set


def test_the_server_model_ignores_extra_keys_like_a_whole_terminal_bot():
    update = BotUpdate.model_validate(
        {"stop_loss": 2.5, "id": "x", "deal": {}, "orders": [], "unknown": 1}
    )

    assert update.model_fields_set == {"stop_loss"}
    assert update.model_dump(exclude_unset=True) == {"stop_loss": 2.5}
