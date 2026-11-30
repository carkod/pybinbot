from copy import deepcopy

import pytest

from pybinbot import Position
from pybinbot.strategy.swing_protection import (
    recent_swing_protection,
    refine_swing_protection,
)


NOW_MS = 1_800_000_000_000


def candles(interval=15, *, high=102.0, count=12):
    interval_ms = interval * 60_000
    highs = [100.0] * (count - 5) + [100, 101, high, 101, 100]
    rows = []
    previous_close = highs[0] - 0.1
    for index, value in enumerate(highs):
        rows.append(
            [
                NOW_MS - (count - index) * interval_ms,
                previous_close,
                max(value, previous_close),
                min(value - 0.2, previous_close),
                value - 0.1,
                10,
                NOW_MS - (count - index - 1) * interval_ms - 1,
            ]
        )
        previous_close = value - 0.1
    return rows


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


def test_wide_candle_fallback_cannot_hide_a_stop_more_than_two_and_a_half_percent_away():
    assert resolve(candles(high=106.35), max_candle_range_pct=None) is None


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


@pytest.mark.parametrize("position", [Position.short, Position.long])
@pytest.mark.parametrize("reference", [102.0, 102.5])
def test_buffer_cannot_make_a_reclaimed_swing_valid(position, reference):
    rows = candles()
    if position == Position.long:
        rows = [
            [t, 200 - o, 200 - low, 200 - high, 200 - c, v, end]
            for t, o, high, low, c, v, end in rows
        ]
        reference = 200 - reference
    assert (
        recent_swing_protection(
            rows,
            position=position,
            reference_price=reference,
            now_ms=NOW_MS,
            interval_minutes=15,
            price_precision=4,
            buffer_pct=2.0,
        )
        is None
    )


@pytest.mark.parametrize("position", [Position.short, Position.long])
@pytest.mark.parametrize(
    "forming_high,valid", [(101.9, True), (102.0, False), (102.1, False)]
)
def test_forming_wick_can_break_a_swing_even_after_price_recovers(
    position, forming_high, valid
):
    rows = candles()
    rows.append([NOW_MS, 100, forming_high, 99.8, 100, 10, NOW_MS + 900_000 - 1])
    if position == Position.long:
        rows = [
            [t, 200 - o, 200 - low, 200 - high, 200 - c, v, end]
            for t, o, high, low, c, v, end in rows
        ]
    assert (resolve(rows, position=position) is not None) is valid


@pytest.mark.parametrize("position", [Position.short, Position.long])
def test_refinement_cannot_use_a_reclaimed_finer_swing(position):
    history = {15: candles(15, high=106.35), 5: candles(5), 1: candles(1)}
    reference = 102.5
    if position == Position.long:
        history = {
            interval: [
                [t, 200 - o, 200 - low, 200 - high, 200 - c, v, end]
                for t, o, high, low, c, v, end in rows
            ]
            for interval, rows in history.items()
        }
        reference = 200 - reference
    decision = refine_swing_protection(
        history,
        position=position,
        reference_price=reference,
        now_ms=NOW_MS,
        price_precision=4,
        buffer_pct=2.0,
    )
    assert decision.protection is None


def test_latest_wide_swing_does_not_fall_back_to_an_arbitrary_older_peak():
    rows = candles(high=106.35)
    rows[3][2] = 101
    assert resolve(rows) is None


def wide_candles(interval):
    rows = candles(interval)
    rows[-3][3] = 95.0
    return rows


def refine(history, *, position=Position.short):
    if position == Position.long:
        history = {
            interval: [
                [t, 200 - o, 200 - low, 200 - high, 200 - c, v, end]
                for t, o, high, low, c, v, end in rows
            ]
            for interval, rows in history.items()
        }
    return refine_swing_protection(
        history,
        position=position,
        reference_price=100,
        now_ms=NOW_MS,
        price_precision=4,
    )


def test_wide_candles_request_the_next_finer_timeframe():
    decision = refine({15: wide_candles(15), 5: wide_candles(5)})
    assert decision.protection is None
    assert decision.required_interval_minutes == 1


def test_continuous_one_minute_data_is_used_when_coarser_candles_are_wide():
    decision = refine({15: wide_candles(15), 5: wide_candles(5), 1: candles(1)})
    assert decision.protection is not None
    assert decision.protection.interval_minutes == 1
    assert not decision.used_coarser_fallback


@pytest.mark.parametrize(
    "problem", ["missing", "empty", "stale", "duplicate", "no_trades", "price_gaps"]
)
@pytest.mark.parametrize("position", [Position.short, Position.long])
def test_untrustworthy_one_minute_history_falls_back_to_safe_five_minute_structure(
    problem,
    position,
):
    fine = candles(1)
    if problem == "missing":
        fine.pop(-4)
    elif problem == "empty":
        fine = []
    elif problem == "stale":
        fine.pop()
    elif problem == "duplicate":
        fine.append(deepcopy(fine[-1]))
    elif problem == "no_trades":
        fine[-4][5] = 0
    else:
        for index, row in enumerate(fine):
            offset = 2 if index % 2 else 0
            row[1:5] = [value + offset for value in row[1:5]]
    decision = refine(
        {15: wide_candles(15), 5: wide_candles(5), 1: fine}, position=position
    )
    assert decision.protection is not None
    assert decision.protection.interval_minutes == 5
    assert decision.protection.candle_range_pct > 3
    assert decision.protection.distance_pct < 2.5
    assert decision.used_coarser_fallback
    assert decision.required_interval_minutes is None


def test_untrustworthy_five_minute_history_falls_back_to_fifteen_minutes():
    fine = candles(5)
    fine.pop(-4)
    decision = refine({15: wide_candles(15), 5: fine})
    assert decision.protection is not None
    assert decision.protection.interval_minutes == 15
    assert decision.used_coarser_fallback


def test_coarser_fallback_cannot_bypass_the_buffered_stop_distance_cap():
    fine = candles(1)
    fine.pop(-4)
    decision = refine(
        {15: candles(15, high=106.35), 5: candles(5, high=106.35), 1: fine}
    )
    assert decision.protection is None
    assert decision.required_interval_minutes is None


def test_broken_coarser_swing_cannot_be_used_as_a_gap_fallback():
    coarse = wide_candles(5)
    coarse[-1][2] = 103
    fine = candles(1)
    fine.pop(-4)
    # No valid 15m stop; the latest 5m peak was breached by an unconfirmed bar.
    decision = refine({15: candles(15, high=106.35), 5: coarse, 1: fine})
    assert decision.protection is None


def test_missing_coarse_history_cannot_be_replaced_by_a_trustworthy_finer_frame():
    decision = refine({15: [], 5: candles(5), 1: candles(1)})
    assert decision.protection is None


def test_one_small_price_gap_does_not_make_an_otherwise_continuous_history_unusable():
    rows = candles(1)
    rows[1][1:5] = [value + 0.31 for value in rows[1][1:5]]
    assert resolve(rows, interval=1) is not None
