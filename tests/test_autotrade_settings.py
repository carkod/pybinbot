from pybinbot.models.autotrade_settings import AutotradeSettingsSchema
from pybinbot.shared.enums import ExchangeId


def test_new_settings_default_to_kucoin_with_autotrade_disabled():
    settings = AutotradeSettingsSchema()

    assert settings.exchange_id == ExchangeId.KUCOIN
    assert settings.fiat == "USDT"
    assert settings.autotrade is False


def test_explicit_exchange_and_fiat_override_initial_defaults():
    settings = AutotradeSettingsSchema(exchange_id=ExchangeId.BINANCE, fiat="EUR")

    assert settings.exchange_id == ExchangeId.BINANCE
    assert settings.fiat == "EUR"
