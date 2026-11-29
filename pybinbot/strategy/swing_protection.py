"""Choose recent structural protection without clipping a distant swing."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from math import isfinite

from pybinbot.shared.enums import Position


PROTECTION_INTERVALS_MINUTES = (15, 5, 1)
PROTECTION_LOOKBACK_MS = 3 * 60 * 60 * 1000
MAX_PROTECTION_DISTANCE_PCT = 2.5
MAX_PROTECTION_CANDLE_RANGE_PCT = 3.0


@dataclass(frozen=True)
class SwingProtection:
    interval_minutes: int
    swing_open_time_ms: int
    confirmation_time_ms: int
    stop_price: float
    distance_pct: float
    candle_range_pct: float


def recent_swing_protection(
    candles: Sequence[Sequence[float]],
    *,
    position: Position,
    reference_price: float,
    now_ms: int,
    interval_minutes: int,
    price_precision: int,
    buffer_pct: float = 0.1,
    max_distance_pct: float = MAX_PROTECTION_DISTANCE_PCT,
    min_distance_pct: float = 0.0,
    max_candle_range_pct: float = MAX_PROTECTION_CANDLE_RANGE_PCT,
    lookback_ms: int = PROTECTION_LOOKBACK_MS,
    not_before_ms: int = 0,
    fractal_wing: int = 2,
) -> SwingProtection | None:
    """Evaluate only the latest confirmed swing in a bounded completed window.

    Input rows use Binance-compatible millisecond OHLCV timestamps. Reject
    incomplete, stale, gapped or invalid history. The swing and all bars used
    to confirm it must be inside the lookback. Never search older swings when
    the latest one is broken, too wide or on the wrong side of the reference.
    Distances include the buffer and outward exchange-tick rounding.

    Call with 15m, then 5m, then 1m candles until a candidate is returned.
    Entry callers use the intended entry as reference; live trailing callers
    use the current favorable price and separately enforce tightening only.
    """
    if (
        position not in (Position.long, Position.short)
        or interval_minutes not in PROTECTION_INTERVALS_MINUTES
        or lookback_ms <= 0
        or lookback_ms > PROTECTION_LOOKBACK_MS
        or fractal_wing < 1
        or price_precision < 0
        or not all(
            isfinite(value)
            for value in (
                reference_price,
                buffer_pct,
                max_distance_pct,
                min_distance_pct,
                max_candle_range_pct,
            )
        )
        or reference_price <= 0
        or not 0 <= buffer_pct < 100
        or not 0 <= min_distance_pct < max_distance_pct <= 3
        or not 0 < max_candle_range_pct <= 3
    ):
        return None
    interval_ms = interval_minutes * 60 * 1000
    window_end = now_ms // interval_ms * interval_ms
    window_start = now_ms - lookback_ms
    rows: list[tuple[int, float, float, float, float]] = []
    try:
        for candle in candles:
            timestamp = float(candle[0])
            if not isfinite(timestamp):
                return None
            if timestamp < window_start or timestamp >= window_end:
                continue
            if timestamp != int(timestamp) or int(timestamp) % interval_ms:
                return None
            opening, high, low, close = map(float, candle[1:5])
            if (
                not all(
                    isfinite(value) and value > 0
                    for value in (opening, high, low, close)
                )
                or not low <= min(opening, close) <= max(opening, close) <= high
                or len(candle) < 7
                or not timestamp <= float(candle[6]) < timestamp + interval_ms
            ):
                return None
            rows.append((int(timestamp), opening, high, low, close))
    except IndexError, TypeError, ValueError, OverflowError:
        return None
    rows.sort()
    if (
        len(rows) < 2 * fractal_wing + 1
        or rows[-1][0] != window_end - interval_ms
        or any(
            later[0] - earlier[0] != interval_ms
            for earlier, later in zip(rows, rows[1:])
        )
    ):
        return None

    short = position == Position.short
    value_column = 2 if short else 3
    swing_index = next(
        (
            index
            for index in range(len(rows) - fractal_wing - 1, fractal_wing - 1, -1)
            if rows[index][0] >= not_before_ms
            and all(
                (rows[index][value_column] > rows[neighbor][value_column])
                if short
                else (rows[index][value_column] < rows[neighbor][value_column])
                for neighbor in range(index - fractal_wing, index + fractal_wing + 1)
                if neighbor != index
            )
        ),
        None,
    )
    if swing_index is None:
        return None
    timestamp, _opening, high, low, _close = rows[swing_index]
    swing_price = high if short else low
    if any(
        row[value_column] >= swing_price if short else row[value_column] <= swing_price
        for row in rows[swing_index + 1 :]
    ):
        return None
    candle_range = (Decimal(str(high)) / Decimal(str(low)) - 1) * 100
    if candle_range > Decimal(str(max_candle_range_pct)):
        return None
    direction = Decimal(1 if short else -1)
    stop = (
        Decimal(str(swing_price)) * (1 + direction * Decimal(str(buffer_pct)) / 100)
    ).quantize(
        Decimal(1).scaleb(-price_precision),
        rounding=ROUND_CEILING if short else ROUND_FLOOR,
    )
    distance = direction * (stop / Decimal(str(reference_price)) - 1) * 100
    if (
        stop <= 0
        or distance <= 0
        or distance < Decimal(str(min_distance_pct))
        or distance > Decimal(str(max_distance_pct))
    ):
        return None
    return SwingProtection(
        interval_minutes=interval_minutes,
        swing_open_time_ms=timestamp,
        confirmation_time_ms=rows[swing_index + fractal_wing][0] + interval_ms - 1,
        stop_price=float(stop),
        distance_pct=float(distance),
        candle_range_pct=float(candle_range),
    )
