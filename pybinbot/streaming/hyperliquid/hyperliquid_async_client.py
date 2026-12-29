import asyncio
import json
import logging
import random
from collections.abc import Callable
from typing import Any

import aiohttp
from aiohttp import ClientWebSocketResponse, WSMsgType

from pybinbot.apis.futures_exchange import Kline
from pybinbot.models.signals import KlineProduceModel
from pybinbot.shared.enums import HyperliquidKlineIntervals, MarketType
from pybinbot.shared.maths import to_float

logger = logging.getLogger(__name__)

HYPERLIQUID_WS_URL = "wss://api.hyperliquid.xyz/ws"
# Hyperliquid allows 1000 subscriptions per IP address.
MAX_SUBSCRIPTIONS = 1000
# Hyperliquid closes a connection that sends nothing for 60 seconds.
PING_INTERVAL_S = 50

# (symbol, interval, kline, closed). kline is
# [open_time_ms, open, high, low, close, volume, close_time_ms], the form of
# HyperliquidFuturesPublic.get_ui_klines.
CandleCallback = Callable[[str, HyperliquidKlineIntervals, Kline, bool], None]
# Mid price of every coin of one perp DEX, by Hyperliquid coin name.
MidsCallback = Callable[[dict[str, float]], None]
ReconnectCallback = Callable[[], None]


class AsyncHyperliquidWebsocketClient:
    """Hyperliquid futures market data stream.

    For binquant, it gives the same trigger as AsyncKucoinWebsocketClient:
    one KlineProduceModel on `queue` for each new candle of a subscription,
    which tells binquant to load that symbol's candles and run its
    strategies.

    For binbot streaming, the optional callbacks give live data without
    REST polling:

    - `on_candle(symbol, interval, kline, closed)` gets every candle update.
      `closed` is False for the running state of the open candle. When the
      first update of the next candle arrives, the last state of the
      previous candle is sent once more with `closed=True`, then the new
      candle with `closed=False`.
    - `on_mids(mids)` gets every allMids update (see subscribe_all_mids).
    - `on_reconnect()` is called after a dropped connection is open again
      and every subscription was sent again. Updates sent during the gap
      are lost, so the consumer must reload candle history from REST. The
      candle that was open before the drop is not sent as closed.

    Callbacks run on the event loop: they must not block.

    `symbol` is Hyperliquid's own name for the market (BTC, kPEPE,
    xyz:TSLA).

    The Hyperliquid SDK's websocket manager does not reconnect, so this
    client talks to the websocket itself: it reconnects with backoff and
    sends every subscription again. It uses aiohttp alone and never loads
    the SDK's signing stack, which would enable the GIL on free-threaded
    Python.

    Lifecycle:
        client = AsyncHyperliquidWebsocketClient(queue)
        await client.subscribe_klines("BTC", "15min")
        await client.run_forever()
    """

    def __init__(
        self,
        queue: asyncio.Queue | None = None,
        url: str = HYPERLIQUID_WS_URL,
        backoff_base: float = 0.75,
        max_backoff: float = 60,
        on_candle: CandleCallback | None = None,
        on_mids: MidsCallback | None = None,
        on_reconnect: ReconnectCallback | None = None,
    ) -> None:
        self.queue = queue
        self.url = url
        self.backoff_base = backoff_base
        self.max_backoff = max_backoff
        self.on_candle = on_candle
        self.on_mids = on_mids
        self.on_reconnect = on_reconnect
        # Open time of the newest candle queued, per (symbol, interval).
        self._last_open_time: dict[tuple[str, str], int] = {}
        # Latest state of the open candle, per (symbol, interval), for
        # on_candle.
        self._open_candles: dict[tuple[str, str], Kline] = {}
        # Subscriptions sent again after a reconnect, by their sorted items.
        self._subscriptions: dict[tuple[tuple[str, str], ...], dict[str, str]] = {}
        self._ws: ClientWebSocketResponse | None = None
        self._connected_before = False

    # -------------------------------------------------------
    # Subscription
    # -------------------------------------------------------

    async def subscribe_klines(self, symbol: str, interval: str) -> None:
        """Follow the candles of `symbol`. `interval` takes KuCoin names
        (15min), as AsyncKucoinWebsocketClient does."""
        bar = HyperliquidKlineIntervals.from_kucoin(interval).value
        await self._subscribe({"type": "candle", "coin": symbol, "interval": bar})

    async def unsubscribe_klines(self, symbol: str, interval: str) -> None:
        """Stop following the candles of `symbol`, also after a reconnect.
        `interval` takes KuCoin names (15min)."""
        bar = HyperliquidKlineIntervals.from_kucoin(interval).value
        await self._unsubscribe({"type": "candle", "coin": symbol, "interval": bar})
        self._open_candles.pop((symbol, bar), None)

    async def subscribe_all_mids(self, dex: str = "") -> None:
        """Follow the mid price of every coin of one perp DEX through
        on_mids: "" for the main DEX, "xyz" for HIP-3 markets such as
        xyz:TSLA. The coin names are those of the REST API."""
        subscription = {"type": "allMids"}
        if dex:
            subscription["dex"] = dex
        await self._subscribe(subscription)

    async def unsubscribe_all_mids(self, dex: str = "") -> None:
        subscription = {"type": "allMids"}
        if dex:
            subscription["dex"] = dex
        await self._unsubscribe(subscription)

    async def _subscribe(self, subscription: dict[str, str]) -> None:
        """Remember a subscription for every reconnect and send it now if
        the connection is open."""
        key = tuple(sorted(subscription.items()))
        if key in self._subscriptions:
            return
        if len(self._subscriptions) >= MAX_SUBSCRIPTIONS:
            raise ValueError(
                f"Hyperliquid allows {MAX_SUBSCRIPTIONS} subscriptions per "
                "connection; open another client"
            )
        self._subscriptions[key] = subscription
        if self._ws is not None and not self._ws.closed:
            await self._send(self._ws, "subscribe", subscription)
        logger.info("Subscribed to Hyperliquid %s", subscription)

    async def _unsubscribe(self, subscription: dict[str, str]) -> None:
        if self._subscriptions.pop(tuple(sorted(subscription.items())), None) is None:
            return
        if self._ws is not None and not self._ws.closed:
            await self._send(self._ws, "unsubscribe", subscription)
        logger.info("Unsubscribed from Hyperliquid %s", subscription)

    @staticmethod
    async def _send(
        ws: ClientWebSocketResponse, method: str, subscription: dict[str, str]
    ) -> None:
        await ws.send_str(json.dumps({"method": method, "subscription": subscription}))

    # -------------------------------------------------------
    # Connection
    # -------------------------------------------------------

    async def run_forever(self) -> None:
        """Stream until cancelled, reconnecting after any drop."""
        backoff = self.backoff_base
        async with aiohttp.ClientSession() as session:
            while True:
                try:
                    async with session.ws_connect(self.url) as ws:
                        backoff = self.backoff_base
                        await self._stream(ws)
                    logger.warning("Hyperliquid websocket closed; reconnecting")
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    logger.error("Hyperliquid websocket error: %s", error)
                finally:
                    self._ws = None
                await asyncio.sleep(
                    min(backoff + random.uniform(0, 1), self.max_backoff)
                )
                # Doubles up to the cap and stays there, however long the
                # outage lasts.
                backoff = min(backoff * 2, self.max_backoff)

    async def _stream(self, ws: ClientWebSocketResponse) -> None:
        """Subscribe everything on a fresh connection, then read until it
        closes, pinging so Hyperliquid keeps it open."""
        self._ws = ws
        for subscription in list(self._subscriptions.values()):
            await self._send(ws, "subscribe", subscription)
        if self._connected_before:
            # The last state seen before the drop may not be the candle's
            # final state, so it is never sent as closed.
            self._open_candles.clear()
            if self.on_reconnect is not None:
                # A failing hook must not keep every subscription offline:
                # the client keeps reading the new connection.
                try:
                    self.on_reconnect()
                except Exception:
                    logger.exception("Hyperliquid reconnect hook failed")
        self._connected_before = True
        pinger = asyncio.create_task(self._ping(ws))
        try:
            async for message in ws:
                if message.type == WSMsgType.TEXT:
                    # A bad message or a failing callback must not drop the
                    # connection for every other subscription.
                    try:
                        self.handle_message(message.data)
                    except Exception:
                        logger.exception("Hyperliquid message failed: %s", message.data)
                elif message.type in (WSMsgType.CLOSED, WSMsgType.ERROR):
                    break
        finally:
            pinger.cancel()

    @staticmethod
    async def _ping(ws: ClientWebSocketResponse) -> None:
        while not ws.closed:
            await asyncio.sleep(PING_INTERVAL_S)
            await ws.send_str(json.dumps({"method": "ping"}))

    # -------------------------------------------------------
    # Messages
    # -------------------------------------------------------

    def handle_message(self, raw: str) -> None:
        message: dict[str, Any] = json.loads(raw)
        channel = message.get("channel")
        if channel == "candle":
            self.process_candle(message["data"])
            self.process_candle_update(message["data"])
        elif channel == "allMids" and self.on_mids is not None:
            self.on_mids(
                {coin: to_float(px) for coin, px in message["data"]["mids"].items()}
            )

    def process_candle(self, candle: dict[str, Any]) -> None:
        """Queue the first update of each new candle of a subscription;
        updates of a candle already announced, and candles with no volume,
        are skipped. Each interval of a symbol is its own stream. Nothing is
        queued when the client has no queue."""
        if self.queue is None or float(candle.get("v") or 0) == 0:
            return
        symbol = str(candle["s"])
        stream = (symbol, str(candle["i"]))
        open_time = int(candle["t"])
        last = self._last_open_time.get(stream)
        if last is not None and open_time <= last:
            return
        self._last_open_time[stream] = open_time
        kline = KlineProduceModel(
            symbol=symbol,
            open_time=str(open_time),
            close_time=str(candle["T"]),
            open_price=str(candle["o"]),
            close_price=str(candle["c"]),
            high_price=str(candle["h"]),
            low_price=str(candle["l"]),
            volume=float(candle["v"]),
            market_type=MarketType.FUTURES,
        )
        try:
            self.queue.put_nowait(kline.model_dump())
        except asyncio.QueueFull:
            logger.error("Queue full, dropping %s", symbol)

    def process_candle_update(self, candle: dict[str, Any]) -> None:
        """Send every update of a candle to on_candle, and the last state of
        the previous candle as closed when the next one starts. Candles with
        no volume are sent too: they still carry the price. An update of a
        candle older than the open one is late and skipped."""
        if self.on_candle is None:
            return
        symbol = str(candle["s"])
        interval = HyperliquidKlineIntervals(candle["i"])
        stream = (symbol, interval.value)
        open_time = int(candle["t"])
        kline: Kline = [
            open_time,
            to_float(candle["o"]),
            to_float(candle["h"]),
            to_float(candle["l"]),
            to_float(candle["c"]),
            to_float(candle["v"]),
            int(candle["T"]),
        ]
        previous = self._open_candles.get(stream)
        if previous is not None and open_time < previous[0]:
            return
        # Stored before the callbacks run, so a failing callback cannot send
        # the same candle as closed twice.
        self._open_candles[stream] = kline
        if previous is not None and open_time > previous[0]:
            self.on_candle(symbol, interval, previous, True)
        self.on_candle(symbol, interval, kline, False)
