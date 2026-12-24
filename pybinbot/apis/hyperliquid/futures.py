"""Hyperliquid perpetuals client. Implements the FuturesExchange interface.

`symbol` is always the Hyperliquid coin name: BTC, kPEPE on the main DEX, or
xyz:TSLA on the xyz HIP-3 DEX. Binbot reads it from `symbol_exchange`; this
client never composes it.

Hyperliquid rules that differ from KuCoin and OKX, and how this client handles
them:
- Sizes are in coin units (szDecimals), so the multiplier is 1. A k-prefixed
  coin such as kPEPE counts 1000 tokens as one unit.
- Prices allow 5 significant figures and at most 6 - szDecimals decimals, so
  the price step depends on the price (tick_size_at_price).
- The smallest order is worth 10 USDC.
- Leverage is set per coin with a separate signed action. Margin is isolated.
- Stop loss and take profit orders always trigger on the mark price.
- There is no market order: a market exit is an IOC limit order with a 5%
  price cap, as in the official SDK.
- Client order ids are 16-byte hex strings (0x + 32 hex digits).
- Reads need only the account address; actions are signed by an API wallet.
- There is no open interest history and no FOK time in force.
"""

import logging
from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from time import time
from typing import Any
from uuid import uuid4

from hyperliquid.utils.types import Cloid

from pybinbot.apis.hyperliquid.rest import (
    INFO_WEIGHT,
    LIGHT_INFO_WEIGHT,
    HyperliquidRest,
)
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
from pybinbot.shared.enums import (
    DealType,
    ExchangeId,
    HyperliquidKlineIntervals,
    OrderSide,
    OrderStatus,
    Position,
    StopDirection,
    TimeInForce,
    TriggerPriceType,
)
from pybinbot.shared.maths import decimal_places, tick_size_at_price

Kline = list[int | float]

PRICE_SIGNIFICANT_FIGURES = 5
PERP_MAX_DECIMALS = 6
MIN_ORDER_VALUE = 10.0
MARKET_SLIPPAGE = 0.05
SPEC_TTL_SECONDS = 3600
FUNDING_PAGE_SIZE = 500
MAX_PAGES = 20
CANDLE_ITEMS_PER_WEIGHT = 60
FILLS_WEIGHT = 120  # userFills adds 1 per 20 fills, up to 2000 fills
FILLS_PAGE_SIZE = 2000
FILL_SIZE_TOLERANCE = 1e-9
TIME_IN_FORCE = {TimeInForce.gtc: "Gtc", TimeInForce.ioc: "Ioc"}


def dex_of(symbol: str) -> str:
    """The perp DEX of a coin name: "" for the main DEX, "xyz" for xyz:TSLA."""
    return symbol.split(":", 1)[0] if ":" in symbol else ""


def _to_float(value: Any, default: float = 0.0) -> float:
    if value in (None, ""):
        return default
    return float(value)


def _stop_is_loss(side: OrderSide, stop: StopDirection) -> bool:
    """A sell that fires on a fall, or a buy that fires on a rise, protects a
    position. The opposite pairs take profit."""
    return (side == OrderSide.sell and stop == StopDirection.down) or (
        side == OrderSide.buy and stop == StopDirection.up
    )


def _side(value: str) -> OrderSide:
    """Hyperliquid writes B for a buy and A (ask) for a sell."""
    return OrderSide.buy if value == "B" else OrderSide.sell


class HyperliquidFutures(HyperliquidRest):
    exchange_id = ExchangeId.HYPERLIQUID

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._metas: dict[str, tuple[float, dict[str, Any]]] = {}
        self._token_names: dict[int, str] | None = None
        self._account_verified = False

    # ------------------------------------------------------------------
    # Contract rules
    # ------------------------------------------------------------------
    def _meta(self, dex: str) -> dict[str, Any]:
        cached = self._metas.get(dex)
        if cached and time() - cached[0] < SPEC_TTL_SECONDS:
            return cached[1]
        meta = self.call(self.info.meta, dex=dex)
        self._metas[dex] = (time(), meta)
        return meta

    def collateral_currency(self, dex: str) -> str:
        """The currency a perp DEX settles in, from its collateralToken.

        The main DEX and xyz use USDC; other HIP-3 DEXs use USDH, USDE or
        USDT0. Positions, PnL and balances are grouped by this currency.
        """
        token = self._meta(dex).get("collateralToken")
        if self._token_names is None:
            spot = self.call(self.info.spot_meta)
            self._token_names = {
                int(row["index"]): str(row["name"]) for row in spot["tokens"]
            }
        if token is None or int(token) not in self._token_names:
            raise ValueError(
                f"Hyperliquid DEX {dex or 'main'!r} has an unknown collateral token "
                f"{token!r}"
            )
        return self._token_names[int(token)]

    def _asset(self, symbol: str) -> dict[str, Any]:
        for asset in self._meta(dex_of(symbol))["universe"]:
            if asset["name"] == symbol:
                if asset.get("isDelisted"):
                    raise ValueError(f"Hyperliquid {symbol} is delisted")
                return asset
        raise ValueError(f"Hyperliquid has no perp {symbol}")

    def get_contract_spec(self, symbol: str) -> ContractSpec:
        asset = self._asset(symbol)
        size_decimals = int(asset["szDecimals"])
        lot = 10.0**-size_decimals
        return ContractSpec(
            symbol=symbol,
            settle_currency=self.collateral_currency(dex_of(symbol)),
            multiplier=1.0,
            lot_size=lot,
            min_size=lot,
            tick_size=10.0 ** -(PERP_MAX_DECIMALS - size_decimals),
            max_leverage=int(asset["maxLeverage"]),
            price_significant_figures=PRICE_SIGNIFICANT_FIGURES,
            min_notional=MIN_ORDER_VALUE,
        )

    def _format_size(
        self, symbol: str, size: float, price: float, reduce_only: bool
    ) -> float:
        """Round down to szDecimals. An opening order must be worth at least
        10 USDC; Hyperliquid refuses smaller ones."""
        spec = self.get_contract_spec(symbol)
        lot = Decimal(str(spec.lot_size))
        rounded = (Decimal(str(size)) / lot).to_integral_value(
            rounding=ROUND_DOWN
        ) * lot
        if rounded <= 0:
            raise ValueError(
                f"Size {size} is below the {symbol} lot size of {spec.lot_size}"
            )
        if not reduce_only and float(rounded) * price < spec.min_notional:
            raise ValueError(
                f"Order value {float(rounded) * price:.2f} is below the "
                f"{symbol} minimum of {spec.min_notional} {spec.settle_currency}"
            )
        return float(rounded)

    def _format_price(
        self, symbol: str, price: float, rounding: str = ROUND_HALF_UP
    ) -> float:
        """Round to a valid price: 5 significant figures and at most
        6 - szDecimals decimals. The default is the nearest valid price, for
        trigger prices. Executable limits use `_limit_price`. A price that is
        already valid is never moved."""
        spec = self.get_contract_spec(symbol)
        tick = Decimal(
            str(
                tick_size_at_price(
                    price,
                    spec.tick_size,
                    decimal_places(spec.tick_size),
                    spec.price_significant_figures,
                )
            )
        )
        ticks = (Decimal(str(price)) / tick).to_integral_value(rounding=rounding)
        return float(ticks * tick)

    def _limit_price(self, symbol: str, side: OrderSide, price: float) -> float:
        """A limit is the most a buy may pay or the least a sell may take, so
        a buy rounds down and a sell rounds up. Rounding to the nearest price
        could cross the caller's limit, or widen a market exit's cap."""
        rounding = ROUND_FLOOR if side == OrderSide.buy else ROUND_CEILING
        return self._format_price(symbol, price, rounding)

    def get_max_allowed_leverage(self, symbol: str, position_notional: float) -> int:
        """Highest leverage for a position of this notional. Tiered markets
        lower it above a notional bound; the others use maxLeverage."""
        asset = self._asset(symbol)
        tables = dict(self._meta(dex_of(symbol)).get("marginTables") or [])
        table = tables.get(asset.get("marginTableId"))
        if not table:
            return int(asset["maxLeverage"])
        leverage = int(asset["maxLeverage"])
        for tier in sorted(
            table["marginTiers"], key=lambda tier: float(tier["lowerBound"])
        ):
            if float(tier["lowerBound"]) <= position_notional:
                leverage = int(tier["maxLeverage"])
        return leverage

    # ------------------------------------------------------------------
    # Market data
    # ------------------------------------------------------------------
    def get_ticker_price(self, symbol: str) -> float:
        """The mid price. Hyperliquid has no last-trade ticker; the mid is
        the cheapest live price (allMids, weight 2)."""
        mids = self.call(self.info.all_mids, dex_of(symbol), weight=LIGHT_INFO_WEIGHT)
        price = _to_float(mids.get(symbol))
        if price <= 0:
            raise ValueError(f"Hyperliquid returned no valid mid price for {symbol}")
        return price

    def get_asset_contexts(self, dex: str = "") -> dict[str, dict[str, Any]]:
        """Mark price, funding, open interest and 24h volume of every live
        perp on one DEX, in one request (weight 20)."""
        meta, contexts = self.call(
            self.info.post, "/info", {"type": "metaAndAssetCtxs", "dex": dex}
        )
        return {
            asset["name"]: context
            for asset, context in zip(meta["universe"], contexts)
            if not asset.get("isDelisted")
        }

    def get_mark_price(self, symbol: str) -> float:
        context = self.get_asset_contexts(dex_of(symbol)).get(symbol) or {}
        price = _to_float(context.get("markPx"))
        if price <= 0:
            raise ValueError(f"Hyperliquid returned no valid mark price for {symbol}")
        return price

    def get_order_book(self, symbol: str, depth: int = 20) -> OrderBookSnapshot:
        """Best levels first. Hyperliquid returns at most 20 per side."""
        book = self.call(self.info.l2_snapshot, symbol, weight=LIGHT_INFO_WEIGHT)
        bids, asks = book.get("levels") or [[], []]
        return OrderBookSnapshot(
            symbol=symbol,
            bids=[(float(level["px"]), float(level["sz"])) for level in bids[:depth]],
            asks=[(float(level["px"]), float(level["sz"])) for level in asks[:depth]],
            timestamp=int(book.get("time") or 0),
        )

    def get_open_interest(self, symbol: str) -> str:
        context = self.get_asset_contexts(dex_of(symbol)).get(symbol) or {}
        if context.get("openInterest") in (None, ""):
            raise ValueError(f"open_interest not available for symbol {symbol}")
        return str(context["openInterest"])

    def get_open_interest_history(
        self,
        symbol: str,
        *,
        start_at: int | None = None,
        end_at: int | None = None,
    ) -> list[OpenInterestHistoryPoint]:
        raise NotImplementedError("Hyperliquid has no open interest history endpoint")

    def get_public_funding_history(
        self, symbol: str, start_at: int, end_at: int
    ) -> list[FundingRateHistoryPoint]:
        """Settled hourly funding rates, oldest first."""
        if not symbol.strip():
            raise ValueError("symbol must not be empty")
        if start_at > end_at:
            raise ValueError("start_at must be less than or equal to end_at")
        points: dict[int, FundingRateHistoryPoint] = {}
        page_start = start_at
        for _ in range(MAX_PAGES):
            rows = self.call(
                self.info.funding_history,
                symbol,
                page_start,
                end_at,
                weight=INFO_WEIGHT + FUNDING_PAGE_SIZE // 20,
            )
            for row in rows:
                funding_time = int(row["time"])
                if start_at <= funding_time <= end_at:
                    points[funding_time] = FundingRateHistoryPoint(
                        symbol=symbol,
                        funding_rate=float(row["fundingRate"]),
                        timepoint=funding_time,
                    )
            if len(rows) < FUNDING_PAGE_SIZE:
                break
            page_start = max(int(row["time"]) for row in rows) + 1
        return [points[key] for key in sorted(points)]

    def _candles(
        self,
        symbol: str,
        interval: HyperliquidKlineIntervals,
        start_ms: int,
        end_ms: int,
    ) -> list[dict[str, Any]]:
        expected = max((end_ms - start_ms) // interval.get_ms(), 1)
        return self.call(
            self.info.candles_snapshot,
            symbol,
            interval.value,
            start_ms,
            end_ms,
            weight=INFO_WEIGHT + expected // CANDLE_ITEMS_PER_WEIGHT,
        )

    def get_completed_klines(
        self, symbol: str, minutes: int, count: int, now_ms: int
    ) -> list[Kline]:
        """The `count` newest candles that closed before `now_ms`, oldest
        first: [open_time_ms, open, high, low, close, volume, turnover].

        Volume is in coin units. Hyperliquid candles carry no quote turnover,
        so turnover is estimated as volume * (high + low + close) / 3.
        Hyperliquid keeps only the newest 5000 candles.
        """
        interval = HyperliquidKlineIntervals.from_minutes(minutes)
        interval_ms = interval.get_ms()
        rows = self._candles(
            symbol, interval, now_ms - (count + 2) * interval_ms, now_ms
        )
        by_open: dict[int, Kline] = {}
        for row in rows:
            open_time = int(row["t"])
            if open_time + interval_ms > now_ms:
                continue
            high, low, close = float(row["h"]), float(row["l"]), float(row["c"])
            volume = float(row["v"])
            by_open[open_time] = [
                open_time,
                float(row["o"]),
                high,
                low,
                close,
                volume,
                volume * (high + low + close) / 3,
            ]
        return [by_open[key] for key in sorted(by_open)][-count:]

    def get_klines(
        self,
        symbol: str,
        interval: HyperliquidKlineIntervals | str,
        limit: int = 500,
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> list[Kline]:
        """Candles in Binance-compatible form, oldest first, including the
        candle that is still open:
        [open_time_ms, open, high, low, close, volume, close_time_ms]."""
        try:
            bar = HyperliquidKlineIntervals(interval)
        except ValueError:
            bar = HyperliquidKlineIntervals.from_kucoin(interval)
        interval_ms = bar.get_ms()
        end_ms = end_time if end_time is not None else int(time() * 1000)
        start_ms = (
            start_time if start_time is not None else end_ms - limit * interval_ms
        )
        klines: dict[int, Kline] = {}
        for row in self._candles(symbol, bar, start_ms, end_ms):
            open_time = int(row["t"])
            klines[open_time] = [
                open_time,
                float(row["o"]),
                float(row["h"]),
                float(row["l"]),
                float(row["c"]),
                float(row["v"]),
                open_time + interval_ms - 1,
            ]
        return [klines[key] for key in sorted(klines)][-limit:]

    # ------------------------------------------------------------------
    # Account
    # ------------------------------------------------------------------
    def verify_account(self) -> dict[str, Any]:
        """Fail closed unless the credentials are safe and supported.

        - The signing key must be an API wallet, not the main wallet's key.
        - That API wallet must be approved for this account.
        - The account must use unified mode: one USDC balance for the main
          and HIP-3 DEXs.
        """
        agent = self.exchange.wallet.address
        if agent.lower() == self.account.lower():
            raise NotImplementedError(
                "The Hyperliquid signing key belongs to the account address. "
                "Either the key is the main wallet's key (use an API wallet key "
                "from the Hyperliquid app) or the account address is the API "
                "wallet's address (use the main wallet address)"
            )
        role = self.call(self.info.user_role, agent)
        approved_for = str((role.get("data") or {}).get("user", ""))
        if role.get("role") != "agent" or approved_for.lower() != self.account.lower():
            raise NotImplementedError(
                "The Hyperliquid API wallet is not approved for this account"
            )
        mode = self.call(self.info.query_user_abstraction_state, self.account)
        if mode != "unifiedAccount":
            raise NotImplementedError(
                f"Hyperliquid account must use unified mode, found {mode!r}"
            )
        self._account_verified = True
        return {
            "agent": agent,
            "mode": mode,
            "valid_until": self.api_wallet_valid_until(),
        }

    def api_wallet_valid_until(self) -> int | None:
        """Expiry of the signing API wallet in milliseconds, or None when the
        account does not list it. Approvals expire (180 days at most); renew
        in the Hyperliquid app before then."""
        agent = self.exchange.wallet.address.lower()
        for row in self.call(self.info.extra_agents, self.account):
            if str(row.get("address", "")).lower() == agent:
                valid_until = row.get("validUntil")
                return int(valid_until) if valid_until else None
        return None

    def get_balance(self, currency: str) -> FuturesBalance:
        """Unified account balance. Available is the balance not held by
        orders or margin; equity adds open positions' unrealised PnL."""
        state = self.call(
            self.info.spot_user_state, self.account, weight=LIGHT_INFO_WEIGHT
        )
        row: dict[str, Any] = next(
            (b for b in state.get("balances") or [] if b.get("coin") == currency), {}
        )
        total = _to_float(row.get("total"))
        unrealised = sum(
            position.unrealised_pnl or 0 for position in self.list_positions(currency)
        )
        return FuturesBalance(
            currency=currency,
            available=total - _to_float(row.get("hold")),
            equity=total + unrealised,
        )

    def _positions(self, dex: str) -> list[FuturesPosition]:
        state = self.call(
            self.info.user_state, self.account, dex, weight=LIGHT_INFO_WEIGHT
        )
        positions = []
        for row in state.get("assetPositions") or []:
            item = row["position"]
            size = _to_float(item.get("szi"))
            if size == 0:
                continue
            leverage = item.get("leverage") or {}
            positions.append(
                FuturesPosition(
                    symbol=item["coin"],
                    side=Position.long if size > 0 else Position.short,
                    quantity=abs(size),
                    entry_price=_to_float(item.get("entryPx")),
                    mark_price=_to_float(item.get("positionValue")) / abs(size),
                    leverage=_to_float(leverage.get("value")) or None,
                    liquidation_price=_to_float(item.get("liquidationPx")) or None,
                    unrealised_pnl=_to_float(item.get("unrealizedPnl")),
                )
            )
        return positions

    def get_position(self, symbol: str) -> FuturesPosition | None:
        return next(
            (p for p in self._positions(dex_of(symbol)) if p.symbol == symbol), None
        )

    def list_positions(self, currency: str) -> list[FuturesPosition]:
        """Every open position on the configured DEXs that settle in
        `currency`. A DEX with another collateral is left out."""
        return [
            position
            for dex in self.perp_dexs
            if self.collateral_currency(dex) == currency
            for position in self._positions(dex)
        ]

    def set_futures_leverage(self, symbol: str, leverage: int) -> object:
        return self.act(self.exchange.update_leverage, leverage, symbol, False)

    # ------------------------------------------------------------------
    # Orders
    # ------------------------------------------------------------------
    @staticmethod
    def _cloid(client_oid: str | None) -> Cloid:
        """Hyperliquid needs 0x and 32 hex digits. A UUID fits once its
        dashes are removed."""
        if client_oid is None:
            return Cloid(f"0x{uuid4().hex}")
        value = client_oid.lower().removeprefix("0x").replace("-", "")
        if len(value) != 32 or any(c not in "0123456789abcdef" for c in value):
            raise ValueError(
                "Hyperliquid client order ids must be 16 bytes of hex, "
                f"got {client_oid!r}"
            )
        return Cloid(f"0x{value}")

    def _prepare(self, symbol: str, leverage: int, reduce_only: bool) -> None:
        if not self._account_verified:
            self.verify_account()
        if not reduce_only:
            self.set_futures_leverage(symbol, leverage)

    def _submit(
        self,
        *,
        symbol: str,
        side: OrderSide,
        size: float,
        leverage: int,
        limit_price: float,
        order_type: dict[str, Any],
        reduce_only: bool,
        client_oid: str | None,
    ) -> tuple[str | None, Cloid, float]:
        """Send one order. Returns the order id (None while Hyperliquid has
        not assigned one), the client id and the rounded size.

        Every local check runs before the account is touched, so a rejected
        order never leaves a changed leverage behind."""
        cloid = self._cloid(client_oid)
        price = self._limit_price(symbol, side, limit_price)
        rounded_size = self._format_size(symbol, size, price, reduce_only)
        self._prepare(symbol, leverage, reduce_only)
        statuses = self.act(
            self.exchange.order,
            symbol,
            side == OrderSide.buy,
            rounded_size,
            price,
            order_type,
            reduce_only=reduce_only,
            cloid=cloid,
        )
        if not statuses:
            raise RuntimeError(
                f"Order submission was not acknowledged for {symbol} (cloid {cloid})"
            )
        status = statuses[0]
        order_id = None
        if isinstance(status, dict):
            for key in ("resting", "filled"):
                if key in status:
                    order_id = str(status[key]["oid"])
        return order_id, cloid, rounded_size

    def _order_base(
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
        stop_price: float = 0,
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
                stop_price=stop_price,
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
            order_id=order.order_id,
            client_oid=client_oid,
            requested_qty=requested_qty,
            stop_price=stop_price,
            order_side=side.value.lower(),
            pair=symbol,
            qty=order.filled_size,
            price=order.avg_price,
            status=order.status,
            deal_type=DealType.base_order,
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
        for an immediate close leg. Post-only is Hyperliquid's ALO."""
        if post_only and time_in_force != TimeInForce.gtc:
            raise ValueError("post_only orders are good till cancelled")
        if time_in_force not in TIME_IN_FORCE:
            raise NotImplementedError(
                f"Hyperliquid has no {time_in_force.value} time in force"
            )
        tif = "Alo" if post_only else TIME_IN_FORCE[time_in_force]
        order_id, cloid, rounded_size = self._submit(
            symbol=symbol,
            side=side,
            size=size,
            leverage=leverage,
            limit_price=price,
            order_type={"limit": {"tif": tif}},
            reduce_only=reduce_only,
            client_oid=client_oid,
        )
        order = self.get_order(
            symbol, order_id=order_id, client_oid=None if order_id else str(cloid)
        )
        return self._order_base(
            order,
            order_id=order_id or str(cloid),
            client_oid=str(cloid),
            symbol=symbol,
            side=side,
            order_type="limit",
            time_in_force=time_in_force.value,
            requested_qty=size,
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
        """Reduce-only market exit: an IOC limit order capped 5% beyond the
        mid price, as Hyperliquid has no market order type."""
        mid = self.get_ticker_price(symbol)
        cap = mid * (
            1 + MARKET_SLIPPAGE if side == OrderSide.buy else 1 - MARKET_SLIPPAGE
        )
        order_id, cloid, rounded_size = self._submit(
            symbol=symbol,
            side=side,
            size=size,
            leverage=leverage,
            limit_price=cap,
            order_type={"limit": {"tif": "Ioc"}},
            reduce_only=True,
            client_oid=client_oid,
        )
        order = self.get_order(
            symbol, order_id=order_id, client_oid=None if order_id else str(cloid)
        )
        return self._order_base(
            order,
            order_id=order_id or str(cloid),
            client_oid=str(cloid),
            symbol=symbol,
            side=side,
            order_type="market",
            time_in_force="IOC",
            requested_qty=size,
        )

    def _submit_trigger(
        self,
        *,
        symbol: str,
        side: OrderSide,
        size: float,
        leverage: int,
        stop: StopDirection,
        stop_price: float,
        limit_price: float | None,
        client_oid: str | None,
    ) -> OrderBase:
        trigger = self._format_price(symbol, stop_price)
        order_id, cloid, _ = self._submit(
            symbol=symbol,
            side=side,
            size=size,
            leverage=leverage,
            # A market trigger still needs a price; Hyperliquid applies its
            # own 10% slippage cap when it fires.
            limit_price=limit_price if limit_price is not None else trigger,
            order_type={
                "trigger": {
                    "triggerPx": trigger,
                    "isMarket": limit_price is None,
                    "tpsl": "sl" if _stop_is_loss(side, stop) else "tp",
                }
            },
            reduce_only=True,
            client_oid=client_oid,
        )
        # Acknowledged, not filled. The consumer follows later fills through
        # get_order().
        return self._order_base(
            None,
            order_id=order_id or str(cloid),
            client_oid=str(cloid),
            symbol=symbol,
            side=side,
            order_type="limit" if limit_price is not None else "market",
            time_in_force="GTC",
            requested_qty=size,
            stop_price=stop_price,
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
        """Reduce-only trigger order that rests a limit order. Hyperliquid
        always triggers on the mark price, whatever `stop_price_type` says."""
        return self._submit_trigger(
            symbol=symbol,
            side=side,
            size=size,
            leverage=leverage,
            stop=stop,
            stop_price=stop_price,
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
        """Reduce-only trigger order that closes at market. Hyperliquid
        always triggers on the mark price, whatever `stop_price_type` says."""
        return self._submit_trigger(
            symbol=symbol,
            side=side,
            size=size,
            leverage=leverage,
            stop=stop,
            stop_price=stop_price,
            limit_price=None,
            client_oid=client_oid,
        )

    # ------------------------------------------------------------------
    # Order state
    # ------------------------------------------------------------------
    def get_order(
        self,
        symbol: str,
        order_id: str | None = None,
        client_oid: str | None = None,
    ) -> ExchangeOrder | None:
        """A normal or trigger order, or None when Hyperliquid does not know
        it. The fill size is origSz - sz. The average price comes from the
        order's fills, and is 0 when the visible fills do not cover that size.

        A trigger order that fired reports `triggered`. This client assumes
        its fills carry the same order id; confirm that on a live order
        before relying on it.
        """
        if order_id is None and client_oid is None:
            raise ValueError("order_id or client_oid is required")
        if order_id is not None:
            response = self.call(
                self.info.query_order_by_oid,
                self.account,
                int(order_id),
                weight=LIGHT_INFO_WEIGHT,
            )
        else:
            response = self.call(
                self.info.query_order_by_cloid,
                self.account,
                self._cloid(client_oid),
                weight=LIGHT_INFO_WEIGHT,
            )
        if response.get("status") != "order":
            return None
        envelope = response["order"]
        row = envelope["order"]
        status_name = str(envelope.get("status", ""))
        size = _to_float(row.get("origSz"))
        filled = max(size - _to_float(row.get("sz")), 0.0)
        status = OrderStatus.map_from_hyperliquid_status(status_name)
        oid = str(row["oid"])
        created_at = int(row.get("timestamp") or 0)
        avg_price = 0.0
        if filled > 0 or status_name == "triggered":
            filled, avg_price, _ = self._confirmed_fill(symbol, oid, filled, created_at)
        if status == OrderStatus.NEW and filled > 0:
            status = (
                OrderStatus.FILLED if filled >= size else OrderStatus.PARTIALLY_FILLED
            )
        order_type_name = str(row.get("orderType", ""))
        return ExchangeOrder(
            order_id=oid,
            client_oid=row.get("cloid") or None,
            symbol=row["coin"],
            side=_side(row["side"]),
            order_type="market" if "Market" in order_type_name else "limit",
            status=status,
            size=size,
            filled_size=filled,
            avg_price=avg_price,
            price=_to_float(row.get("limitPx")),
            reduce_only=bool(row.get("reduceOnly")),
            time_in_force={"Ioc": "IOC"}.get(str(row.get("tif")), "GTC"),
            is_conditional=bool(row.get("isTrigger")),
            trigger_price=_to_float(row.get("triggerPx")),
            created_at=created_at,
            updated_at=int(envelope.get("statusTimestamp") or 0),
        )

    def _fill_rows(self, start_at: int | None) -> list[dict[str, Any]]:
        """Raw account fills. With `start_at`, every fill from that time on,
        paged forward (Hyperliquid keeps the newest 10000); without it, the
        newest 2000."""
        if start_at is None:
            return self.call(self.info.user_fills, self.account, weight=FILLS_WEIGHT)
        rows: list[dict[str, Any]] = []
        page_start = start_at
        for _ in range(MAX_PAGES):
            page = self.call(
                self.info.user_fills_by_time,
                self.account,
                page_start,
                weight=FILLS_WEIGHT,
            )
            rows.extend(page)
            if len(page) < FILLS_PAGE_SIZE:
                break
            last_time = max(int(row.get("time") or 0) for row in page)
            if last_time <= page_start:
                break
            # The next page starts at the last time seen, so fills that share
            # that millisecond are read again; the trade id removes them.
            page_start = last_time
        return rows

    def list_fills(
        self, symbol: str, order_id: str, start_at: int | None = None
    ) -> list[Fill]:
        """Fills of one order. Pass the order's creation time as `start_at`
        to read its fills by time instead of from the newest 2000 only."""
        fills: dict[str, Fill] = {}
        for row in self._fill_rows(start_at):
            if str(row.get("oid")) != str(order_id) or row.get("coin") != symbol:
                continue
            fills[str(row["tid"])] = Fill(
                order_id=str(order_id),
                trade_id=str(row["tid"]),
                symbol=row["coin"],
                side=_side(row["side"]),
                size=_to_float(row.get("sz")),
                price=_to_float(row.get("px")),
                fee=_to_float(row.get("fee")),
                time=int(row.get("time") or 0),
            )
        return list(fills.values())

    def _confirmed_fill(
        self, symbol: str, order_id: str, filled: float, created_at: int
    ) -> tuple[float, float, int]:
        """(quantity, weighted price, last fill time) of one order.

        `filled` is the size that the order status reports. The price and
        time are confirmed only when the visible fills cover that size. If
        older fills are no longer available, the status size is kept and the
        price and time are 0: a partial sum would give a wrong average.
        """
        fills = self.list_fills(symbol, order_id, start_at=created_at)
        quantity = sum(fill.size for fill in fills)
        notional = sum(fill.size * fill.price for fill in fills)
        if quantity <= 0 or notional <= 0 or quantity < filled - FILL_SIZE_TOLERANCE:
            return filled, 0.0, 0
        return quantity, notional / quantity, max(fill.time for fill in fills)

    def get_order_execution(
        self, order_id: str, symbol: str
    ) -> tuple[float, float, int]:
        """Confirmed cumulative fill: (contracts, weighted price, last time ms).
        Price and time are 0 when the fills do not cover the filled size that
        the order status reports."""
        order = self.get_order(symbol, order_id=order_id)
        if order is None:
            return 0.0, 0, 0
        return self._confirmed_fill(
            symbol, order.order_id, order.filled_size, order.created_at
        )

    def _open_orders(self, symbol: str) -> list[dict[str, Any]]:
        rows = self.call(self.info.frontend_open_orders, self.account, dex_of(symbol))
        return [row for row in rows if row.get("coin") == symbol]

    def list_protective_orders(self, symbol: str) -> list[ProtectiveOrder]:
        orders = []
        for row in self._open_orders(symbol):
            if not row.get("isTrigger") or not row.get("reduceOnly"):
                continue
            order_type_name = str(row.get("orderType", ""))
            is_loss = order_type_name.startswith("Stop")
            side = _side(row["side"])
            orders.append(
                ProtectiveOrder(
                    order_id=str(row["oid"]),
                    client_oid=row.get("cloid") or None,
                    symbol=row["coin"],
                    side=side,
                    size=_to_float(row.get("sz")),
                    trigger_price=_to_float(row.get("triggerPx")),
                    trigger_direction=(
                        StopDirection.down
                        if (side == OrderSide.sell) == is_loss
                        else StopDirection.up
                    ),
                    limit_price=(
                        None
                        if "Market" in order_type_name
                        else _to_float(row.get("limitPx"))
                    ),
                    created_at=int(row.get("timestamp") or 0),
                )
            )
        return orders

    # ------------------------------------------------------------------
    # Cancellation
    # ------------------------------------------------------------------
    def cancel_order(self, symbol: str, order_id: str) -> None:
        self.act(self.exchange.cancel, symbol, int(order_id))

    def _cancel_many(self, symbol: str, order_ids: list[str]) -> None:
        if not order_ids:
            return
        self.act(
            self.exchange.bulk_cancel,
            [{"coin": symbol, "oid": int(order_id)} for order_id in order_ids],
            batch_length=len(order_ids),
        )

    def cancel_all_futures_orders(self, symbol: str) -> list[str]:
        """Cancel every resting normal order. Trigger orders are not touched;
        use cancel_protective_orders for those."""
        order_ids = [
            str(row["oid"])
            for row in self._open_orders(symbol)
            if not row.get("isTrigger")
        ]
        self._cancel_many(symbol, order_ids)
        return order_ids

    def cancel_protective_orders(self, symbol: str, order_ids: list[str]) -> None:
        self._cancel_many(symbol, order_ids)
        if order_ids:
            logging.info(
                "Cancelled %d Hyperliquid trigger orders on %s", len(order_ids), symbol
            )
