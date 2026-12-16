from datetime import datetime, timezone
from typing import Any

import pytest
from requests import HTTPError

from pybinbot.apis.kucoin import futures_public
from pybinbot.apis.kucoin.futures import KucoinFutures


class FakeResponse:
    def __init__(self, payload: Any, status: int = 200, remaining: int = 1000):
        self.payload = payload
        self.status_code = status
        self.headers = {"gw-ratelimit-remaining": str(remaining)}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise HTTPError(response=self)  # type: ignore[arg-type]

    def json(self) -> Any:
        return self.payload


@pytest.fixture(autouse=True)
def empty_candle_history():
    futures_public._candle_history.clear()
    yield
    futures_public._candle_history.clear()


@pytest.fixture
def api() -> KucoinFutures:
    return object.__new__(KucoinFutures)


def kline_pages(interval: int, requests: list, missing: set[int] | None = None):
    """Fake KuCoin: one bar per interval in the requested range, ends included."""

    def get(method, url, params, timeout):
        requests.append(params)
        return FakeResponse(
            {
                "code": "200000",
                "data": [
                    [stamp, 100, 101, 99, 100, 1, 100]
                    for stamp in range(params["from"], params["to"] + 1, interval)
                    if stamp not in (missing or set())
                ],
            }
        )

    return get


def continuous(candles: list, interval: int) -> bool:
    return all(b[0] - a[0] == interval for a, b in zip(candles, candles[1:]))


@pytest.mark.parametrize("minutes,count", [(3, 120), (5, 120), (15, 672)])
def test_paging_keeps_latest_history_and_excludes_open_bars(
    api, monkeypatch, minutes, count
):
    interval = minutes * 60_000
    now = 1000 * interval + interval // 3
    requests: list = []
    monkeypatch.setattr(futures_public, "request", kline_pages(interval, requests))

    result = api.get_completed_klines("XBTUSDTM", minutes, count, now)

    assert len(requests) == (count + 189) // 190
    assert all(row["granularity"] == minutes for row in requests)
    assert all(row["to"] - row["from"] <= 190 * interval for row in requests)
    assert len(result) == count
    assert result[-1][0] == 999 * interval
    assert result[0][0] == (1000 - count) * interval
    # KuCoin's turnover column is kept.
    assert len(result[0]) == 7


@pytest.mark.parametrize("minutes,count", [(3, 120), (15, 672), (60, 168)])
def test_next_window_fetches_only_bars_closed_since_the_last_read(
    api, monkeypatch, minutes, count
):
    interval = minutes * 60_000
    requests: list = []
    monkeypatch.setattr(futures_public, "request", kline_pages(interval, requests))
    now = 1000 * interval + interval // 3
    api.get_completed_klines("XBTUSDTM", minutes, count, now)
    requests.clear()

    # The next read needs one page, from the newest kept bar to the bar that
    # has just closed.
    result = api.get_completed_klines("XBTUSDTM", minutes, count, now + interval)

    assert len(requests) == 1
    assert requests[0]["from"] == 999 * interval
    assert len(result) == count
    assert result[0][0] == (1001 - count) * interval
    assert result[-1][0] == 1000 * interval


def test_history_is_shared_by_every_client_in_the_process(api, monkeypatch):
    interval = 15 * 60_000
    requests: list = []
    monkeypatch.setattr(futures_public, "request", kline_pages(interval, requests))
    now = 1000 * interval + interval // 3
    api.get_completed_klines("XBTUSDTM", 15, 672, now)
    requests.clear()

    object.__new__(KucoinFutures).get_completed_klines(
        "XBTUSDTM", 15, 672, now + interval
    )

    assert len(requests) == 1


def test_bar_corrected_after_its_first_read_is_replaced_on_the_next_read(
    api, monkeypatch
):
    interval = 15 * 60_000
    closes = {"value": 100}

    def get(method, url, params, timeout):
        return FakeResponse(
            {
                "code": "200000",
                "data": [
                    [stamp, 100, 101, 99, closes["value"], 1, 100]
                    for stamp in range(params["from"], params["to"] + 1, interval)
                ],
            }
        )

    monkeypatch.setattr(futures_public, "request", get)
    now = 1000 * interval + 1000
    first = api.get_completed_klines("XBTUSDTM", 15, 672, now)
    assert first[-1][4] == 100

    # KuCoin adds late trades to bar 999 after the first read.
    closes["value"] = 105
    result = api.get_completed_klines("XBTUSDTM", 15, 672, now + interval)

    assert result[-2][0] == 999 * interval
    assert result[-2][4] == 105


def test_history_older_than_the_window_is_fetched_again_in_full(api, monkeypatch):
    interval = 15 * 60_000
    requests: list = []
    monkeypatch.setattr(futures_public, "request", kline_pages(interval, requests))
    now = 1000 * interval + interval // 3
    api.get_completed_klines("XBTUSDTM", 15, 672, now)
    requests.clear()

    result = api.get_completed_klines("XBTUSDTM", 15, 672, now + 700 * interval)

    assert len(requests) == 4
    assert len(result) == 672
    assert result[-1][0] == 1699 * interval


def test_a_shorter_window_read_first_does_not_starve_a_longer_one(api, monkeypatch):
    interval = 15 * 60_000
    monkeypatch.setattr(futures_public, "request", kline_pages(interval, []))
    now = 5000 * interval + interval // 3
    api.get_completed_klines("XBTUSDTM", 15, 672, now)

    result = api.get_completed_klines("XBTUSDTM", 15, 2904, now)

    assert len(result) == 2904
    assert continuous(result, interval)
    assert result[-1][0] == 4999 * interval


def test_bar_left_out_by_kucoin_is_filled_once_kucoin_returns_it(api, monkeypatch):
    interval = 15 * 60_000
    missing = {998 * interval}
    requests: list = []
    monkeypatch.setattr(
        futures_public, "request", kline_pages(interval, requests, missing)
    )
    now = 1000 * interval + interval // 3
    first = api.get_completed_klines("XBTUSDTM", 15, 672, now)
    assert 998 * interval not in {row[0] for row in first}

    missing.clear()
    requests.clear()
    result = api.get_completed_klines("XBTUSDTM", 15, 672, now + interval)

    assert requests[0]["from"] == 329 * interval
    assert len(result) == 672
    assert continuous(result, interval)


def test_older_window_excludes_a_bar_kept_by_a_newer_read(api, monkeypatch):
    interval = 15 * 60_000
    monkeypatch.setattr(futures_public, "request", kline_pages(interval, []))
    now = 1000 * interval + interval // 3
    # At a boundary, the newer read can finish before the older one starts.
    api.get_completed_klines("XBTUSDTM", 15, 672, now + interval)

    result = api.get_completed_klines("XBTUSDTM", 15, 672, now)

    assert len(result) == 672
    assert result[0][0] == 328 * interval
    assert result[-1][0] == 999 * interval


def test_rate_limit_raises_http_429_after_the_header_check(api, monkeypatch):
    checks: list = []
    monkeypatch.setattr(
        futures_public,
        "request",
        lambda method, url, params, timeout: FakeResponse(
            {"code": "429000"}, status=429, remaining=0
        ),
    )
    monkeypatch.setattr(
        KucoinFutures,
        "check_rate_limit",
        lambda self, remaining, endpoint: checks.append(remaining),
    )

    with pytest.raises(HTTPError) as error:
        api.get_completed_klines("XBTUSDTM", 15, 1, 1000 * 15 * 60_000)

    assert error.value.response.status_code == 429
    assert checks == ["0"]


def test_kucoin_error_code_is_not_cached(api, monkeypatch):
    monkeypatch.setattr(
        futures_public,
        "request",
        lambda method, url, params, timeout: FakeResponse({"code": "400100"}),
    )

    with pytest.raises(ValueError):
        api.get_completed_klines("XBTUSDTM", 15, 1, 1000 * 15 * 60_000)

    assert futures_public._candle_history == {}


def test_weekly_candles_follow_kucoin_monday_boundaries(api, monkeypatch):
    """KuCoin weekly bars open on Monday UTC, not on epoch-week Thursdays."""
    week = 7 * 24 * 60 * 60_000

    def monday(day: int, month: int) -> int:
        return int(datetime(2026, month, day, tzinfo=timezone.utc).timestamp() * 1000)

    mondays = [monday(23, 11), monday(30, 11), monday(7, 12), monday(14, 12)]

    def get(method, url, params, timeout):
        # The exchange's own boundaries, whatever range is requested.
        return FakeResponse(
            {
                "code": "200000",
                "data": [
                    [stamp, 100, 101, 99, 100, 1, 100]
                    for stamp in mondays
                    if params["from"] <= stamp <= params["to"]
                ],
            }
        )

    monkeypatch.setattr(futures_public, "request", get)
    friday = int(datetime(2026, 12, 11, tzinfo=timezone.utc).timestamp() * 1000)

    result = api.get_completed_klines("XBTUSDTM", 7 * 24 * 60, 2, friday)

    # The bar that opened on December 7 is still open on Friday the 11th.
    assert [row[0] for row in result] == [monday(23, 11), monday(30, 11)]
    assert all(row[0] + week <= friday for row in result)
