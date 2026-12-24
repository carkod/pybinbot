from pybinbot import ExchangeId


def test_every_exchange_has_a_display_name() -> None:
    assert {exchange.display_name for exchange in ExchangeId} == {
        "KuCoin",
        "Binance",
        "OKX",
        "Hyperliquid",
    }


def test_display_name_leaves_the_stored_value_unchanged() -> None:
    assert ExchangeId("okx").display_name == "OKX"
    assert ExchangeId.OKX.value == "okx"
    assert ExchangeId.OKX == "okx"
