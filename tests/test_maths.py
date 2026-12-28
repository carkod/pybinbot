import pytest

from pybinbot.shared import maths
from pybinbot.shared.enums import Position
from pybinbot.shared.maths import (
    protective_stop_price,
    ceil_price_to_tick,
    floor_price_to_tick,
    resolve_tick_size,
    stop_limit_price,
)


def test_coerce_number():
    assert maths.coerce_number("3.14") == 3.14
    assert maths.coerce_number(2) == 2.0
    assert maths.coerce_number(None) is None
    assert maths.coerce_number("not-a-number") is None
    assert maths.coerce_number(float("nan")) is None
    assert maths.coerce_number(float("inf")) is None


def test_coerce_number_is_exported_from_top_level_package():
    from pybinbot import coerce_number

    assert coerce_number("3.14") == 3.14


def test_ema():
    assert maths.ema([1.0], 3) == [1.0]
    values = maths.ema([1.0, 2.0, 3.0, 4.0], 3)
    assert values[0] == 1.0
    assert values[-1] == pytest.approx(3.125)


def test_ema_is_exported_from_top_level_package():
    from pybinbot import ema

    assert ema([1.0, 2.0], 3) == pytest.approx([1.0, 1.5])


def test_ensure_float():
    assert maths.ensure_float("3.14") == 3.14
    assert maths.ensure_float(2) == 2.0
    assert maths.ensure_float(2.5) == 2.5


def test_supress_trailing():
    assert maths.supress_trailing("3.14000") == 3.14
    assert maths.supress_trailing(2.05e-5) == 0.0000205
    assert maths.supress_trailing(3.140000004) == 3.140000004


def test_round_numbers():
    assert maths.round_numbers(3.14159, 2) == 3.14
    assert maths.round_numbers(3.999, 0) == 3
    assert maths.round_numbers(2, 3) == 2.0


def test_round_numbers_ceiling():
    assert maths.round_numbers_ceiling(3.14159, 2) == 3.15
    assert maths.round_numbers_ceiling(3.0001, 0) == 4.0


def test_round_numbers_floor_is_a_deprecated_round_numbers():
    with pytest.deprecated_call(match="Use round_numbers"):
        assert maths.round_numbers_floor(3.14159, 2) == 3.14
    with pytest.deprecated_call():
        result = maths.round_numbers_floor(3.999, 0)
    # Existing callers keep receiving a float.
    assert result == 3.0 and type(result) is float


@pytest.mark.parametrize("value", [2.3, 1.15, 0.29, 4.35, 0.07, 1.1, 0.000123])
@pytest.mark.parametrize(
    "rounding",
    [maths.round_numbers, maths.round_numbers_ceiling],
)
def test_values_already_on_the_grid_are_unchanged(rounding, value):
    # Binary floats made 2.3 floor to 2.29 and 1.1 ceil to 1.11.
    assert rounding(value, 6 if value < 0.001 else 2) == value


def test_round_numbers_floors_and_ceiling_rounds_up():
    assert maths.round_numbers(1.2059, 2) == 1.2
    assert maths.round_numbers_ceiling(1.2001, 2) == 1.21
    # Negative values move away from zero for floor, towards zero for ceiling.
    assert maths.round_numbers(-1.231, 2) == -1.24
    assert maths.round_numbers_ceiling(-1.239, 2) == -1.23


def test_rounding_keeps_return_types():
    assert maths.round_numbers(3.7, 0) == 3 and type(maths.round_numbers(3.7, 0)) is int
    assert type(maths.round_numbers(3.7, 2)) is float
    assert type(maths.round_numbers_ceiling(3.2, 0)) is float
    assert maths.round_numbers("2.30", 2) == 2.3


def test_rounding_handles_large_values_and_negative_decimals():
    assert maths.round_numbers(1e30, 6) == 1e30
    assert maths.round_numbers(1234.5, -2) == 1200
    assert maths.round_numbers_ceiling(1234.5, -2) == 1300.0


@pytest.mark.parametrize(
    "value,error", [(float("nan"), ValueError), (float("inf"), OverflowError)]
)
def test_rounding_rejects_non_finite_values(value, error):
    with pytest.raises(error):
        maths.round_numbers(value, 2)


def test_supress_notation():
    assert maths.supress_notation(8e-5, 5) == "0.00008"
    assert maths.supress_notation(123.456, 2) == "123.46"


def test_interval_to_millisecs():
    assert maths.interval_to_millisecs("5m") == 300000
    assert maths.interval_to_millisecs("2h") == 7200000
    assert maths.interval_to_millisecs("1d") == 86400000
    assert maths.interval_to_millisecs("1w") == 432000000
    assert maths.interval_to_millisecs("1M") == 2592000000
    assert maths.interval_to_millisecs("10x") == 0


def test_format_ts():
    from datetime import datetime

    dt = datetime(2024, 1, 2, 3, 4, 5, 6789)
    assert maths.format_ts(dt).startswith("2024-01-02 03:04:05.")


def test_zero_remainder():
    assert maths.zero_remainder(5) == 5
    assert maths.zero_remainder(7) == 7


def test_floor_price_to_tick_uses_exact_increment_not_decimal_precision():
    assert floor_price_to_tick(1.063, 0.005) == 1.06


def test_ceil_price_to_tick_uses_exact_increment_not_decimal_precision():
    assert ceil_price_to_tick(1.061, 0.005) == 1.065


@pytest.mark.parametrize("tick_size", [0, -0.01, float("nan")])
def test_floor_price_to_tick_rejects_invalid_tick_size(tick_size):
    with pytest.raises(ValueError, match="Tick size must be positive"):
        floor_price_to_tick(1.0, tick_size)


def test_resolve_tick_size_prefers_exchange_tick_over_precision():
    assert resolve_tick_size("0.005", 2) == 0.005
    assert resolve_tick_size(None, 4) == 0.0001


@pytest.mark.parametrize(
    "position,expected_limit", [(Position.long, 97.51), (Position.short, 102.51)]
)
def test_stop_limit_price_sits_offset_past_stop_on_tick(position, expected_limit):
    stop_price = 102.0 if position == Position.short else 98.0

    assert stop_limit_price(stop_price, position, tick_size=0.01) == expected_limit


def test_stop_limit_price_rounds_away_from_stop_on_coarse_ticks():
    """FHEUSDTM: SL 0.02249 on a 0.00001 tick rests the sell at 0.02237."""
    assert stop_limit_price(0.02249, Position.long, tick_size=0.00001) == 0.02237
    # 1.005 * 1.063 = 1.068315 rounds up to the next 0.005 tick, never down.
    assert stop_limit_price(1.063, Position.short, tick_size=0.005) == 1.07


@pytest.mark.parametrize(
    "increment,places",
    [
        ("0.010", 2),
        (0.01, 2),
        (0.0001, 4),
        (1e-05, 5),
        ("5E-5", 5),
        (0.05, 2),
        ("1", 0),
        (1, 0),
        (100.0, 0),
        ("1E+1", 0),
    ],
)
def test_decimal_places_ignore_trailing_zeros_and_whole_numbers(increment, places):
    assert maths.decimal_places(increment) == places


@pytest.mark.parametrize("places", [0, 1, 2, 5, 8])
def test_decimal_places_inverts_resolve_tick_size(places):
    assert maths.decimal_places(maths.resolve_tick_size(None, places)) == places


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), "abc"])
def test_decimal_places_rejects_non_finite_increments(bad):
    with pytest.raises((ValueError, ArithmeticError)):
        maths.decimal_places(bad)


def test_binance_precisions_normalise_padded_filters(monkeypatch):
    from pybinbot.apis.binance.base import BinanceApi

    api = BinanceApi("key", "secret")
    monkeypatch.setattr(api, "price_filter_by_symbol", lambda *_: "0.01000000")
    monkeypatch.setattr(api, "lot_size_by_symbol", lambda *_: "1.00000000")

    assert api._calculate_price_precision("BTCUSDT") == 2
    assert api._calculate_qty_precision("BTCUSDT") == 0


@pytest.mark.parametrize(
    ("price", "price_precision", "expected_floor"),
    [
        # Examples from Hyperliquid's tick and lot size rules (perps: 6 - szDecimals).
        (1234.56, 1, 1234.5),  # 5 significant figures
        (0.0012345, 6, 0.001234),  # szDecimals 0: no more than 6 decimals
        (0.012345, 5, 0.01234),  # szDecimals 1: no more than 5 decimals
        (123456.7, 1, 123456),  # whole numbers are always allowed
        (49679.37, 1, 49679),
    ],
)
def test_hyperliquid_prices_round_to_significant_figures_and_decimals(
    price, price_precision, expected_floor
):
    tick = maths.tick_size_at_price(
        price, None, price_precision, price_significant_figures=5
    )

    assert floor_price_to_tick(price, tick) == expected_floor


def test_hyperliquid_stop_never_rounds_tighter_than_the_stop():
    # A short's stop rounds up, a long's rounds down, at the price's own tick.
    tick = maths.tick_size_at_price(2.34567, None, 4, price_significant_figures=5)

    assert ceil_price_to_tick(2.34567, tick) == 2.3457
    assert floor_price_to_tick(2.34567, tick) == 2.3456


def test_fixed_tick_exchanges_keep_their_tick_at_every_price():
    assert maths.tick_size_at_price(49679.37, 0.1, 1) == 0.1
    assert maths.tick_size_at_price(0.5, None, 3) == 0.001


def test_to_float_reads_unset_values_as_the_default():
    assert maths.to_float(None) == 0.0
    assert maths.to_float("", default=1.5) == 1.5
    assert maths.to_float("0.0012") == 0.0012


def test_to_float_never_reads_a_broken_value_as_zero():
    with pytest.raises(ValueError):
        maths.to_float("not-a-number")


@pytest.mark.parametrize(
    ("side", "stop", "is_loss"),
    [
        (maths.OrderSide.sell, maths.StopDirection.down, True),
        (maths.OrderSide.buy, maths.StopDirection.up, True),
        (maths.OrderSide.sell, maths.StopDirection.up, False),
        (maths.OrderSide.buy, maths.StopDirection.down, False),
    ],
)
def test_stop_direction_and_side_select_stop_loss_or_take_profit(side, stop, is_loss):
    assert maths.stop_is_loss(side, stop) is is_loss


@pytest.mark.parametrize(
    "anchor,pct,direction,expected",
    [
        (100.0, 2.34, 1, 97.65),
        (100.0, 2.34, -1, 102.35),
        (0.14, 5.0, -1, 0.147),
        (0.00004, 1.0, 1, 0.0),
        (1.0, 150.0, 1, 0.0),
    ],
)
def test_protective_stop_rounds_away_from_the_market(
    anchor: float, pct: float, direction: int, expected: float
) -> None:
    tick = 0.05 if anchor == 100.0 else 0.0001
    assert protective_stop_price(anchor, pct, direction, tick) == expected


@pytest.mark.parametrize("anchor,direction", [(1.25, 1), (1.22, -1)])
def test_protective_stop_does_not_cross_its_floor(
    anchor: float, direction: int
) -> None:
    stop = protective_stop_price(anchor, 5, direction, 0.0001, floor_at=1.2345)
    assert stop == 1.2345
