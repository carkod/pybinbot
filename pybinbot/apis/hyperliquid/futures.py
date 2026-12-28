"""Hyperliquid perpetuals account and trading. Implements the
FuturesExchange interface.

HyperliquidFutures adds account reads (balance, positions, orders, fills) and
trading to the market data of HyperliquidFuturesPublic. Reads need the main
account address; actions are signed by an API wallet key.

Hyperliquid trading rules, and how this class handles them:
- Leverage is set per coin with a separate signed action. Margin is isolated.
- Stop loss and take profit orders always trigger on the mark price.
- There is no market order: a market exit is an IOC limit order with a 5%
  price cap, as in the official SDK.
- A limit price rounds toward the caller's side: a buy down, a sell up.
- Client order ids are 16-byte hex strings (0x + 32 hex digits).
- There is no FOK time in force.
"""

import logging
from math import isclose
from time import time
from typing import Any
from uuid import uuid4

from hyperliquid.utils.types import Cloid

from pybinbot.apis.hyperliquid.exceptions import (
    HyperliquidAccountErrors,
    HyperliquidErrors,
    HyperliquidOrderRejected,
    is_order_rejection,
)
from pybinbot.apis.hyperliquid.futures_public import (
    MAX_PAGES,
    SPEC_TTL_SECONDS,
    HyperliquidFuturesPublic,
)
from pybinbot.apis.hyperliquid.helpers import dex_of, side_from_code
from pybinbot.apis.hyperliquid.rest import LIGHT_INFO_WEIGHT
from pybinbot.models.futures_exchange import (
    ExchangeOrder,
    Fill,
    FuturesBalance,
    FuturesPosition,
    ProtectiveOrder,
)
from pybinbot.models.order import OrderBase
from pybinbot.shared.enums import (
    DealType,
    OrderSide,
    OrderStatus,
    Position,
    StopDirection,
    TimeInForce,
    TriggerPriceType,
)
from pybinbot.shared.maths import stop_is_loss, to_float

MARKET_SLIPPAGE = 0.05
FILLS_WEIGHT = 120  # userFills adds 1 per 20 fills, up to 2000 fills
FILLS_PAGE_SIZE = 2000
FILLS_RETAINED = 10000  # userFillsByTime serves only the newest 10000 fills
FILL_SIZE_TOLERANCE = 1e-9
TIME_IN_FORCE = {TimeInForce.gtc: "Gtc", TimeInForce.ioc: "Ioc"}


class HyperliquidFutures(HyperliquidFuturesPublic):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._account_verified = False
        self._fees: tuple[float, dict[str, Any]] | None = None

    # ------------------------------------------------------------------
    # Account
    # ------------------------------------------------------------------
    def verify_account(self) -> dict[str, Any]:
        """Fail closed unless the credentials are safe and supported.
        Raises HyperliquidAccountErrors; retrying does not help.

        - The signing key must be an API wallet, not the main wallet's key.
        - That API wallet must be approved for this account.
        - The account must use unified mode: one USDC balance for the main
          and HIP-3 DEXs.
        """
        agent = self.exchange.wallet.address
        if agent.lower() == self.account.lower():
            raise HyperliquidAccountErrors(
                "The Hyperliquid signing key belongs to the account address. "
                "Either the key is the main wallet's key (use an API wallet key "
                "from the Hyperliquid app) or the account address is the API "
                "wallet's address (use the main wallet address)"
            )
        role = self.call(self.info.user_role, agent)
        approved_for = str((role.get("data") or {}).get("user", ""))
        if role.get("role") != "agent" or approved_for.lower() != self.account.lower():
            raise HyperliquidAccountErrors(
                "The Hyperliquid API wallet is not approved for this account"
            )
        mode = self.call(self.info.query_user_abstraction_state, self.account)
        if mode != "unifiedAccount":
            raise HyperliquidAccountErrors(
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
        total = to_float(row.get("total"))
        unrealised = sum(
            position.unrealised_pnl or 0 for position in self.list_positions(currency)
        )
        return FuturesBalance(
            currency=currency,
            available=total - to_float(row.get("hold")),
            equity=total + unrealised,
        )

    def _positions(self, dex: str) -> list[FuturesPosition]:
        state = self.call(
            self.info.user_state, self.account, dex, weight=LIGHT_INFO_WEIGHT
        )
        positions = []
        for row in state.get("assetPositions") or []:
            item = row["position"]
            size = to_float(item.get("szi"))
            if size == 0:
                continue
            leverage = item.get("leverage") or {}
            positions.append(
                FuturesPosition(
                    symbol=item["coin"],
                    side=Position.long if size > 0 else Position.short,
                    quantity=abs(size),
                    entry_price=to_float(item.get("entryPx")),
                    mark_price=to_float(item.get("positionValue")) / abs(size),
                    leverage=to_float(leverage.get("value")) or None,
                    liquidation_price=to_float(item.get("liquidationPx")) or None,
                    unrealised_pnl=to_float(item.get("unrealizedPnl")),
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

    def _user_fees(self) -> dict[str, Any]:
        """The account's fee tier, cached like contract metadata so that a
        rate for every symbol costs one request."""
        if self._fees is None or time() - self._fees[0] >= SPEC_TTL_SECONDS:
            self._fees = (time(), self.call(self.info.user_fees, self.account))
        return self._fees[1]

    def get_taker_fee_rate(self, symbol: str) -> float:
        """The taker fee this account pays on `symbol`, as a ratio of notional.

        It is the account's tier rate (which includes any staking discount)
        less the referral discount. A HIP-3 market scales it by the deployer
        fee scale and growth mode of the asset. The aligned-quote discount is
        not applied, so for such a market the rate is slightly high.
        """
        fees = self._user_fees()
        rate = to_float(fees.get("userCrossRate")) * (
            1 - to_float(fees.get("activeReferralDiscount"))
        )
        if not dex_of(symbol):
            return rate
        asset = self._asset(symbol)
        scale = to_float(asset.get("deployerFeeScale"))
        rate *= scale + 1 if scale < 1 else scale * 2
        return rate * 0.1 if asset.get("growthMode") == "enabled" else rate

    def get_position_realised_pnl(self, symbol: str, opened_at: int) -> float:
        """Result of the fills of the first position on `symbol` opened at or
        after `opened_at`: closed price P&L less fill fees. Negative is a cost.
        Funding is not included, unlike KuCoin's `realised_pnl`.

        `opened_at` (ms) must be at or before the position's first fill. The
        fills are followed from a flat position until it is flat or reverses,
        so a later position is not counted. A reversing fill adds only the
        closing part of its fee.

        Raises ValueError when the fills cannot show the whole position: none
        are found, older ones may no longer be served, or their starting
        positions do not follow from a flat position. Unknown is never 0.
        """
        rows = self._fill_rows(opened_at)
        if len({row.get("tid") for row in rows}) >= FILLS_RETAINED:
            raise ValueError(f"Hyperliquid may have dropped fills since {opened_at}")
        pending = sorted(
            self._order_fills(rows, symbol, None), key=lambda fill: fill.time
        )
        if not pending:
            raise ValueError(f"Hyperliquid has no fills of {symbol} since {opened_at}")

        total = 0.0
        position = 0.0
        while pending:
            # Fills of one millisecond are in no set order: take the one that
            # starts where the previous one ended.
            fill = min(
                (item for item in pending if item.time == pending[0].time),
                key=lambda item: abs((item.start_position or 0) - position),
            )
            pending.remove(fill)
            if fill.start_position is None or fill.closed_pnl is None:
                raise ValueError(
                    f"Hyperliquid sent no startPosition or closedPnl for fill "
                    f"{fill.trade_id}"
                )
            if not isclose(fill.start_position, position, abs_tol=FILL_SIZE_TOLERANCE):
                raise ValueError(
                    f"Hyperliquid fills of {symbol} since {opened_at} do not cover "
                    "the position from its opening"
                )
            signed = fill.size if fill.side == OrderSide.buy else -fill.size
            end = fill.start_position + signed
            flat = isclose(end, 0, abs_tol=FILL_SIZE_TOLERANCE)
            if position and not flat and (end > 0) != (position > 0):
                return total + fill.closed_pnl - fill.fee * abs(position) / fill.size
            total += fill.closed_pnl - fill.fee
            if flat:
                break
            position = end
        return total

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
        try:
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
        except HyperliquidErrors as exc:
            if is_order_rejection(exc):
                raise HyperliquidOrderRejected(
                    exc.message, exc.endpoint, exc.status_code, refused=exc.refused
                ) from exc
            raise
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
                    "tpsl": "sl" if stop_is_loss(side, stop) else "tp",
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
        envelope = self._order_status(order_id, client_oid)
        if envelope is None:
            return None
        row = envelope["order"]
        status_name = str(envelope.get("status", ""))
        size, filled = self._status_fill(row)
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
            side=side_from_code(row["side"]),
            order_type="market" if "Market" in order_type_name else "limit",
            status=status,
            size=size,
            filled_size=filled,
            avg_price=avg_price,
            price=to_float(row.get("limitPx")),
            reduce_only=bool(row.get("reduceOnly")),
            time_in_force={"Ioc": "IOC"}.get(str(row.get("tif")), "GTC"),
            is_conditional=bool(row.get("isTrigger")),
            trigger_price=to_float(row.get("triggerPx")),
            created_at=created_at,
            updated_at=int(envelope.get("statusTimestamp") or 0),
            exchange_status=status_name,
            is_active=status_name == "open",
            triggered=(status_name == "triggered") if row.get("isTrigger") else None,
            cancel_requested=status == OrderStatus.CANCELED,
            closed_at=(
                int(envelope.get("statusTimestamp") or 0) or None
                if status_name not in ("open", "triggered")
                else None
            ),
        )

    def _order_status(
        self, order_id: str | None, client_oid: str | None
    ) -> dict[str, Any] | None:
        """The raw order status ({"order": {...}, "status": ...}), or None
        when Hyperliquid does not know the order."""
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
        return response["order"]

    @staticmethod
    def _status_fill(row: dict[str, Any]) -> tuple[float, float]:
        """(order size, filled size) from an order status row. Hyperliquid
        reports the remaining size, so the fill is origSz - sz."""
        size = to_float(row.get("origSz"))
        return size, max(size - to_float(row.get("sz")), 0.0)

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
        self,
        symbol: str,
        order_id: str | None = None,
        *,
        start_at: int | None = None,
        end_at: int | None = None,
    ) -> list[Fill]:
        """Fills of one order, or of the symbol in a time window (ms). Pass
        `start_at` (for an order, its creation time) to read fills by time
        instead of from the newest 2000 only."""
        return [
            fill
            for fill in self._order_fills(self._fill_rows(start_at), symbol, order_id)
            if end_at is None or fill.time <= end_at
        ]

    @staticmethod
    def _order_fills(
        rows: list[dict[str, Any]], symbol: str, order_id: str | None
    ) -> list[Fill]:
        """The fills of one order (or every fill of the symbol when
        `order_id` is None) among raw account fills, once per trade."""
        fills: dict[str, Fill] = {}
        for row in rows:
            if row.get("coin") != symbol:
                continue
            if order_id is not None and str(row.get("oid")) != str(order_id):
                continue
            if row.get("tid") is None or row.get("oid") is None or not row.get("side"):
                raise ValueError(f"Hyperliquid sent an incomplete fill: {row!r}")
            fills[str(row["tid"])] = Fill(
                order_id=str(row["oid"]),
                trade_id=str(row["tid"]),
                symbol=row["coin"],
                side=side_from_code(row["side"]),
                size=to_float(row.get("sz")),
                price=to_float(row.get("px")),
                fee=to_float(row.get("fee")),
                closed_pnl=None
                if row.get("closedPnl") is None
                else to_float(row["closedPnl"]),
                start_position=None
                if row.get("startPosition") is None
                else to_float(row["startPosition"]),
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
        the order status reports.

        Order status and fills have different retention, so an order that
        the status endpoint no longer knows can still have fills. Then the
        newest fills are the only evidence. They are complete only when they
        are the account's whole fill history (fewer than 2000 rows); from a
        full window, older fills may be missing, so the quantity is kept and
        the price and time are 0.
        """
        envelope = self._order_status(order_id, None)
        if envelope is None:
            rows = self._fill_rows(None)
            fills = self._order_fills(rows, symbol, order_id)
            quantity = sum(fill.size for fill in fills)
            notional = sum(fill.size * fill.price for fill in fills)
            if quantity <= 0 or notional <= 0:
                return 0.0, 0, 0
            if len(rows) >= FILLS_PAGE_SIZE:
                return quantity, 0, 0
            return quantity, notional / quantity, max(fill.time for fill in fills)
        # One status read and one fill read; get_order would read the fills
        # a second time.
        row = envelope["order"]
        _, filled = self._status_fill(row)
        return self._confirmed_fill(
            symbol, str(row["oid"]), filled, int(row.get("timestamp") or 0)
        )

    def _open_orders(self, symbol: str) -> list[dict[str, Any]]:
        rows = self.call(self.info.frontend_open_orders, self.account, dex_of(symbol))
        return [row for row in rows if row.get("coin") == symbol]

    def list_protective_orders(self, symbol: str) -> list[ProtectiveOrder]:
        orders = []
        for row in self._open_orders(symbol):
            if not row.get("isTrigger"):
                continue
            order_type_name = str(row.get("orderType", ""))
            is_loss = order_type_name.startswith("Stop")
            side = side_from_code(row["side"])
            orders.append(
                ProtectiveOrder(
                    order_id=str(row["oid"]),
                    client_oid=row.get("cloid") or None,
                    symbol=row["coin"],
                    side=side,
                    size=to_float(row.get("sz")),
                    trigger_price=to_float(row.get("triggerPx")),
                    trigger_direction=(
                        StopDirection.down
                        if (side == OrderSide.sell) == is_loss
                        else StopDirection.up
                    ),
                    limit_price=(
                        None
                        if "Market" in order_type_name
                        else to_float(row.get("limitPx"))
                    ),
                    reduce_only=bool(row.get("reduceOnly")),
                    created_at=int(row.get("timestamp") or 0),
                )
            )
        return orders

    # ------------------------------------------------------------------
    # Cancellation
    # ------------------------------------------------------------------
    def cancel_order(self, symbol: str, order_id: str) -> bool:
        """True when Hyperliquid acknowledged it. A refused cancel raises."""
        statuses = self.act(self.exchange.cancel, symbol, int(order_id))
        return statuses[:1] == ["success"]

    def _cancel_many(self, symbol: str, order_ids: list[str]) -> list[str]:
        """The ids Hyperliquid acknowledged; statuses come back in order."""
        if not order_ids:
            return []
        statuses = self.act(
            self.exchange.bulk_cancel,
            [{"coin": symbol, "oid": int(order_id)} for order_id in order_ids],
            batch_length=len(order_ids),
        )
        return [
            order_id
            for order_id, status in zip(order_ids, statuses)
            if status == "success"
        ]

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

    def cancel_protective_orders(self, symbol: str, order_ids: list[str]) -> list[str]:
        acknowledged = self._cancel_many(symbol, order_ids)
        if order_ids:
            logging.info(
                "Cancelled %d Hyperliquid trigger orders on %s",
                len(acknowledged),
                symbol,
            )
        return acknowledged
