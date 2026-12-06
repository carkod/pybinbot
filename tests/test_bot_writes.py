from typing import TYPE_CHECKING
from unittest.mock import Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from pybinbot import (
    BinbotApi,
    BotBase,
    BotChanges,
    BotModel,
    DealModel,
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


def saved_bot() -> BotModel:
    return BotModel(
        id=uuid4(),
        pair="SOLUSDTM",
        name="agent",
        market_type=MarketType.FUTURES,
        position=Position.long,
        stop_loss=3,
        trailing=True,
        trailing_profit=4,
        trailing_deviation=2,
        deal=DealModel(opening_price=100, opening_qty=1),
    )


def test_create_bot_posts_the_validated_basebot_as_json(api):
    bot = BotBase(pair="SOLUSDTM", market_type=MarketType.FUTURES, stop_loss=3.5)

    api.create_bot(bot)

    call = api.request.call_args.kwargs
    assert call["url"] == "https://production.example/bot"
    assert call["method"] == "POST"
    assert call["json"] == bot.model_dump(mode="json")
    # JSON-ready: enums are their values, so the body serialises as is.
    assert call["json"]["market_type"] == "FUTURES"


def test_a_botmodel_is_sent_as_a_basebot_without_runtime_fields(api):
    """The API takes a BotBase body; id, deal and orders are not editable input."""
    bot = saved_bot()

    api.create_bot(bot)
    api.edit_bot(bot.id, bot)

    for call in api.request.call_args_list:
        body = call.kwargs["json"]
        assert set(body) == set(BotBase.model_fields)
        assert not {"id", "deal", "orders", "recovery_mode_id"} & set(body)


def test_edit_bot_puts_to_the_bot_id_for_a_string_or_a_uuid(api):
    bot = saved_bot()

    api.edit_bot(bot.id, bot.edited(stop_loss=2.5))
    api.edit_bot(str(bot.id), bot.edited(stop_loss=2.5))

    for call in api.request.call_args_list:
        assert call.kwargs["url"] == f"https://production.example/bot/{bot.id}"
        assert call.kwargs["method"] == "PUT"
        assert call.kwargs["json"]["stop_loss"] == 2.5


def test_edited_changes_only_the_named_fields_and_leaves_the_bot_alone(api):
    bot = saved_bot()

    edit = bot.edited(stop_loss=2.5, trailing_deviation=1.5)

    assert isinstance(edit, BotBase) and not isinstance(edit, BotModel)
    assert (edit.stop_loss, edit.trailing_deviation) == (2.5, 1.5)
    assert edit.trailing_profit == 4 and edit.name == "agent"
    assert edit.position == Position.long
    # The saved bot is untouched.
    assert (bot.stop_loss, bot.trailing_deviation) == (3, 2)


def test_edited_matches_the_basebot_the_api_already_holds(api):
    bot = saved_bot()

    assert (
        bot.edited().model_dump()
        == BotBase.model_validate(bot.model_dump()).model_dump()
    )


@pytest.mark.parametrize("field", ["deal", "orders", "id", "stop_los", "nonsense"])
def test_edited_rejects_fields_that_cannot_be_edited_or_do_not_exist(field):
    with pytest.raises(ValueError, match=f"Not editable bot fields: {field}"):
        saved_bot().edited(**{field: 1})


@pytest.mark.parametrize(
    "changes",
    [{"stop_loss": -5}, {"stop_loss": 150}, {"position": "sideways"}],
)
def test_edited_validates_values_before_anything_is_sent(api, changes):
    with pytest.raises(ValidationError):
        saved_bot().edited(**changes)
    api.request.assert_not_called()


def test_a_dict_still_works_but_is_deprecated(api):
    payload = {"pair": "SOLUSDTM", "stop_loss": 2.5}

    with pytest.deprecated_call(match="create_bot with a dict is deprecated"):
        api.create_bot(payload)
    with pytest.deprecated_call(match="edit_bot with a dict is deprecated"):
        api.edit_bot("bot-1", payload)

    # Unchanged behaviour for existing callers: the dict is sent as given.
    assert [c.kwargs["json"] for c in api.request.call_args_list] == [payload, payload]


def test_typed_calls_raise_no_deprecation_warning(api, recwarn):
    bot = saved_bot()

    api.create_bot(bot)
    api.edit_bot(bot.id, bot.edited(stop_loss=2.5))

    assert not [w for w in recwarn if issubclass(w.category, DeprecationWarning)]


# --- edit_bot with named fields ---------------------------------------------


@pytest.fixture
def editing(api, monkeypatch):
    """An API whose current bot is `saved_bot()`, recording its reads."""
    bot = saved_bot()
    monkeypatch.setattr(api, "get_bot", Mock(return_value=bot))
    return api, bot


def test_edit_bot_changes_only_the_named_fields(editing):
    api, bot = editing

    api.edit_bot(bot.id, stop_loss=2.5, trailing=False)

    call = api.request.call_args.kwargs
    assert call["url"] == f"https://production.example/bot/{bot.id}"
    assert call["method"] == "PUT"
    expected = bot.edited(stop_loss=2.5, trailing=False).model_dump(mode="json")
    assert call["json"] == expected
    # Everything not named is what the bot already had, not a default.
    unchanged = set(expected) - {"stop_loss", "trailing"}
    current = bot.edited().model_dump(mode="json")
    assert {key: call["json"][key] for key in unchanged} == {
        key: current[key] for key in unchanged
    }
    assert call["json"]["trailing_profit"] == 4 and call["json"]["name"] == "agent"


def test_edit_bot_reads_the_current_bot_once_by_string_id(editing):
    api, bot = editing

    api.edit_bot(bot.id, stop_loss=2.5)
    api.edit_bot(str(bot.id), stop_loss=2.5)

    assert [c.args for c in api.get_bot.call_args_list] == [(str(bot.id),)] * 2


def test_edit_bot_with_a_whole_bot_does_not_read_first(editing):
    api, bot = editing

    api.edit_bot(bot.id, bot.edited(stop_loss=2.5))

    api.get_bot.assert_not_called()
    assert api.request.call_args.kwargs["json"]["stop_loss"] == 2.5


def test_edit_bot_refuses_a_whole_bot_together_with_named_fields(editing):
    api, bot = editing

    with pytest.raises(TypeError, match="either a whole bot or changed fields"):
        api.edit_bot(bot.id, bot.edited(), stop_loss=2.5)  # type: ignore[call-overload]
    api.request.assert_not_called()


def test_edit_bot_needs_something_to_change(editing):
    api, bot = editing

    with pytest.raises(TypeError, match="at least one changed field"):
        api.edit_bot(bot.id)  # type: ignore[call-overload]
    api.get_bot.assert_not_called()


@pytest.mark.parametrize("field", ["deal", "orders", "id", "stop_los"])
def test_edit_bot_rejects_unknown_fields_before_any_write(editing, field):
    api, bot = editing

    with pytest.raises(ValueError, match="Not editable bot fields"):
        api.edit_bot(bot.id, **{field: 1})  # type: ignore[call-overload]
    api.request.assert_not_called()


def test_edit_bot_validates_values_before_any_write(editing):
    api, bot = editing

    with pytest.raises(ValidationError):
        api.edit_bot(bot.id, stop_loss=-5)
    api.request.assert_not_called()


def test_the_keyword_types_are_checked_statically(editing):
    """mypy fails this file if these stop being type errors (unused ignore)."""
    api, bot = editing
    if TYPE_CHECKING:
        api.edit_bot(bot.id, stop_loss="wide")  # type: ignore[call-overload]
        api.edit_bot(bot.id, stop_los=3.0)  # type: ignore[call-overload]
    api.edit_bot(bot.id, stop_loss=3.0, position=Position.short)
    assert api.request.call_args.kwargs["json"]["position"] == "short"


def test_botchanges_covers_every_editable_field_and_nothing_else():
    assert set(BotChanges.__annotations__) == set(BotBase.model_fields)


def test_typed_named_edits_raise_no_deprecation_warning(editing, recwarn):
    api, bot = editing

    api.edit_bot(bot.id, stop_loss=2.5)

    assert not [w for w in recwarn if issubclass(w.category, DeprecationWarning)]
