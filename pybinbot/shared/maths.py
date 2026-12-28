import math
import re
from decimal import ROUND_CEILING, ROUND_FLOOR, Context, Decimal
from datetime import datetime
from typing import Any, cast
from warnings import deprecated

from pybinbot.shared.enums import OrderSide, Position, StopDirection

# Native stop-limit: after the trigger, the exchange rests a reduce-only limit
# this far past the stop price, so a fill never goes deeper into a wick.
STOP_LIMIT_OFFSET_RATIO = 0.005  # 0.5% of the stop price


def coerce_number(value: Any) -> float | None:
    try:
        parsed = float(value)
    except TypeError, ValueError:
        return None
    if not math.isfinite(parsed):
        return None
    return parsed


def to_float(value: Any, default: float = 0.0) -> float:
    """Parse a number that an exchange sends as a string.

    None or "" mean "not set" and give `default`. Any other value that is not
    a number raises, so a broken payload is never read as 0 (unlike
    coerce_number, which returns None for it).
    """
    if value in (None, ""):
        return default
    return float(value)


def stop_is_loss(side: OrderSide, stop: StopDirection) -> bool:
    """A sell that fires on a fall, or a buy that fires on a rise, protects a
    position (stop loss). The opposite pairs take profit."""
    return (side == OrderSide.sell and stop == StopDirection.down) or (
        side == OrderSide.buy and stop == StopDirection.up
    )


def ema(values: list[float], span: int) -> list[float]:
    """Exponential moving average, seeded with the series' first value."""
    alpha = 2 / (span + 1)
    ema_values = [values[0]]
    for value in values[1:]:
        ema_values.append(alpha * value + (1 - alpha) * ema_values[-1])
    return ema_values


def ensure_float(value: str | int | float) -> float:
    if isinstance(value, str) or isinstance(value, int):
        return float(value)

    return value


def supress_trailing(value: str | float | int) -> float:
    """
    Supress trailing 0s without changing the numeric value.

    Also attempts to normalise away scientific notation for small
    numbers while preserving the original value.
    """
    # Use Decimal(str(value)) to avoid binary float rounding issues
    dec = Decimal(str(value))
    # Normalise to remove redundant trailing zeros while preserving value
    dec = dec.normalize()
    return float(dec)


def _quantize_decimals(
    value: float | int | str, decimals: int, rounding: str
) -> Decimal:
    """Round in decimal, never in binary floating point.

    ``math.floor(2.3 * 100) / 100`` returns 2.29, because ``2.3 * 100`` is
    229.99999999999997 as a float. Decimal(str(...)) starts from the shortest
    representation of the float (``"2.3"``), so a value already on the grid
    stays unchanged.
    """
    number = float(value)
    if math.isnan(number):
        raise ValueError("cannot round NaN")
    if math.isinf(number):
        raise OverflowError("cannot round an infinite value")
    exponent = Decimal(1).scaleb(-int(decimals))
    # Prices and quantities are small, but keep large values exact as well.
    return Decimal(str(number)).quantize(
        exponent, rounding=rounding, context=Context(prec=200)
    )


def round_numbers(value: float | int, decimals=6) -> float | int:
    """Round down (towards negative infinity) to ``decimals`` places.

    Flooring keeps quantities and amounts within what is available.
    """
    result = _quantize_decimals(value, decimals, ROUND_FLOOR)
    if decimals == 0:
        return int(result)
    return float(result)


def round_numbers_ceiling(value, decimals=6):
    """Round up (towards positive infinity) to ``decimals`` places."""
    return float(_quantize_decimals(value, decimals, ROUND_CEILING))


@deprecated("Use round_numbers, which already rounds down")
def round_numbers_floor(value, decimals=6):
    """Deprecated duplicate of ``round_numbers``.

    Kept for existing callers. It always returns a float, including when
    ``decimals`` is 0, where ``round_numbers`` returns an int.
    """
    return float(round_numbers(value, decimals))


def decimal_places(increment: float | str | int) -> int:
    """Decimal places of an exchange increment such as a tick or lot size.

    The inverse of ``resolve_tick_size``. Trailing zeros are dropped (``"0.010"``
    has 2 places, not 3) and a whole-number increment has 0, including as a float
    (``100.0``) or in exponent form (``"1E+1"``).
    """
    exponent = Decimal(str(increment)).normalize().as_tuple().exponent
    if not isinstance(exponent, int):
        raise ValueError(f"Not a finite increment: {increment!r}")
    return max(0, -exponent)


def resolve_tick_size(tick_size: float | str | None, price_precision: int) -> float:
    """Exchange tick size, or one unit of ``price_precision`` when omitted."""
    if tick_size is None:
        return 10**-price_precision
    return float(tick_size)


def tick_size_at_price(
    price: float,
    tick_size: float | str | None,
    price_precision: int,
    price_significant_figures: int | None = None,
) -> float:
    """The exchange's price increment at ``price``.

    Exchanges with a fixed tick (KuCoin) leave ``price_significant_figures``
    unset and get ``resolve_tick_size``. Hyperliquid instead allows up to
    ``price_significant_figures`` significant figures and at most
    ``price_precision`` decimals, and always allows whole numbers, so the
    increment grows with the price: 1 at 49,679 and 0.0001 at 1.2345.
    Pass the result to ``floor_price_to_tick`` or ``ceil_price_to_tick``.
    """
    if price_significant_figures is None:
        return resolve_tick_size(tick_size, price_precision)
    if not math.isfinite(price) or price <= 0:
        raise ValueError("Price must be positive")
    magnitude = Decimal(str(price)).adjusted()
    increment = Decimal(1).scaleb(magnitude - price_significant_figures + 1)
    increment = min(increment, Decimal(1))
    increment = max(increment, Decimal(1).scaleb(-price_precision))
    return float(increment)


def floor_price_to_tick(price: float, tick_size: float) -> float:
    """Floor a positive price to an exact exchange tick boundary."""
    if not math.isfinite(price) or price <= 0:
        raise ValueError("Price must be positive")
    if not math.isfinite(tick_size) or tick_size <= 0:
        raise ValueError("Tick size must be positive")

    price_decimal = Decimal(str(price))
    tick_decimal = Decimal(str(tick_size))
    ticks = (price_decimal / tick_decimal).to_integral_value(rounding=ROUND_FLOOR)
    quantized_price = ticks * tick_decimal
    if quantized_price <= 0:
        raise ValueError("Price is below one exchange tick")
    return float(quantized_price)


def ceil_price_to_tick(price: float, tick_size: float) -> float:
    """Ceil a positive price to an exact exchange tick boundary."""
    if not math.isfinite(price) or price <= 0:
        raise ValueError("Price must be positive")
    if not math.isfinite(tick_size) or tick_size <= 0:
        raise ValueError("Tick size must be positive")

    price_decimal = Decimal(str(price))
    tick_decimal = Decimal(str(tick_size))
    ticks = (price_decimal / tick_decimal).to_integral_value(rounding=ROUND_CEILING)
    return float(ticks * tick_decimal)


def protective_stop_price(
    anchor: float,
    distance_pct: float,
    direction: int,
    tick_size: float,
    *,
    floor_at: float | None = None,
) -> float:
    """A protective stop `distance_pct` away from `anchor`, on the tick grid.

    A long (`direction` 1) puts the stop below the anchor and rounds down; a
    short (-1) puts it above and rounds up. Rounding always moves away from the
    market, so the stop is never tighter than configured. The arithmetic is in
    Decimal: as floats, 0.14 + 0.14 * 0.05 is 0.14700000000000002, which a
    ceiling then moves a whole tick.

    `floor_at` stops the stop crossing a level: it is the minimum for a long and
    the maximum for a short (for example the entry price, for breakeven).

    Returns 0.0 when no valid stop exists: a long stop that would sit below one
    tick, or at or below zero.
    """
    anchor_d, tick = Decimal(str(anchor)), Decimal(str(tick_size))
    stop = anchor_d - anchor_d * Decimal(str(distance_pct)) / 100 * direction
    if floor_at is not None:
        limit = Decimal(str(floor_at))
        stop = max(stop, limit) if direction > 0 else min(stop, limit)
    if stop <= 0 or tick <= 0:
        return 0.0
    rounding = ROUND_CEILING if direction < 0 else ROUND_FLOOR
    ticks = (stop / tick).to_integral_value(rounding=rounding)
    return float(ticks * tick)


def stop_limit_price(
    stop_price: float,
    position: Position,
    tick_size: float,
    offset_ratio: float = STOP_LIMIT_OFFSET_RATIO,
) -> float:
    """Worst fill price for a native stop-limit close at ``stop_price``.

    Longs close with a sell below the stop, shorts with a buy above it.
    Rounded away from the stop so the limit is never tighter than
    ``offset_ratio``.
    """
    if position == Position.short:
        return ceil_price_to_tick(stop_price * (1 + offset_ratio), tick_size)
    return floor_price_to_tick(stop_price * (1 - offset_ratio), tick_size)


def supress_notation(num: float, precision: int = 0) -> str:
    """
    Supress scientific notation and return a fixed-point string.

    Examples
    -------
    8e-5  -> "0.00008" (precision=5)
    123.456, precision=2 -> "123.46"
    """
    dec = Decimal(str(num))

    if precision >= 0:
        # Quantize to the requested number of decimal places using
        # Decimal's standard rounding (half even by default).
        quant = Decimal(1).scaleb(-precision)  # 10**-precision
        dec = dec.quantize(quant)
        decimal_points = precision
    else:
        # Let Decimal decide the scale, then format with all significant
        # decimal places.
        dec = dec.normalize()
        exp = cast(int, dec.as_tuple().exponent)
        decimal_points = -exp

    return f"{dec:.{decimal_points}f}"


def interval_to_millisecs(interval: str) -> int:
    time, notation = re.findall(r"[A-Za-z]+|\d+", interval)
    if notation == "m":
        # minutes
        return int(time) * 60 * 1000

    if notation == "h":
        # hours
        return int(time) * 60 * 60 * 1000

    if notation == "d":
        # day
        return int(time) * 24 * 60 * 60 * 1000

    if notation == "w":
        # weeks
        return int(time) * 5 * 24 * 60 * 60 * 1000

    if notation == "M":
        # month
        return int(time) * 30 * 24 * 60 * 60 * 1000

    return 0


def format_ts(time: datetime) -> str:
    """
    Central place to format datetime
    to human-readable date
    """
    return time.strftime("%Y-%m-%d %H:%M:%S.%f")


def zero_remainder(x):
    number = x

    while True:
        if number % x == 0:
            return number
        else:
            number += x
