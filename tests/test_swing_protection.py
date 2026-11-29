from copy import deepcopy

import pytest

from pybinbot import Position
from pybinbot.strategy.swing_protection import recent_swing_protection


NOW_MS = 1_800_000_000_000


def candles(interval=15, *, high=102.0, count=12):
    interval_ms = interval * 60_000
    highs = [100.0] * (count - 5) + [100, 101, high, 101, 100]
    return [
        [
            NOW_MS - (count - index) * interval_ms,
            value - 0.1,
            value,
            value - 0.2,
            value - 0.1,
            10,
            NOW_MS - (count - index - 1) * interval_ms - 1,
        ]
        for index, value in enumerate(highs)
    ]


def resolve(rows, *, interval=15, position=Position.short, **kwargs):
    return recent_swing_protection(
        rows,
        position=position,
        reference_price=100,
        now_ms=NOW_MS,
        interval_minutes=interval,
        price_precision=4,
        **kwargs,
    )


@pytest.mark.parametrize("interval", [15, 5, 1])
@pytest.mark.parametrize("position", [Position.long, Position.short])
def test_recent_confirmed_swing_protects_each_direction_at_each_timeframe(
    interval, position
):
    rows = candles(interval)
    if position == Position.long:
        rows = [
            [t, 200 - o, 200 - low, 200 - high, 200 - c, v, end]
            for t, o, high, low, c, v, end in rows
        ]

    result = resolve(rows, interval=interval, position=position)

    assert result is not None
    assert result.interval_minutes == interval
    assert result.swing_open_time_ms == NOW_MS - 3 * interval * 60_000
    assert result.confirmation_time_ms == NOW_MS - 1
    assert 2 < result.distance_pct < 2.5
    assert (
        result.stop_price > 100
        if position == Position.short
        else result.stop_price < 100
    )


def test_six_percent_candle_requires_a_smaller_timeframe_even_with_a_nearby_peak():
    rows = candles()
    rows[-3][3] = 95

    assert resolve(rows) is None
    assert resolve(candles(5), interval=5) is not None


def test_tiny_candles_cannot_hide_a_stop_more_than_two_and_a_half_percent_away():
    assert resolve(candles(high=106.35)) is None


def test_stop_distance_includes_buffer_and_outward_tick_rounding():
    assert resolve(candles(), buffer_pct=0.5) is None
    result = resolve(candles(high=101.99991))
    assert result is not None
    assert result.stop_price == 102.102
    assert result.distance_pct == pytest.approx(2.102)


@pytest.mark.parametrize("high,qualifies", [(102.5, True), (102.5001, False)])
def test_stop_distance_cap_is_inclusive_without_clipping(high, qualifies):
    assert (resolve(candles(high=high), buffer_pct=0) is not None) is qualifies


def test_unclosed_candle_cannot_confirm_a_swing():
    rows = candles()
    rows[-1][0] += 15 * 60_000
    rows[-1][6] += 15 * 60_000
    assert resolve(rows) is None


@pytest.mark.parametrize("problem", ["stale", "gap", "duplicate", "nan", "ohlc"])
def test_invalid_or_incomplete_history_cannot_place_protection(problem):
    rows = candles()
    if problem == "stale":
        rows.pop()
    elif problem == "gap":
        rows.pop(-4)
    elif problem == "duplicate":
        rows.append(deepcopy(rows[-1]))
    elif problem == "nan":
        rows[-4][2] = float("nan")
    else:
        rows[-4][3] = rows[-4][2] + 1
    assert resolve(rows) is None


def test_cannot_resurrect_a_swing_older_than_three_hours():
    rows = candles(count=24)
    for row in rows:
        row[0] -= 3 * 60 * 60_000
        row[6] -= 3 * 60 * 60_000
    rows.extend(
        [
            [
                NOW_MS - (12 - i) * 900_000,
                100,
                100.1,
                99.9,
                100,
                10,
                NOW_MS - (11 - i) * 900_000 - 1,
            ]
            for i in range(12)
        ]
    )
    assert resolve(rows) is None


def test_swing_window_can_be_restricted_to_one_hour_or_the_current_setup():
    rows = candles()
    assert resolve(rows, lookback_ms=60 * 60_000) is None  # Only four 15m bars.
    assert resolve(rows, not_before_ms=NOW_MS - 30 * 60_000) is None
    assert resolve(rows, lookback_ms=4 * 60 * 60_000) is None


def test_latest_unconfirmed_break_invalidates_the_old_peak():
    rows = candles(count=14)
    rows[-1][2] = 103
    assert resolve(rows) is None


def test_latest_wide_swing_does_not_fall_back_to_an_arbitrary_older_peak():
    rows = candles(high=106.35)
    rows[3][2] = 101
    assert resolve(rows) is None
