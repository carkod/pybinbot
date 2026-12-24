"""Kline interval enums: every exchange's spelling maps to the same lengths."""

import pytest

from pybinbot import (
    BaseKlineIntervals,
    BinanceKlineIntervals,
    HyperliquidKlineIntervals,
    KucoinKlineIntervals,
    OkxKlineIntervals,
)

MINUTE = 60_000

# The interval lengths before the shared base existed, member by member.
EXPECTED_MS = {
    BinanceKlineIntervals: {
        "1m": MINUTE,
        "3m": 3 * MINUTE,
        "5m": 5 * MINUTE,
        "15m": 15 * MINUTE,
        "30m": 30 * MINUTE,  # was 30 seconds: a bug, now fixed
        "1h": 60 * MINUTE,
        "2h": 120 * MINUTE,
        "4h": 240 * MINUTE,
        "6h": 360 * MINUTE,
        "8h": 480 * MINUTE,
        "12h": 720 * MINUTE,
        "1d": 1440 * MINUTE,
        "3d": 4320 * MINUTE,
        "1w": 10080 * MINUTE,
        "1M": 43200 * MINUTE,  # a month taken as 30 days
    },
    KucoinKlineIntervals: {
        "1min": MINUTE,
        "3min": 3 * MINUTE,
        "5min": 5 * MINUTE,
        "15min": 15 * MINUTE,
        "30min": 30 * MINUTE,
        "1hour": 60 * MINUTE,
        "2hour": 120 * MINUTE,
        "4hour": 240 * MINUTE,
        "6hour": 360 * MINUTE,
        "8hour": 480 * MINUTE,
        "12hour": 720 * MINUTE,
        "1day": 1440 * MINUTE,
        "1week": 10080 * MINUTE,
    },
    OkxKlineIntervals: {
        "1m": MINUTE,
        "3m": 3 * MINUTE,
        "5m": 5 * MINUTE,
        "15m": 15 * MINUTE,
        "30m": 30 * MINUTE,
        "1H": 60 * MINUTE,
        "2H": 120 * MINUTE,
        "4H": 240 * MINUTE,
        "6Hutc": 360 * MINUTE,
        "12Hutc": 720 * MINUTE,
        "1Dutc": 1440 * MINUTE,
        "1Wutc": 10080 * MINUTE,
    },
    HyperliquidKlineIntervals: {
        "1m": MINUTE,
        "3m": 3 * MINUTE,
        "5m": 5 * MINUTE,
        "15m": 15 * MINUTE,
        "30m": 30 * MINUTE,
        "1h": 60 * MINUTE,
        "2h": 120 * MINUTE,
        "4h": 240 * MINUTE,
        "8h": 480 * MINUTE,
        "12h": 720 * MINUTE,
        "1d": 1440 * MINUTE,
        "3d": 4320 * MINUTE,
        "1w": 10080 * MINUTE,
    },
}


@pytest.mark.parametrize("enum", list(EXPECTED_MS))
def test_every_member_keeps_its_value_and_length(enum) -> None:
    assert {member.value: member.get_ms() for member in enum} == EXPECTED_MS[enum]
    assert all(m.to_minutes() * MINUTE == m.get_ms() for m in enum)


def test_binance_static_lookup_agrees_with_the_member_length() -> None:
    for member in BinanceKlineIntervals:
        assert BinanceKlineIntervals.get_interval_ms(member.value) == member.get_ms()


def test_kucoin_static_lookup_still_rejects_unknown_intervals() -> None:
    assert KucoinKlineIntervals.get_interval_ms("15min") == 15 * MINUTE
    with pytest.raises(ValueError, match="Invalid interval"):
        KucoinKlineIntervals.get_interval_ms("15m")


@pytest.mark.parametrize(
    "enum",
    [BinanceKlineIntervals, OkxKlineIntervals, HyperliquidKlineIntervals],
)
def test_kucoin_names_translate_to_every_exchange(enum) -> None:
    assert enum.from_kucoin("15min").get_ms() == 15 * MINUTE
    assert enum.from_kucoin(KucoinKlineIntervals.ONE_HOUR).to_minutes() == 60


def test_unknown_minutes_raise() -> None:
    with pytest.raises(ValueError, match="no 7 minute interval"):
        HyperliquidKlineIntervals.from_minutes(7)


def test_members_stay_plain_string_enums() -> None:
    assert KucoinKlineIntervals("15min") is KucoinKlineIntervals.FIFTEEN_MINUTES
    assert BinanceKlineIntervals.fifteen_minutes == "15m"
    assert isinstance(OkxKlineIntervals.ONE_DAY, BaseKlineIntervals)
    assert list(BaseKlineIntervals) == []
