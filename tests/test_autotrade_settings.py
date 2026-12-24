
from pybinbot.models.autotrade_settings import AutotradeSettingsSchema
from pybinbot.shared.enums import ExchangeId, FiatCurrency


def test_new_settings_default_to_kucoin_with_autotrade_disabled():
    settings = AutotradeSettingsSchema()

    assert settings.exchange_id == ExchangeId.KUCOIN
    assert settings.fiat == "USDT"
    assert settings.autotrade is False


def test_explicit_exchange_and_fiat_override_initial_defaults():
    settings = AutotradeSettingsSchema(exchange_id=ExchangeId.HYPERLIQUID, fiat="USDC")

    assert settings.exchange_id == ExchangeId.HYPERLIQUID
    assert settings.fiat == "USDC"


def test_binbot_fiat_currencies_are_usdt_and_usdc():
    assert [currency.value for currency in FiatCurrency] == ["USDT", "USDC"]


def test_a_stored_unsupported_fiat_still_loads():
    """A setting saved before the restriction must keep loading; only new
    writes are limited to FiatCurrency, by the settings writer."""
    settings = AutotradeSettingsSchema.model_validate({"fiat": "EUR"})

    assert settings.fiat == "EUR"


def test_fiat_is_stored_as_the_plain_currency_code():
    # Consumers build symbols such as f"BTC{fiat}"; an enum member would
    # format as "FiatCurrency.USDC" on current Python versions.
    settings = AutotradeSettingsSchema(fiat=FiatCurrency.USDC)

    assert type(settings.fiat) is str
    assert f"BTC{settings.fiat}" == "BTCUSDC"
