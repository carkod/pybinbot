import pytest

from pybinbot.models.symbol import SymbolModel


def test_symbol_update_payload_contains_only_passed_fields() -> None:
    payload = SymbolModel.to_update_payload(id="BTCUSDTM", futures_leverage=2)

    assert payload == {"id": "BTCUSDTM", "futures_leverage": 2}


def test_symbol_update_payload_omits_none_values() -> None:
    payload = SymbolModel.to_update_payload(id="BTCUSDTM", active=None)

    assert payload == {"id": "BTCUSDTM"}


def test_symbol_update_payload_validates_model_constraints() -> None:
    with pytest.raises(ValueError, match="less than or equal to 3"):
        SymbolModel.to_update_payload(id="BTCUSDTM", futures_leverage=4)


def test_symbol_update_payload_rejects_unknown_fields() -> None:
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        SymbolModel.to_update_payload(pair="BTCUSDTM")


def test_symbol_multiplier_defaults_to_one() -> None:
    symbol = SymbolModel(id="BTCUSDT", exchange_id="binance")

    assert symbol.multiplier == 1.0


def test_exchange_increments_are_optional_until_reingested() -> None:
    symbol = SymbolModel(id="SOLUSDTM", exchange_id="kucoin")

    assert symbol.tick_size is None and symbol.lot_size is None


def test_exchange_increments_keep_non_decimal_ticks_exactly() -> None:
    symbol = SymbolModel.model_validate(
        {"id": "SOLUSDTM", "exchange_id": "kucoin", "tick_size": 0.05, "lot_size": 1}
    )

    assert symbol.tick_size == 0.05 and symbol.lot_size == 1.0


def test_exchange_symbol_keeps_the_exchange_name_for_the_pair() -> None:
    symbol = SymbolModel(id="XBTUSDTM", exchange_id="okx", symbol="BTC-USDT-SWAP")

    assert symbol.id == "XBTUSDTM"
    assert symbol.symbol == "BTC-USDT-SWAP"


def test_exchange_symbol_defaults_to_id_when_the_api_omits_it() -> None:
    symbol = SymbolModel.model_validate({"id": "SOLUSDTM", "exchange_id": "kucoin"})

    assert symbol.symbol == "SOLUSDTM"


def test_rounding_and_leverage_fields_default_to_fixed_tick_exchanges() -> None:
    symbol = SymbolModel(id="XBTUSDTM", exchange_id="kucoin", tick_size=0.1)

    assert symbol.price_significant_figures is None
    assert symbol.max_leverage is None


def test_hyperliquid_symbol_keeps_its_rounding_and_leverage_limits() -> None:
    symbol = SymbolModel(
        id="GALAUSDCM",
        exchange_id="hyperliquid",
        symbol="GALA",
        price_precision=6,
        price_significant_figures=5,
        max_leverage=3,
    )

    assert symbol.symbol == "GALA"
    assert (symbol.price_significant_figures, symbol.max_leverage) == (5, 3)
