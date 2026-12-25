import asyncio
import json
import logging
import random
from typing import Any

import aiohttp
from aiohttp import ClientWebSocketResponse, WSMsgType

from pybinbot.models.signals import KlineProduceModel
from pybinbot.shared.enums import HyperliquidKlineIntervals, MarketType

logger = logging.getLogger(__name__)

HYPERLIQUID_WS_URL = "wss://api.hyperliquid.xyz/ws"
# Hyperliquid allows 1000 subscriptions per IP address.
MAX_SUBSCRIPTIONS = 1000
# Hyperliquid closes a connection that sends nothing for 60 seconds.
PING_INTERVAL_S = 50


class AsyncHyperliquidWebsocketClient:
    """Hyperliquid futures candle stream for binquant.

    Gives the same trigger as AsyncKucoinWebsocketClient: one
    KlineProduceModel on the queue for each new candle of a subscription,
    which tells binquant to load that symbol's candles and run its strategies.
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
        queue: asyncio.Queue,
        url: str = HYPERLIQUID_WS_URL,
        backoff_base: float = 0.75,
        max_backoff: float = 60,
    ) -> None:
        self.queue = queue
        self.url = url
        self.backoff_base = backoff_base
        self.max_backoff = max_backoff
        # Open time of the newest candle queued, per (symbol, interval).
        self._last_open_time: dict[tuple[str, str], int] = {}
        self._subscriptions: dict[tuple[str, str], dict[str, str]] = {}
        self._ws: ClientWebSocketResponse | None = None

    # -------------------------------------------------------
    # Subscription
    # -------------------------------------------------------

    async def subscribe_klines(self, symbol: str, interval: str) -> None:
        """Follow the candles of `symbol`. `interval` takes KuCoin names
        (15min), as AsyncKucoinWebsocketClient does."""
        bar = HyperliquidKlineIntervals.from_kucoin(interval).value
        if (symbol, bar) in self._subscriptions:
            return
        if len(self._subscriptions) >= MAX_SUBSCRIPTIONS:
            raise ValueError(
                f"Hyperliquid allows {MAX_SUBSCRIPTIONS} subscriptions per "
                "connection; open another client"
            )
        subscription = {"type": "candle", "coin": symbol, "interval": bar}
        self._subscriptions[(symbol, bar)] = subscription
        if self._ws is not None and not self._ws.closed:
            await self._send_subscription(self._ws, subscription)
        logger.info("Subscribed to Hyperliquid %s %s candles", symbol, bar)

    @staticmethod
    async def _send_subscription(
        ws: ClientWebSocketResponse, subscription: dict[str, str]
    ) -> None:
        await ws.send_str(
            json.dumps({"method": "subscribe", "subscription": subscription})
        )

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
            await self._send_subscription(ws, subscription)
        pinger = asyncio.create_task(self._ping(ws))
        try:
            async for message in ws:
                if message.type == WSMsgType.TEXT:
                    self.handle_message(message.data)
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
    # Candles
    # -------------------------------------------------------

    def handle_message(self, raw: str) -> None:
        message: dict[str, Any] = json.loads(raw)
        if message.get("channel") == "candle":
            self.process_candle(message["data"])

    def process_candle(self, candle: dict[str, Any]) -> None:
        """Queue the first update of each new candle of a subscription;
        updates of a candle already announced, and candles with no volume,
        are skipped. Each interval of a symbol is its own stream."""
        if float(candle.get("v") or 0) == 0:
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
