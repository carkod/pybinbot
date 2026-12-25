from pybinbot import BotBase, BotModel, BotUpdate, ExchangeId


def test_a_bot_without_an_exchange_traded_on_kucoin() -> None:
    assert BotModel(pair="BTCUSDTM").exchange_id == ExchangeId.KUCOIN


def test_the_exchange_is_read_from_the_table_and_serialized() -> None:
    bot = BotModel.dump_from_table(
        {"pair": "XBTUSDCM", "exchange_id": "hyperliquid", "deal": {}}
    )

    assert bot.exchange_id == ExchangeId.HYPERLIQUID
    assert bot.model_dump(mode="json")["exchange_id"] == "hyperliquid"


def test_a_client_cannot_submit_an_exchange() -> None:
    # BotBase and BotUpdate are what POST and PUT accept; neither carries it,
    # so a saved bot's exchange cannot be edited through the API.
    assert "exchange_id" not in BotBase.model_fields
    assert "exchange_id" not in BotUpdate.model_fields
    update = BotUpdate.model_validate({"stop_loss": 2, "exchange_id": "okx"})
    assert "exchange_id" not in update.model_fields_set
