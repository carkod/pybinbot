"""Hyperliquid's candle stream gives binquant the same trigger as KuCoin's:
one queued kline per subscription per new candle."""

import asyncio
import json
from typing import Any
from unittest.mock import patch

import pytest
from aiohttp import WSMsgType

from pybinbot import AsyncHyperliquidWebsocketClient, MarketType

FIFTEEN_MINUTES_MS = 15 * 60_000
ONE_MINUTE_MS = 60_000


def candle(
    open_time: int, *, coin: str = "BTC", volume: str = "1.5", interval: str = "15m"
) -> dict:
    return {
        "t": open_time,
        "T": open_time + FIFTEEN_MINUTES_MS - 1,
        "s": coin,
        "i": interval,
        "o": "100",
        "c": "101",
        "h": "102",
        "l": "99",
        "v": volume,
        "n": 3,
    }


def message(data: dict) -> str:
    return json.dumps({"channel": "candle", "data": data})


def test_the_first_update_of_each_new_candle_is_queued_once() -> None:
    queue: asyncio.Queue = asyncio.Queue()
    client = AsyncHyperliquidWebsocketClient(queue)

    client.handle_message(message(candle(0)))
    client.handle_message(message(candle(0)))  # same candle, later update
    client.handle_message(message(candle(FIFTEEN_MINUTES_MS)))

    queued = [queue.get_nowait() for _ in range(queue.qsize())]
    assert [kline["open_time"] for kline in queued] == ["0", str(FIFTEEN_MINUTES_MS)]
    assert queued[0] == {
        "symbol": "BTC",
        "open_time": "0",
        "close_time": str(FIFTEEN_MINUTES_MS - 1),
        "open_price": "100",
        "close_price": "101",
        "high_price": "102",
        "low_price": "99",
        "volume": 1.5,
        "market_type": MarketType.FUTURES,
    }


def test_candles_are_tracked_per_symbol_and_empty_ones_are_skipped() -> None:
    queue: asyncio.Queue = asyncio.Queue()
    client = AsyncHyperliquidWebsocketClient(queue)

    client.handle_message(message(candle(0, volume="0")))
    client.handle_message(message(candle(0, coin="xyz:TSLA")))
    client.handle_message(json.dumps({"channel": "pong"}))

    assert [queue.get_nowait()["symbol"] for _ in range(queue.qsize())] == ["xyz:TSLA"]


def test_a_one_minute_subscription_announces_every_minute() -> None:
    queue: asyncio.Queue = asyncio.Queue()
    client = AsyncHyperliquidWebsocketClient(queue)

    for minute in range(3):
        client.handle_message(message(candle(minute * ONE_MINUTE_MS, interval="1m")))
    # A late update of an older candle is not a new one.
    client.handle_message(message(candle(ONE_MINUTE_MS, interval="1m")))

    queued = [queue.get_nowait()["open_time"] for _ in range(queue.qsize())]
    assert queued == ["0", str(ONE_MINUTE_MS), str(2 * ONE_MINUTE_MS)]


def test_two_intervals_of_one_coin_do_not_suppress_each_other() -> None:
    queue: asyncio.Queue = asyncio.Queue()
    client = AsyncHyperliquidWebsocketClient(queue)

    # Both open at 15:00; the 1m stream is already past the 15m candle's open.
    client.handle_message(message(candle(FIFTEEN_MINUTES_MS, interval="1m")))
    client.handle_message(
        message(candle(FIFTEEN_MINUTES_MS + ONE_MINUTE_MS, interval="1m"))
    )
    client.handle_message(message(candle(FIFTEEN_MINUTES_MS, interval="15m")))

    queued = [queue.get_nowait()["open_time"] for _ in range(queue.qsize())]
    assert queued == [
        str(FIFTEEN_MINUTES_MS),
        str(FIFTEEN_MINUTES_MS + ONE_MINUTE_MS),
        str(FIFTEEN_MINUTES_MS),
    ]


class FakeWebsocket:
    def __init__(self, messages: list[str]) -> None:
        self.sent: list[dict] = []
        self.closed = False
        self._messages = messages

    async def send_str(self, data: str) -> None:
        self.sent.append(json.loads(data))

    def __aiter__(self) -> "FakeWebsocket":
        return self

    async def __anext__(self) -> Any:
        if not self._messages:
            self.closed = True
            raise StopAsyncIteration
        return type("Msg", (), {"type": WSMsgType.TEXT, "data": self._messages.pop(0)})

    async def __aenter__(self) -> "FakeWebsocket":
        return self

    async def __aexit__(self, *args: Any) -> None:
        self.closed = True


class FakeSession:
    def __init__(self, sockets: list[FakeWebsocket], failures: int = 0) -> None:
        self.sockets = sockets
        self.failures = failures

    def ws_connect(self, url: str) -> FakeWebsocket:
        if self.failures:
            self.failures -= 1
            raise ConnectionError("unreachable")
        if not self.sockets:
            raise asyncio.CancelledError
        return self.sockets.pop(0)

    async def __aenter__(self) -> "FakeSession":
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None


def test_a_dropped_connection_reconnects_and_subscribes_again() -> None:
    queue: asyncio.Queue = asyncio.Queue()
    client = AsyncHyperliquidWebsocketClient(queue)
    first = FakeWebsocket([message(candle(0))])
    second = FakeWebsocket([message(candle(FIFTEEN_MINUTES_MS))])

    async def run() -> None:
        await client.subscribe_klines("BTC", "15min")
        await client.subscribe_klines("xyz:TSLA", "15min")
        with (
            patch(
                "pybinbot.streaming.hyperliquid.hyperliquid_async_client"
                ".aiohttp.ClientSession",
                return_value=FakeSession([first, second]),
            ),
            patch(
                "pybinbot.streaming.hyperliquid.hyperliquid_async_client.asyncio.sleep",
                side_effect=lambda delay: asyncio.sleep(0),
            ),
            pytest.raises(asyncio.CancelledError),
        ):
            await client.run_forever()

    asyncio.run(run())

    expected = [
        {
            "method": "subscribe",
            "subscription": {"type": "candle", "coin": coin, "interval": "15m"},
        }
        for coin in ("BTC", "xyz:TSLA")
    ]
    assert first.sent == expected
    assert second.sent == expected
    assert queue.qsize() == 2


def test_a_long_outage_keeps_retrying_and_recovers() -> None:
    """Doubling an exponent forever overflowed after 1,024 failures and ended
    the feed; the delay must stay at the cap until the endpoint returns."""
    queue: asyncio.Queue = asyncio.Queue()
    client = AsyncHyperliquidWebsocketClient(queue)
    delays: list[float] = []

    async def no_wait(delay: float) -> None:
        delays.append(delay)

    async def run() -> None:
        await client.subscribe_klines("BTC", "15min")
        with (
            patch(
                "pybinbot.streaming.hyperliquid.hyperliquid_async_client"
                ".aiohttp.ClientSession",
                return_value=FakeSession(
                    [FakeWebsocket([message(candle(0))])], failures=1100
                ),
            ),
            patch(
                "pybinbot.streaming.hyperliquid.hyperliquid_async_client.asyncio.sleep",
                new=no_wait,
            ),
            pytest.raises(asyncio.CancelledError),
        ):
            await client.run_forever()

    asyncio.run(run())

    assert queue.qsize() == 1
    assert len(delays) == 1101
    assert max(delays) == delays[1099] == client.max_backoff
    # The connection that worked resets the delay.
    assert delays[-1] <= client.backoff_base + 1


def test_one_connection_holds_at_most_a_thousand_subscriptions() -> None:
    client = AsyncHyperliquidWebsocketClient(asyncio.Queue())

    async def run() -> None:
        for index in range(1000):
            await client.subscribe_klines(f"COIN{index}", "15min")
        with pytest.raises(ValueError, match="1000 subscriptions"):
            await client.subscribe_klines("ONE_MORE", "15min")

    asyncio.run(run())
