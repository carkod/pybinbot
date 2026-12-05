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
        SymbolModel.to_update_payload(symbol="BTCUSDTM")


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
