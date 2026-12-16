"""Public KuCoin futures endpoints that the Universal SDK lacks or gets wrong.

KucoinFutures inherits this class, so consumers call one interface. Each
method states the SDK gap it fills; when the SDK covers an endpoint correctly,
use the SDK in KucoinFutures instead. Every request goes through
`public_get`, which applies the shared rate-limit check.
"""

from collections import OrderedDict
from threading import Lock
from typing import Any

from requests import request

from pybinbot.apis.kucoin.rest import KucoinRest
from pybinbot.models.derivatives import (
    OpenInterestHistoryPoint,
    OpenInterestHistoryResponse,
    OpenInterestInterval,
)

Kline = list[int | float]

# KuCoin returns the oldest bars of a range, capped at 200 per request.
KLINE_PAGE_BARS = 190
MAX_CANDLE_HISTORIES = 512
WEEK_MINUTES = 7 * 24 * 60
# KuCoin weekly bars open on Monday 00:00 UTC, but the Unix epoch was a
# Thursday: weekly windows are shifted four days from epoch multiples. Every
# shorter interval is aligned to the epoch.
WEEK_ANCHOR_MS = 4 * 24 * 60 * 60_000
# Each (symbol, minutes, count) keeps its completed window for this process, so
# the next read only fetches from the newest kept bar onwards while that window
# is continuous. Every client in the process shares it.
_candle_history: OrderedDict[tuple[str, int, int], list[Kline]] = OrderedDict()
_candle_history_lock = Lock()


class KucoinFuturesPublicApi(KucoinRest):
    OPEN_INTEREST_HISTORY_URL = "https://api.kucoin.com/api/ua/v1/market/open-interest"
    KLINES_URL = "https://api-futures.kucoin.com/api/v1/kline/query"

    def public_get(
        self, url: str, params: dict[str, str | int], endpoint: str
    ) -> dict[str, Any]:
        """
        GET a public endpoint and return its JSON payload. Checks the
        remaining rate-limit weight before raising for the HTTP status, so a
        low budget is logged even when KuCoin answers 429.
        """
        response = request(method="GET", url=url, params=params, timeout=(3, 10))
        self.check_rate_limit(
            response.headers.get("gw-ratelimit-remaining", -1), endpoint
        )
        response.raise_for_status()
        return response.json()

    def get_open_interest_history(
        self,
        symbol: str,
        interval: OpenInterestInterval = "5min",
        page_size: int = 100,
        start_at: int | None = None,
        end_at: int | None = None,
    ) -> list[OpenInterestHistoryPoint]:
        """UTA open-interest history. SDK gap: the SDK has no such endpoint."""
        if not symbol.strip():
            raise ValueError("symbol must not be empty")
        if page_size <= 0:
            raise ValueError("page_size must be greater than 0")
        if start_at is not None and end_at is not None and start_at > end_at:
            raise ValueError("start_at must be less than or equal to end_at")

        params: dict[str, str | int] = {
            "symbol": symbol.upper().strip(),
            "interval": interval,
            "pageSize": page_size,
        }
        if start_at is not None:
            params["startAt"] = start_at
        if end_at is not None:
            params["endAt"] = end_at
        payload = self.public_get(
            self.OPEN_INTEREST_HISTORY_URL, params, "get_open_interest_history"
        )
        return OpenInterestHistoryResponse.model_validate(payload).data

    def get_completed_klines(
        self, symbol: str, minutes: int, count: int, now_ms: int
    ) -> list[Kline]:
        """
        The `count` most recent candles that closed before `now_ms`, oldest
        first, as KuCoin returns them:
        [open_time_ms, open, high, low, close, volume, turnover].

        SDK gaps: the SDK rejects granularities that KuCoin accepts, such as
        3 minutes, and `KucoinFutures.get_klines` drops turnover. A bar that
        KuCoin leaves out is missing from the result.
        """
        interval = minutes * 60_000
        anchor = WEEK_ANCHOR_MS if minutes == WEEK_MINUTES else 0
        end = (now_ms - anchor) // interval * interval + anchor
        start = end - count * interval
        # Each window length keeps its own history, so a shorter read of the
        # same symbol and interval never leaves a longer read without its older
        # bars.
        key = (symbol, minutes, count)
        with _candle_history_lock:
            kept = _candle_history.get(key, [])
        # Only bars inside this window: a newer read may already have kept a
        # bar that closed after this read's cutoff.
        rows = {int(row[0]): row for row in kept if start <= int(row[0]) < end}
        continuous = (
            bool(rows)
            and min(rows) == start
            and len(rows) == (max(rows) - start) // interval + 1
        )
        # A continuous history only needs the newest bars. Read the newest kept
        # bar again: a bar read just after it closed can still be corrected by
        # KuCoin, and it is in the same page, so it costs no extra weight. A
        # history with a gap is read again in full, so a bar that KuCoin left
        # out can be filled.
        cursor = max(rows) if continuous else start
        while cursor < end:
            page_end = min(end, cursor + KLINE_PAGE_BARS * interval)
            payload = self.public_get(
                self.KLINES_URL,
                {
                    "symbol": symbol,
                    "granularity": minutes,
                    "from": cursor,
                    "to": page_end,
                },
                "get_completed_klines",
            )
            if payload.get("code") != "200000":
                raise ValueError(
                    f"KuCoin rejected the kline request: {payload.get('code')}"
                )
            for row in payload["data"]:
                timestamp = int(row[0])
                if start <= timestamp and timestamp + interval <= now_ms:
                    rows[timestamp] = [timestamp, *row[1:]]
            cursor = page_end
        candles = [rows[timestamp] for timestamp in sorted(rows)]
        with _candle_history_lock:
            _candle_history[key] = candles
            _candle_history.move_to_end(key)
            while len(_candle_history) > MAX_CANDLE_HISTORIES:
                _candle_history.popitem(last=False)
        return candles
