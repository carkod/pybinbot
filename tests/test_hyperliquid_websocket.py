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


def run_with_sockets(
    client: AsyncHyperliquidWebsocketClient,
    sockets: list[FakeWebsocket],
    before: Any = None,
) -> None:
    """Run the client over `sockets`, one connection each, until they are
    used up. `before` is awaited first, before any connection opens."""

    async def run() -> None:
        if before is not None:
            await before()
        with (
            patch(
                "pybinbot.streaming.hyperliquid.hyperliquid_async_client"
                ".aiohttp.ClientSession",
                return_value=FakeSession(sockets),
            ),
            patch(
                "pybinbot.streaming.hyperliquid.hyperliquid_async_client.asyncio.sleep",
                new=no_wait,
            ),
            pytest.raises(asyncio.CancelledError),
        ):
            await client.run_forever()

    asyncio.run(run())


async def no_wait(delay: float) -> None:
    return None


def test_subscribe_and_unsubscribe_are_sent_on_the_open_connection() -> None:
    client = AsyncHyperliquidWebsocketClient(asyncio.Queue())
    socket = FakeWebsocket([])

    async def run() -> None:
        client._ws = socket  # type: ignore[assignment]
        await client.subscribe_klines("BTC", "15min")
        await client.unsubscribe_klines("BTC", "15min")
        # Unsubscribing twice sends nothing more.
        await client.unsubscribe_klines("BTC", "15min")

    asyncio.run(run())

    subscription = {"type": "candle", "coin": "BTC", "interval": "15m"}
    assert socket.sent == [
        {"method": "subscribe", "subscription": subscription},
        {"method": "unsubscribe", "subscription": subscription},
    ]


def test_an_unsubscribed_stream_is_not_subscribed_again_after_a_reconnect() -> None:
    client = AsyncHyperliquidWebsocketClient(asyncio.Queue())
    first = FakeWebsocket([])
    second = FakeWebsocket([])

    async def subscribe() -> None:
        await client.subscribe_klines("BTC", "15min")
        await client.subscribe_klines("xyz:TSLA", "15min")
        await client.unsubscribe_klines("BTC", "15min")

    run_with_sockets(client, [first, second], before=subscribe)

    expected = [
        {
            "method": "subscribe",
            "subscription": {"type": "candle", "coin": "xyz:TSLA", "interval": "15m"},
        }
    ]
    assert first.sent == expected
    assert second.sent == expected


def test_every_candle_update_reaches_on_candle_and_a_closed_candle_once() -> None:
    updates: list[tuple] = []
    client = AsyncHyperliquidWebsocketClient(
        on_candle=lambda *update: updates.append(update)
    )
    later = {**candle(0), "h": "105", "c": "104", "v": "2.5"}

    client.handle_message(message(candle(0)))
    client.handle_message(message(later))
    client.handle_message(message(candle(FIFTEEN_MINUTES_MS, volume="0")))
    # A late update of the closed candle is not sent.
    client.handle_message(message(candle(0)))

    end = FIFTEEN_MINUTES_MS - 1
    assert updates == [
        ("BTC", "15m", [0, 100.0, 102.0, 99.0, 101.0, 1.5, end], False),
        ("BTC", "15m", [0, 100.0, 105.0, 99.0, 104.0, 2.5, end], False),
        ("BTC", "15m", [0, 100.0, 105.0, 99.0, 104.0, 2.5, end], True),
        (
            "BTC",
            "15m",
            [FIFTEEN_MINUTES_MS, 100.0, 102.0, 99.0, 101.0, 0.0, end + 15 * 60_000],
            False,
        ),
    ]


def test_a_candle_callback_does_not_change_the_queued_trigger() -> None:
    queue: asyncio.Queue = asyncio.Queue()
    updates: list[tuple] = []
    client = AsyncHyperliquidWebsocketClient(
        queue, on_candle=lambda *update: updates.append(update)
    )

    client.handle_message(message(candle(0)))
    client.handle_message(message(candle(0)))

    assert queue.qsize() == 1
    assert len(updates) == 2


def test_all_mids_are_delivered_as_floats_for_each_dex() -> None:
    mids: list[dict[str, float]] = []
    client = AsyncHyperliquidWebsocketClient(on_mids=mids.append)
    socket = FakeWebsocket([])

    async def run() -> None:
        client._ws = socket  # type: ignore[assignment]
        await client.subscribe_all_mids()
        await client.subscribe_all_mids("xyz")
        await client.subscribe_all_mids("xyz")

    asyncio.run(run())
    client.handle_message(
        json.dumps({"channel": "allMids", "data": {"mids": {"xyz:TSLA": "251.5"}}})
    )

    assert socket.sent == [
        {"method": "subscribe", "subscription": {"type": "allMids"}},
        {"method": "subscribe", "subscription": {"type": "allMids", "dex": "xyz"}},
    ]
    assert mids == [{"xyz:TSLA": 251.5}]


def test_on_reconnect_runs_after_a_reconnect_and_not_on_the_first_connection() -> None:
    reconnects: list[list[dict]] = []
    updates: list[tuple] = []
    first = FakeWebsocket([message(candle(0))])
    second = FakeWebsocket([message(candle(2 * FIFTEEN_MINUTES_MS))])
    client = AsyncHyperliquidWebsocketClient(
        on_candle=lambda *update: updates.append(update),
        # Subscriptions are already sent again when the hook runs.
        on_reconnect=lambda: reconnects.append(list(second.sent)),
    )

    run_with_sockets(
        client, [first, second], before=lambda: client.subscribe_klines("BTC", "15min")
    )

    assert reconnects == [
        [
            {
                "method": "subscribe",
                "subscription": {"type": "candle", "coin": "BTC", "interval": "15m"},
            }
        ]
    ]
    # The candle open before the drop may be incomplete: never sent as closed.
    assert [(update[2][0], update[3]) for update in updates] == [
        (0, False),
        (2 * FIFTEEN_MINUTES_MS, False),
    ]


def test_a_failing_reconnect_hook_still_delivers_updates() -> None:
    updates: list[tuple] = []

    def broken_refresh() -> None:
        raise RuntimeError("history store unavailable")

    first = FakeWebsocket([message(candle(0))])
    second = FakeWebsocket([message(candle(2 * FIFTEEN_MINUTES_MS))])
    client = AsyncHyperliquidWebsocketClient(
        on_candle=lambda *update: updates.append(update),
        on_reconnect=broken_refresh,
    )

    run_with_sockets(
        client, [first, second], before=lambda: client.subscribe_klines("BTC", "15min")
    )

    # The reconnected socket was read: its update reached the consumer.
    assert [update[2][0] for update in updates] == [0, 2 * FIFTEEN_MINUTES_MS]


def test_a_failing_callback_does_not_drop_the_connection() -> None:
    calls: list[int] = []

    def broken(*update: Any) -> None:
        calls.append(1)
        raise RuntimeError("consumer bug")

    queue: asyncio.Queue = asyncio.Queue()
    socket = FakeWebsocket([message(candle(0)), message(candle(FIFTEEN_MINUTES_MS))])
    client = AsyncHyperliquidWebsocketClient(queue, on_candle=broken)

    run_with_sockets(client, [socket])

    # The first message's open update, then the second message's closed
    # update: the connection kept reading after the first failure.
    assert len(calls) == 2
    assert queue.qsize() == 2
    # The new candle was stored, so its next update does not close the old
    # one again.
    assert client._open_candles[("BTC", "15m")][0] == FIFTEEN_MINUTES_MS
