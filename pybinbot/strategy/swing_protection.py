"""Choose recent structural protection without clipping a distant swing."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from math import isfinite

from pybinbot.shared.enums import Position


PROTECTION_INTERVALS_MINUTES = (15, 5, 1)
PROTECTION_LOOKBACK_MS = 3 * 60 * 60 * 1000
MAX_PROTECTION_DISTANCE_PCT = 2.5
MAX_PROTECTION_CANDLE_RANGE_PCT = 3.0
MAX_PROTECTION_PRICE_GAP_RATIO = 0.2
MIN_PROTECTION_PRICE_GAP_PCT = 0.1


@dataclass(frozen=True)
class SwingProtection:
    interval_minutes: int
    swing_open_time_ms: int
    confirmation_time_ms: int
    stop_price: float
    distance_pct: float
    candle_range_pct: float


def _completed_protection_window(
    candles: Sequence[Sequence[float]],
    *,
    now_ms: int,
    interval_minutes: int,
    lookback_ms: int,
    fractal_wing: int,
    price_precision: int,
) -> list[tuple[int, float, float, float, float]] | None:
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
            volume = float(candle[5])
            if (
                not all(
                    isfinite(value) and value > 0
                    for value in (opening, high, low, close)
                )
                or not low <= min(opening, close) <= max(opening, close) <= high
                or len(candle) < 7
                or not isfinite(volume)
                or volume <= 0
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
    tick = 10.0**-price_precision
    price_gaps = sum(
        max(later[3] - earlier[2], earlier[3] - later[2], 0)
        > max(2 * tick, earlier[4] * MIN_PROTECTION_PRICE_GAP_PCT / 100)
        for earlier, later in zip(rows, rows[1:])
    )
    if price_gaps > max(1, MAX_PROTECTION_PRICE_GAP_RATIO * (len(rows) - 1)):
        return None
    return rows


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
    max_candle_range_pct: float | None = MAX_PROTECTION_CANDLE_RANGE_PCT,
    lookback_ms: int = PROTECTION_LOOKBACK_MS,
    not_before_ms: int = 0,
    fractal_wing: int = 2,
) -> SwingProtection | None:
    """Evaluate only the latest confirmed swing in a bounded completed window.

    Input rows use normalized millisecond OHLCV timestamps. Reject
    incomplete, stale, gapped or invalid history. The swing and all bars used
    to confirm it must be inside the lookback. Never search older swings when
    the latest one is broken, too wide or on the wrong side of the reference.
    Distances include the buffer and outward exchange-tick rounding.

    A None candle-range limit permits a coarser fallback after finer history
    fails validation; it never relaxes the buffered stop-distance limit.
    Prefer refine_swing_protection for the full 15m -> 5m -> 1m decision.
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
            )
        )
        or reference_price <= 0
        or not 0 <= buffer_pct < 100
        or not 0 <= min_distance_pct < max_distance_pct <= 3
        or (max_candle_range_pct is not None and not 0 < max_candle_range_pct <= 3)
    ):
        return None
    rows = _completed_protection_window(
        candles,
        now_ms=now_ms,
        interval_minutes=interval_minutes,
        lookback_ms=lookback_ms,
        fractal_wing=fractal_wing,
        price_precision=price_precision,
    )
    if rows is None:
        return None
    interval_ms = interval_minutes * 60 * 1000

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
    if reference_price >= swing_price if short else reference_price <= swing_price:
        return None
    # A forming candle cannot confirm a swing, but its wick can break one.
    # Check the raw input as well as the reference so a recovered price or a
    # wide buffer cannot conceal that the confirmed structure was reclaimed.
    try:
        for candle in candles:
            candle_time = float(candle[0])
            if not timestamp < candle_time <= now_ms:
                continue
            extreme = float(candle[value_column])
            if not isfinite(extreme) or extreme <= 0:
                return None
            if extreme >= swing_price if short else extreme <= swing_price:
                return None
    except IndexError, TypeError, ValueError, OverflowError:
        return None
    candle_range = (Decimal(str(high)) / Decimal(str(low)) - 1) * 100
    if max_candle_range_pct is not None and candle_range > Decimal(
        str(max_candle_range_pct)
    ):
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


@dataclass(frozen=True)
class SwingProtectionSelection:
    protection: SwingProtection | None = None
    required_interval_minutes: int | None = None
    used_coarser_fallback: bool = False


def refine_swing_protection(
    candles_by_interval: Mapping[int, Sequence[Sequence[float]]],
    *,
    position: Position,
    reference_price: float,
    now_ms: int,
    price_precision: int,
    buffer_pct: float = 0.1,
    max_distance_pct: float = MAX_PROTECTION_DISTANCE_PCT,
    min_distance_pct: float = 0.0,
    lookback_ms: int = PROTECTION_LOOKBACK_MS,
    not_before_ms: int = 0,
) -> SwingProtectionSelection:
    """Descend through wide candles, but back up when finer history is unusable.

    Missing dictionary entries request the next timeframe from the caller;
    an empty list represents a completed read with unavailable data. A gap,
    duplicate or stale bar ends refinement and selects the nearest healthy
    coarser swing that fits the hard distance cap. A wide coarser candle may
    be used in this case; an over-distance or broken swing never qualifies.
    """
    if (
        position not in (Position.long, Position.short)
        or price_precision < 0
        or not 0 < lookback_ms <= PROTECTION_LOOKBACK_MS
        or not all(
            isfinite(value)
            for value in (
                reference_price,
                buffer_pct,
                max_distance_pct,
                min_distance_pct,
            )
        )
        or reference_price <= 0
        or not 0 <= buffer_pct < 100
        or not 0 <= min_distance_pct < max_distance_pct <= 3
    ):
        return SwingProtectionSelection()
    fallback = None
    for interval in PROTECTION_INTERVALS_MINUTES:
        if interval not in candles_by_interval:
            return SwingProtectionSelection(required_interval_minutes=interval)
        candles = candles_by_interval[interval]
        if (
            _completed_protection_window(
                candles,
                now_ms=now_ms,
                interval_minutes=interval,
                lookback_ms=lookback_ms,
                fractal_wing=2,
                price_precision=price_precision,
            )
            is None
        ):
            return SwingProtectionSelection(
                protection=fallback,
                used_coarser_fallback=fallback is not None,
            )
        candidate = recent_swing_protection(
            candles,
            position=position,
            reference_price=reference_price,
            now_ms=now_ms,
            interval_minutes=interval,
            price_precision=price_precision,
            buffer_pct=buffer_pct,
            max_distance_pct=max_distance_pct,
            min_distance_pct=min_distance_pct,
            lookback_ms=lookback_ms,
            not_before_ms=not_before_ms,
            max_candle_range_pct=None,
        )
        if candidate is not None:
            if candidate.candle_range_pct <= MAX_PROTECTION_CANDLE_RANGE_PCT:
                return SwingProtectionSelection(protection=candidate)
            fallback = candidate
    return SwingProtectionSelection()
