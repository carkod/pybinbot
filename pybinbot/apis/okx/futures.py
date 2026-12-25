"""OKX linear futures client. Implements the FuturesExchange interface.

`symbol` is always an OKX instrument id, for example BTC-USDC-SWAP. Binbot reads
it from `symbol_exchange.symbol`; this client never composes it.

OKX rules that differ from KuCoin, and how this client handles them:
- Net (one-way) mode is required. It is checked once, before the first order.
- Margin is isolated on every order. Leverage is a separate account call, made
  before an entry order.
- Stops and take profits are algo orders. They have an algoId, and a fill
  lives on the normal order that the trigger creates (`linked_order_id`).
- clOrdId allows letters and digits only, up to 32 characters.
- Time in force is part of ordType (limit, post_only, ioc, fok).
- Candles come newest first as strings, with a confirm flag.
"""

import logging
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from time import time
from typing import Any
from uuid import uuid4

from pybinbot.apis.okx.exceptions import (
    ALGO_NOT_FOUND_CODES,
    ORDER_NOT_FOUND_CODES,
    OkxAccountErrors,
    OkxErrors,
    OkxOrderRejected,
    is_order_rejection,
)
from pybinbot.apis.okx.rest import OkxRest
from pybinbot.models.derivatives import (
    FundingRateHistoryPoint,
    OpenInterestHistoryPoint,
)
from pybinbot.models.futures_exchange import (
    ContractSpec,
    ExchangeOrder,
    Fill,
    FuturesBalance,
    FuturesPosition,
    OrderBookSnapshot,
    ProtectiveOrder,
)
from pybinbot.models.order import OrderBase
from pybinbot.shared.maths import stop_is_loss, to_float
from pybinbot.shared.enums import (
    DealType,
    ExchangeId,
    OkxKlineIntervals,
    OrderSide,
    OrderStatus,
    Position,
    StopDirection,
    TimeInForce,
    TriggerPriceType,
)

Kline = list[int | float]

CANDLE_PAGE_SIZE = 100
CANCEL_ORDERS_BATCH = 20
CANCEL_ALGOS_BATCH = 10
SPEC_TTL_SECONDS = 3600
MAX_PAGES = 20
# OKX's recent-fills endpoint covers the last 3 days. A window that starts
# inside the last 2 days needs no history read; the extra day is a margin.
RECENT_FILLS_MS = 2 * 24 * 60 * 60 * 1000
TRIGGER_PX_TYPE = {
    TriggerPriceType.trade_price: "last",
    TriggerPriceType.mark_price: "mark",
    TriggerPriceType.index_price: "index",
}


def _inst_type(symbol: str) -> str:
    return "SWAP" if symbol.endswith("-SWAP") else "FUTURES"


def _plain(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _to_int(value: Any, default: int = 0) -> int:
    if value in (None, ""):
        return default
    return int(float(value))


class OkxFutures(OkxRest):
    exchange_id = ExchangeId.OKX

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._specs: dict[str, tuple[float, ContractSpec]] = {}
        self._net_mode_verified = False

    # ------------------------------------------------------------------
    # Contract rules
    # ------------------------------------------------------------------
    def get_contract_spec(self, symbol: str) -> ContractSpec:
        cached = self._specs.get(symbol)
        if cached and time() - cached[0] < SPEC_TTL_SECONDS:
            return cached[1]
        rows = self.call(
            self.public_api.get_instruments, instType=_inst_type(symbol), instId=symbol
        )
        if not rows:
            raise ValueError(f"OKX has no instrument {symbol}")
        row = rows[0]
        if row.get("ctType") != "linear":
            raise NotImplementedError(
                f"OKX {symbol} is not a linear contract; only linear is supported"
            )
        spec = ContractSpec(
            symbol=row["instId"],
            settle_currency=row["settleCcy"],
            multiplier=to_float(row["ctVal"]) * to_float(row.get("ctMult"), 1.0),
            lot_size=to_float(row["lotSz"]),
            min_size=to_float(row["minSz"]),
            tick_size=to_float(row["tickSz"]),
            max_leverage=_to_int(row.get("lever")) or None,
        )
        self._specs[symbol] = (time(), spec)
        return spec

    def _format_size(self, symbol: str, size: float) -> str:
        """Round down to a whole number of lots and enforce the minimum."""
        spec = self.get_contract_spec(symbol)
        lot = Decimal(str(spec.lot_size))
        lots = (Decimal(str(size)) / lot).to_integral_value(rounding=ROUND_DOWN)
        rounded = lots * lot
        if rounded < Decimal(str(spec.min_size)):
            raise ValueError(
                f"Size {size} is below the {symbol} minimum of {spec.min_size} contracts"
            )
        return _plain(rounded)

    def _format_price(self, symbol: str, price: float) -> str:
        tick = Decimal(str(self.get_contract_spec(symbol).tick_size))
        ticks = (Decimal(str(price)) / tick).to_integral_value(rounding=ROUND_HALF_UP)
        return _plain(ticks * tick)

    def get_max_allowed_leverage(self, symbol: str, position_notional: float) -> int:
        """Highest leverage that OKX allows for a position of this notional.

        Tiers are read from position-tiers. Their size bounds are taken to be
        contracts, so the notional is converted with the multiplier and the
        mark price. Confirm this against a live response before relying on it.
        """
        spec = self.get_contract_spec(symbol)
        rows = self.call(
            self.public_api.get_position_tiers,
            _inst_type(symbol),
            "isolated",
            instId=symbol,
        )
        if not rows:
            raise ValueError(f"No isolated margin risk tiers returned for {symbol}")
        contracts = position_notional / (self.get_mark_price(symbol) * spec.multiplier)
        tiers = sorted(rows, key=lambda tier: to_float(tier.get("minSz")))
        for tier in tiers:
            if to_float(tier.get("minSz")) <= contracts <= to_float(tier.get("maxSz")):
                return _to_int(tier["maxLever"])
        return _to_int(tiers[-1]["maxLever"])

    # ------------------------------------------------------------------
    # Market data
    # ------------------------------------------------------------------
    def get_ticker_price(self, symbol: str) -> float:
        rows = self.call(self.market_api.get_ticker, symbol)
        price = to_float(rows[0].get("last")) if rows else 0.0
        if price <= 0:
            raise ValueError(f"OKX ticker returned no valid price for {symbol}")
        return price

    def get_mark_price(self, symbol: str) -> float:
        rows = self.call(
            self.public_api.get_mark_price, _inst_type(symbol), instId=symbol
        )
        price = to_float(rows[0].get("markPx")) if rows else 0.0
        if price <= 0:
            raise ValueError(f"OKX mark price returned no valid value for {symbol}")
        return price

    def get_order_book(self, symbol: str, depth: int = 20) -> OrderBookSnapshot:
        rows = self.call(self.market_api.get_orderbook, symbol, sz=str(depth))
        book = rows[0] if rows else {}
        return OrderBookSnapshot(
            symbol=symbol,
            bids=[(float(level[0]), float(level[1])) for level in book.get("bids", [])],
            asks=[(float(level[0]), float(level[1])) for level in book.get("asks", [])],
            timestamp=_to_int(book.get("ts")),
        )

    def get_open_interest(self, symbol: str) -> str:
        rows = self.call(
            self.public_api.get_open_interest, _inst_type(symbol), instId=symbol
        )
        if not rows or rows[0].get("oi") in (None, ""):
            raise ValueError(f"open_interest not available for symbol {symbol}")
        return str(rows[0]["oi"])

    def get_open_interest_history(
        self,
        symbol: str,
        *,
        start_at: int | None = None,
        end_at: int | None = None,
        period: str = "5m",
    ) -> list[OpenInterestHistoryPoint]:
        if not symbol.strip():
            raise ValueError("symbol must not be empty")
        if start_at is not None and end_at is not None and start_at > end_at:
            raise ValueError("start_at must be less than or equal to end_at")
        rows = self.call(
            self.trading_data_api.get_open_interest_history,
            symbol,
            period=period,
            begin=str(start_at) if start_at is not None else "",
            end=str(end_at) if end_at is not None else "",
            limit=str(CANDLE_PAGE_SIZE),
        )
        points = [
            OpenInterestHistoryPoint.model_validate(
                {"ts": int(row[0]), "openInterest": float(row[1])}
            )
            for row in rows
        ]
        return sorted(points, key=lambda point: point.timestamp)

    def get_public_funding_history(
        self, symbol: str, start_at: int, end_at: int
    ) -> list[FundingRateHistoryPoint]:
        """Settled funding rates, oldest first. OKX keeps about three months."""
        if not symbol.strip():
            raise ValueError("symbol must not be empty")
        if start_at > end_at:
            raise ValueError("start_at must be less than or equal to end_at")
        points: dict[int, FundingRateHistoryPoint] = {}
        after = str(end_at + 1)
        for _ in range(MAX_PAGES):
            rows = self.call(
                self.public_api.funding_rate_history,
                symbol,
                after=after,
                limit=str(CANDLE_PAGE_SIZE),
            )
            if not rows:
                break
            for row in rows:
                funding_time = _to_int(row.get("fundingTime"))
                rate = row.get("realizedRate") or row.get("fundingRate")
                if start_at <= funding_time <= end_at and rate not in (None, ""):
                    points[funding_time] = FundingRateHistoryPoint(
                        symbol=symbol, funding_rate=float(rate), timepoint=funding_time
                    )
            oldest = min(_to_int(row.get("fundingTime")) for row in rows)
            if oldest <= start_at or len(rows) < CANDLE_PAGE_SIZE:
                break
            after = str(oldest)
        return [points[key] for key in sorted(points)]

    def _candles(
        self, symbol: str, bar: OkxKlineIntervals, count: int, end_ms: int | None
    ) -> list[list[str]]:
        """Newest-first raw candle rows, paged backwards from `end_ms`."""
        collected: list[list[str]] = []
        after = str(end_ms + 1) if end_ms is not None else ""
        while len(collected) < count:
            rows = self.call(
                self.market_api.get_history_candlesticks,
                symbol,
                after=after,
                bar=bar.value,
                limit=str(CANDLE_PAGE_SIZE),
            )
            if not rows:
                break
            collected.extend(rows)
            after = rows[-1][0]
            if len(rows) < CANDLE_PAGE_SIZE:
                break
        return collected

    def get_completed_klines(
        self, symbol: str, minutes: int, count: int, now_ms: int
    ) -> list[Kline]:
        """The `count` newest candles that closed before `now_ms`, oldest first:
        [open_time_ms, open, high, low, close, volume, turnover]. Volume is in
        contracts. Turnover is in the quote currency."""
        bar = OkxKlineIntervals.from_minutes(minutes)
        interval_ms = bar.get_ms()
        rows = self._candles(symbol, bar, count + 2, now_ms)
        by_open: dict[int, Kline] = {}
        for row in rows:
            open_time = int(row[0])
            if row[8] != "1" or open_time + interval_ms > now_ms:
                continue
            by_open[open_time] = [
                open_time,
                float(row[1]),
                float(row[2]),
                float(row[3]),
                float(row[4]),
                float(row[5]),
                float(row[7]),
            ]
        return [by_open[key] for key in sorted(by_open)][-count:]

    def get_ui_klines(
        self,
        symbol: str,
        interval: OkxKlineIntervals | str,
        limit: int | None = None,
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> list[Kline]:
        """Candles in Binance-compatible form, oldest first, including the
        bar that is still open:
        [open_time_ms, open, high, low, close, volume, close_time_ms]."""
        limit = 500 if limit is None else limit
        try:
            bar = OkxKlineIntervals(interval)
        except ValueError:
            bar = OkxKlineIntervals.from_kucoin(interval)
        interval_ms = bar.get_ms()
        rows = self._candles(symbol, bar, limit, end_time)
        klines: dict[int, Kline] = {}
        for row in rows:
            open_time = int(row[0])
            if start_time is not None and open_time < start_time:
                continue
            klines[open_time] = [
                open_time,
                float(row[1]),
                float(row[2]),
                float(row[3]),
                float(row[4]),
                float(row[5]),
                open_time + interval_ms - 1,
            ]
        return [klines[key] for key in sorted(klines)][-limit:]

    # ------------------------------------------------------------------
    # Account
    # ------------------------------------------------------------------
    def verify_account(self) -> dict[str, Any]:
        """Fail closed unless the account is in net (one-way) position mode."""
        rows = self.call(self.account_api.get_account_config)
        config: dict[str, Any] = rows[0] if rows else {}
        if config.get("posMode") != "net_mode":
            raise OkxAccountErrors(
                "OKX account must use net_mode (one-way) position mode, "
                f"found {config.get('posMode')!r}"
            )
        self._net_mode_verified = True
        return config

    def get_balance(self, currency: str) -> FuturesBalance:
        rows = self.call(self.account_api.get_account_balance, ccy=currency)
        details = (rows[0].get("details") or []) if rows else []
        detail: dict[str, Any] = next(
            (d for d in details if d.get("ccy") == currency), {}
        )
        available = detail.get("availEq") or detail.get("availBal")
        return FuturesBalance(
            currency=currency,
            available=to_float(available),
            equity=to_float(detail.get("eq")),
        )

    def _normalize_position(self, row: dict[str, Any]) -> FuturesPosition | None:
        if row.get("posSide") in ("long", "short"):
            raise OkxAccountErrors(
                "OKX returned a hedge-mode position; only net_mode is supported"
            )
        contracts = to_float(row.get("pos"))
        if contracts == 0:
            return None
        return FuturesPosition(
            symbol=row["instId"],
            side=Position.long if contracts > 0 else Position.short,
            quantity=abs(contracts),
            entry_price=to_float(row.get("avgPx")),
            mark_price=to_float(row.get("markPx")) or None,
            leverage=to_float(row.get("lever")) or None,
            liquidation_price=to_float(row.get("liqPx")) or None,
            unrealised_pnl=to_float(row.get("upl")),
            opened_at=_to_int(row.get("cTime")) or None,
        )

    def get_position(self, symbol: str) -> FuturesPosition | None:
        rows = self.call(
            self.account_api.get_positions, instType=_inst_type(symbol), instId=symbol
        )
        for row in rows:
            position = self._normalize_position(row)
            if position is not None:
                return position
        return None

    def list_positions(self, currency: str) -> list[FuturesPosition]:
        """Every open position whose margin currency is `currency`, in one
        request."""
        rows = self.call(self.account_api.get_positions)
        positions = [
            self._normalize_position(row) for row in rows if row.get("ccy") == currency
        ]
        return [position for position in positions if position is not None]

    def set_futures_leverage(self, symbol: str, leverage: int) -> object:
        return self.call(
            self.account_api.set_leverage,
            lever=str(leverage),
            mgnMode="isolated",
            instId=symbol,
        )

    # ------------------------------------------------------------------
    # Orders
    # ------------------------------------------------------------------
    @staticmethod
    def _client_id(client_oid: str | None) -> str:
        """OKX accepts letters and digits only, up to 32 characters."""
        value = (client_oid or uuid4().hex).replace("-", "")
        if not value.isalnum() or len(value) > 32:
            raise ValueError(
                "OKX client order ids must be 1-32 letters or digits, "
                f"got {client_oid!r}"
            )
        return value

    def _prepare(self, symbol: str, leverage: int, reduce_only: bool) -> None:
        if not self._net_mode_verified:
            self.verify_account()
        if not reduce_only:
            self.set_futures_leverage(symbol, leverage)

    def _normal_order_to_base(
        self,
        order: ExchangeOrder | None,
        *,
        order_id: str,
        client_oid: str,
        symbol: str,
        side: OrderSide,
        order_type: str,
        time_in_force: str,
        requested_qty: float,
    ) -> OrderBase:
        if order is None:
            # The order is not visible yet; report what was submitted.
            return OrderBase(
                order_type=order_type,
                time_in_force=time_in_force,
                timestamp=int(time() * 1000),
                order_id=order_id,
                client_oid=client_oid,
                requested_qty=requested_qty,
                order_side=side.value.lower(),
                pair=symbol,
                qty=0,
                price=0,
                status=OrderStatus.NEW,
                deal_type=DealType.base_order,
            )
        return OrderBase(
            order_type=order.order_type,
            time_in_force=order.time_in_force,
            timestamp=order.created_at,
            order_id=order_id,
            client_oid=client_oid,
            requested_qty=requested_qty,
            order_side=side.value.lower(),
            pair=symbol,
            qty=order.filled_size,
            price=order.avg_price,
            status=order.status,
            deal_type=DealType.base_order,
        )

    def _submit_normal(
        self,
        *,
        symbol: str,
        side: OrderSide,
        size: float,
        leverage: int,
        ord_type: str,
        price: float | None,
        reduce_only: bool,
        client_oid: str | None,
        order_type: str,
        time_in_force: str,
    ) -> OrderBase:
        self._prepare(symbol, leverage, reduce_only)
        client_id = self._client_id(client_oid)
        params: dict[str, Any] = {
            "instId": symbol,
            "tdMode": "isolated",
            "side": side.value.lower(),
            "ordType": ord_type,
            "sz": self._format_size(symbol, size),
            "clOrdId": client_id,
            "reduceOnly": "true" if reduce_only else "false",
        }
        if price is not None:
            params["px"] = self._format_price(symbol, price)
        try:
            rows = self.call(self.trade_api.place_order, **params)
        except OkxErrors as exc:
            if is_order_rejection(exc):
                raise OkxOrderRejected(exc.code, exc.message, exc.endpoint) from exc
            raise
        if not rows or not rows[0].get("ordId"):
            raise RuntimeError(
                f"Order submission was not acknowledged for {symbol} (clOrdId {client_id})"
            )
        order_id = rows[0]["ordId"]
        order = self.get_order(symbol, order_id=order_id)
        return self._normal_order_to_base(
            order,
            order_id=order_id,
            client_oid=client_id,
            symbol=symbol,
            side=side,
            order_type=order_type,
            time_in_force=time_in_force,
            requested_qty=size,
        )

    def place_futures_limit_order(
        self,
        *,
        symbol: str,
        side: OrderSide,
        size: float,
        leverage: int,
        price: float,
        reduce_only: bool = False,
        time_in_force: TimeInForce = TimeInForce.gtc,
        post_only: bool = False,
        client_oid: str | None = None,
    ) -> OrderBase:
        """Limit entry or reduce-only exit. Use GTC for resting orders and IOC
        for an immediate close leg."""
        if post_only and time_in_force != TimeInForce.gtc:
            raise ValueError("post_only orders are good till cancelled")
        if post_only:
            ord_type = "post_only"
        else:
            ord_type = {
                TimeInForce.gtc: "limit",
                TimeInForce.ioc: "ioc",
                TimeInForce.fok: "fok",
            }[time_in_force]
        return self._submit_normal(
            symbol=symbol,
            side=side,
            size=size,
            leverage=leverage,
            ord_type=ord_type,
            price=price,
            reduce_only=reduce_only,
            client_oid=client_oid,
            order_type="limit",
            time_in_force=time_in_force.value,
        )

    def place_futures_market_order(
        self,
        *,
        symbol: str,
        side: OrderSide,
        size: float,
        leverage: int,
        client_oid: str | None = None,
    ) -> OrderBase:
        """Reduce-only market exit."""
        return self._submit_normal(
            symbol=symbol,
            side=side,
            size=size,
            leverage=leverage,
            ord_type="market",
            price=None,
            reduce_only=True,
            client_oid=client_oid,
            order_type="market",
            time_in_force="GTC",
        )

    def _submit_algo(
        self,
        *,
        symbol: str,
        side: OrderSide,
        size: float,
        leverage: int,
        stop: StopDirection,
        stop_price: float,
        stop_price_type: TriggerPriceType,
        limit_price: float | None,
        client_oid: str | None,
    ) -> OrderBase:
        self._prepare(symbol, leverage, reduce_only=True)
        client_id = self._client_id(client_oid)
        prefix = "sl" if stop_is_loss(side, stop) else "tp"
        params: dict[str, Any] = {
            "instId": symbol,
            "tdMode": "isolated",
            "side": side.value.lower(),
            "ordType": "conditional",
            "sz": self._format_size(symbol, size),
            "reduceOnly": "true",
            "algoClOrdId": client_id,
            f"{prefix}TriggerPx": self._format_price(symbol, stop_price),
            f"{prefix}TriggerPxType": TRIGGER_PX_TYPE[stop_price_type],
            # -1 tells OKX to close at market when the order triggers.
            f"{prefix}OrdPx": (
                "-1" if limit_price is None else self._format_price(symbol, limit_price)
            ),
        }
        try:
            rows = self.call(self.trade_api.place_algo_order, **params)
        except OkxErrors as exc:
            if is_order_rejection(exc):
                raise OkxOrderRejected(exc.code, exc.message, exc.endpoint) from exc
            raise
        if not rows or not rows[0].get("algoId"):
            raise RuntimeError(
                f"Conditional order was not acknowledged for {symbol} (algoClOrdId {client_id})"
            )
        # Acknowledged, not filled. The consumer follows later fills through
        # get_order(), which reads the order that the trigger creates.
        return OrderBase(
            order_type="limit" if limit_price is not None else "market",
            time_in_force="GTC",
            timestamp=int(time() * 1000),
            order_id=rows[0]["algoId"],
            client_oid=client_id,
            requested_qty=size,
            stop_price=stop_price,
            order_side=side.value.lower(),
            pair=symbol,
            qty=0,
            price=0,
            status=OrderStatus.NEW,
            deal_type=DealType.base_order,
        )

    def place_futures_stop_limit_order(
        self,
        *,
        symbol: str,
        side: OrderSide,
        size: float,
        leverage: int,
        price: float,
        stop: StopDirection,
        stop_price: float,
        stop_price_type: TriggerPriceType = TriggerPriceType.trade_price,
        client_oid: str | None = None,
    ) -> OrderBase:
        return self._submit_algo(
            symbol=symbol,
            side=side,
            size=size,
            leverage=leverage,
            stop=stop,
            stop_price=stop_price,
            stop_price_type=stop_price_type,
            limit_price=price,
            client_oid=client_oid,
        )

    def place_futures_stop_market_order(
        self,
        *,
        symbol: str,
        side: OrderSide,
        size: float,
        leverage: int,
        stop: StopDirection,
        stop_price: float,
        stop_price_type: TriggerPriceType = TriggerPriceType.trade_price,
        client_oid: str | None = None,
    ) -> OrderBase:
        return self._submit_algo(
            symbol=symbol,
            side=side,
            size=size,
            leverage=leverage,
            stop=stop,
            stop_price=stop_price,
            stop_price_type=stop_price_type,
            limit_price=None,
            client_oid=client_oid,
        )

    # ------------------------------------------------------------------
    # Order state
    # ------------------------------------------------------------------
    @staticmethod
    def _normal_order(row: dict[str, Any]) -> ExchangeOrder:
        ord_type = row.get("ordType", "")
        time_in_force = {"ioc": "IOC", "fok": "FOK"}.get(ord_type, "GTC")
        return ExchangeOrder(
            order_id=row["ordId"],
            client_oid=row.get("clOrdId") or None,
            symbol=row["instId"],
            side=OrderSide(row["side"].upper()),
            order_type="market" if ord_type == "market" else "limit",
            status=OrderStatus.map_from_okx_status(row.get("state", "")),
            size=to_float(row.get("sz")),
            filled_size=to_float(row.get("accFillSz")),
            avg_price=to_float(row.get("avgPx")),
            price=to_float(row.get("px")),
            reduce_only=str(row.get("reduceOnly")).lower() == "true",
            time_in_force=time_in_force,
            created_at=_to_int(row.get("cTime")),
            updated_at=_to_int(row.get("uTime")),
            exchange_status=str(row.get("state", "")),
            is_active=row.get("state") in ("live", "partially_filled"),
            closed_at=(
                _to_int(row.get("uTime")) or None
                if row.get("state") not in ("live", "partially_filled")
                else None
            ),
        )

    def _algo_order(self, row: dict[str, Any]) -> ExchangeOrder:
        is_loss = bool(row.get("slTriggerPx"))
        trigger = to_float(row.get("slTriggerPx" if is_loss else "tpTriggerPx"))
        limit = to_float(row.get("slOrdPx" if is_loss else "tpOrdPx"))
        order = ExchangeOrder(
            order_id=row["algoId"],
            client_oid=row.get("algoClOrdId") or None,
            symbol=row["instId"],
            side=OrderSide(row["side"].upper()),
            order_type="market" if limit <= 0 else "limit",
            status=OrderStatus.map_from_okx_algo_state(row.get("state", "")),
            size=to_float(row.get("sz")),
            price=max(limit, 0),
            reduce_only=str(row.get("reduceOnly")).lower() == "true",
            is_conditional=True,
            trigger_price=trigger,
            created_at=_to_int(row.get("cTime")),
            updated_at=_to_int(row.get("uTime")),
            exchange_status=str(row.get("state", "")),
            is_active=row.get("state") in ("live", "pause"),
            triggered=row.get("state") in ("effective", "partially_effective"),
        )
        if order.status not in (OrderStatus.FILLED, OrderStatus.PARTIALLY_FILLED):
            return order
        # The algo order triggered. The fill is on the order it created.
        linked_id = row.get("ordId") or next(iter(row.get("ordIdList") or []), None)
        linked = (
            self.get_order(order.symbol, order_id=linked_id)
            if linked_id
            else self.get_order(order.symbol, client_oid=order.client_oid)
        )
        if linked is None:
            # Triggered but the created order is not visible yet.
            order.status = OrderStatus.NEW
            return order
        order.linked_order_id = linked.order_id
        order.status = linked.status
        order.filled_size = linked.filled_size
        order.avg_price = linked.avg_price
        order.updated_at = linked.updated_at or order.updated_at
        return order

    def get_order(
        self,
        symbol: str,
        order_id: str | None = None,
        client_oid: str | None = None,
    ) -> ExchangeOrder | None:
        """A normal order, or the conditional order with that id. None when OKX
        does not know it. A triggered conditional order reports the fill of
        the order it created."""
        if order_id is None and client_oid is None:
            raise ValueError("order_id or client_oid is required")
        try:
            rows = self.call(
                self.trade_api.get_order,
                symbol,
                ordId=order_id or "",
                clOrdId=client_oid or "",
            )
            if rows:
                return self._normal_order(rows[0])
        except OkxErrors as exc:
            if exc.code not in ORDER_NOT_FOUND_CODES:
                raise
        try:
            rows = self.call(
                self.trade_api.get_algo_order_details,
                algoId=order_id or "",
                algoClOrdId=client_oid or "",
            )
        except OkxErrors as exc:
            if exc.code not in ALGO_NOT_FOUND_CODES:
                raise
            return None
        return self._algo_order(rows[0]) if rows else None

    def list_fills(
        self,
        symbol: str,
        order_id: str | None = None,
        *,
        start_at: int | None = None,
        end_at: int | None = None,
    ) -> list[Fill]:
        """Fills of one normal order, or of the symbol in a time window (ms),
        newest first. Recent fills (last 3 days) and the three-month history
        are both read and merged by trade id, because a window or an order
        can span both. History is skipped only when the window starts inside
        the recent period."""
        fills: dict[str, Fill] = {}
        for recent, fetch in (
            (True, self.trade_api.get_fills),
            (False, self.trade_api.get_fills_history),
        ):
            if (
                not recent
                and start_at is not None
                and start_at >= int(time() * 1000) - RECENT_FILLS_MS
            ):
                break
            after = ""
            for _ in range(MAX_PAGES):
                kwargs: dict[str, Any] = {
                    "instType": _inst_type(symbol),
                    "instId": symbol,
                    "ordId": order_id or "",
                    "after": after,
                    "limit": str(CANDLE_PAGE_SIZE),
                }
                if recent:
                    kwargs["begin"] = str(start_at) if start_at is not None else ""
                    kwargs["end"] = str(end_at) if end_at is not None else ""
                rows = self.call(fetch, **kwargs)
                for row in rows:
                    if order_id is not None and row.get("ordId") != order_id:
                        continue
                    fill_time = _to_int(row.get("fillTime") or row.get("ts"))
                    if (start_at is not None and fill_time < start_at) or (
                        end_at is not None and fill_time > end_at
                    ):
                        continue
                    if not row.get("tradeId") or not row.get("ordId"):
                        raise ValueError(f"OKX sent an incomplete fill: {row!r}")
                    fills[row["tradeId"]] = Fill(
                        order_id=row["ordId"],
                        trade_id=row["tradeId"],
                        symbol=row["instId"],
                        side=OrderSide(row["side"].upper()),
                        size=to_float(row.get("fillSz")),
                        price=to_float(row.get("fillPx")),
                        # OKX reports a fee paid as a negative number.
                        fee=-to_float(row.get("fee")),
                        time=fill_time,
                    )
                if len(rows) < CANDLE_PAGE_SIZE:
                    break
                # Rows come newest first: older pages are before the window.
                oldest = _to_int(rows[-1].get("fillTime") or rows[-1].get("ts"))
                if start_at is not None and oldest < start_at:
                    break
                after = rows[-1]["billId"]
        return sorted(fills.values(), key=lambda fill: fill.time, reverse=True)

    def get_order_execution(
        self, order_id: str, symbol: str
    ) -> tuple[float, float, int]:
        """Confirmed cumulative fill: (contracts, weighted price, last time ms).
        Price and time are 0 when the fills are not confirmed."""
        order = self.get_order(symbol, order_id=order_id)
        quantity = order.filled_size if order else 0.0
        price = order.avg_price if order else 0.0
        executed_at = order.updated_at if order else 0
        if quantity > 0 and price > 0:
            return quantity, price, executed_at

        fills = self.list_fills(
            symbol, (order.linked_order_id if order else None) or order_id
        )
        filled_quantity = sum(fill.size for fill in fills)
        notional = sum(fill.size * fill.price for fill in fills)
        if filled_quantity < quantity or filled_quantity <= 0 or notional <= 0:
            return quantity, 0, 0
        return (
            filled_quantity,
            notional / filled_quantity,
            max(fill.time for fill in fills),
        )

    def list_protective_orders(self, symbol: str) -> list[ProtectiveOrder]:
        orders: list[ProtectiveOrder] = []
        after = ""
        for _ in range(MAX_PAGES):
            rows = self.call(
                self.trade_api.order_algos_list,
                ordType="conditional",
                instType=_inst_type(symbol),
                instId=symbol,
                after=after,
                limit=str(CANDLE_PAGE_SIZE),
            )
            for row in rows:
                is_loss = bool(row.get("slTriggerPx"))
                side = OrderSide(row["side"].upper())
                limit = to_float(row.get("slOrdPx" if is_loss else "tpOrdPx"))
                orders.append(
                    ProtectiveOrder(
                        order_id=row["algoId"],
                        client_oid=row.get("algoClOrdId") or None,
                        symbol=row["instId"],
                        side=side,
                        size=to_float(row.get("sz")),
                        trigger_price=to_float(
                            row.get("slTriggerPx" if is_loss else "tpTriggerPx")
                        ),
                        trigger_direction=(
                            StopDirection.down
                            if (side == OrderSide.sell) == is_loss
                            else StopDirection.up
                        ),
                        limit_price=limit if limit > 0 else None,
                        reduce_only=str(row.get("reduceOnly")).lower() == "true",
                        created_at=_to_int(row.get("cTime")),
                    )
                )
            if len(rows) < CANDLE_PAGE_SIZE:
                break
            after = rows[-1]["algoId"]
        return orders

    # ------------------------------------------------------------------
    # Cancellation
    # ------------------------------------------------------------------
    def cancel_order(self, symbol: str, order_id: str) -> bool:
        """True when OKX acknowledged it. `call` raises on a refused cancel."""
        rows = self.call(self.trade_api.cancel_order, symbol, ordId=order_id)
        return any(row.get("ordId") == order_id for row in rows)

    def cancel_all_futures_orders(self, symbol: str) -> list[str]:
        """Cancel every resting normal order. Conditional orders are not
        touched; use cancel_protective_orders for those."""
        cancelled: list[str] = []
        for _ in range(MAX_PAGES):
            rows = self.call(
                self.trade_api.get_order_list,
                instType=_inst_type(symbol),
                instId=symbol,
                limit=str(CANDLE_PAGE_SIZE),
            )
            order_ids = [row["ordId"] for row in rows]
            if not order_ids:
                break
            for start in range(0, len(order_ids), CANCEL_ORDERS_BATCH):
                batch = order_ids[start : start + CANCEL_ORDERS_BATCH]
                self.call(
                    self.trade_api.cancel_multiple_orders,
                    [{"instId": symbol, "ordId": order_id} for order_id in batch],
                )
                cancelled.extend(batch)
            if len(order_ids) < CANDLE_PAGE_SIZE:
                break
        return cancelled

    def cancel_protective_orders(self, symbol: str, order_ids: list[str]) -> list[str]:
        """The algo ids OKX acknowledged. `call` raises on a refused item."""
        acknowledged: list[str] = []
        for start in range(0, len(order_ids), CANCEL_ALGOS_BATCH):
            batch = order_ids[start : start + CANCEL_ALGOS_BATCH]
            rows = self.call(
                self.trade_api.cancel_algo_order,
                [{"instId": symbol, "algoId": algo_id} for algo_id in batch],
            )
            acknowledged.extend(str(row["algoId"]) for row in rows if row.get("algoId"))
        if order_ids:
            logging.info(
                "Cancelled %d OKX conditional orders on %s", len(acknowledged), symbol
            )
        return acknowledged
