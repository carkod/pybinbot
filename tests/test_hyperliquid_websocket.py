"""Hyperliquid's candle stream gives binquant the same trigger as KuCoin's:
one queued kline per symbol per new candle."""

import asyncio
import json
from typing import Any
from unittest.mock import patch

import pytest
from aiohttp import WSMsgType

from pybinbot import AsyncHyperliquidWebsocketClient, MarketType

FIFTEEN_MINUTES_MS = 15 * 60_000


def candle(open_time: int, *, coin: str = "BTC", volume: str = "1.5") -> dict:
    return {
        "t": open_time,
        "T": open_time + FIFTEEN_MINUTES_MS - 1,
        "s": coin,
        "i": "15m",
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
    def __init__(self, sockets: list[FakeWebsocket]) -> None:
        self.sockets = sockets

    def ws_connect(self, url: str) -> FakeWebsocket:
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


def test_one_connection_holds_at_most_a_thousand_subscriptions() -> None:
    client = AsyncHyperliquidWebsocketClient(asyncio.Queue())

    async def run() -> None:
        for index in range(1000):
            await client.subscribe_klines(f"COIN{index}", "15min")
        with pytest.raises(ValueError, match="1000 subscriptions"):
            await client.subscribe_klines("ONE_MORE", "15min")

    asyncio.run(run())
