"""Hyperliquid perpetuals market data and contract rules. No credentials.

Symbol ingestion, charts and binquant use this class: it needs no account
address and no key. HyperliquidFutures adds the account and trading.

`symbol` is always the Hyperliquid coin name: BTC, kPEPE on the main DEX, or
xyz:TSLA on the xyz HIP-3 DEX. Binbot reads it from `symbol_exchange`; this
client never composes it.

Hyperliquid market rules, and how this class handles them:
- Sizes are in coin units (szDecimals), so the multiplier is 1. A k-prefixed
  coin such as kPEPE counts 1000 tokens as one unit.
- Prices allow 5 significant figures and at most 6 - szDecimals decimals, so
  the price step depends on the price (tick_size_at_price).
- The smallest order is worth 10 units of the DEX collateral (USDC).
- Each perp DEX settles in its own collateral token.
- Candles carry no quote turnover; only the newest 5000 are kept.
- There is no open interest history.
"""

from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from time import time
from typing import Any

from pybinbot.apis.hyperliquid.helpers import dex_of
from pybinbot.apis.hyperliquid.rest import (
    INFO_WEIGHT,
    LIGHT_INFO_WEIGHT,
    HyperliquidRest,
)
from pybinbot.models.derivatives import (
    FundingRateHistoryPoint,
    OpenInterestHistoryPoint,
)
from pybinbot.models.futures_exchange import ContractSpec, OrderBookSnapshot
from pybinbot.shared.enums import ExchangeId, HyperliquidKlineIntervals, OrderSide
from pybinbot.shared.maths import decimal_places, tick_size_at_price, to_float

Kline = list[int | float]

PRICE_SIGNIFICANT_FIGURES = 5
PERP_MAX_DECIMALS = 6
MIN_ORDER_VALUE = 10.0
SPEC_TTL_SECONDS = 3600
FUNDING_PAGE_SIZE = 500
MAX_PAGES = 20
CANDLE_ITEMS_PER_WEIGHT = 60


class HyperliquidFuturesPublic(HyperliquidRest):
    exchange_id = ExchangeId.HYPERLIQUID

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._metas: dict[str, tuple[float, dict[str, Any]]] = {}
        self._token_names: dict[int, str] | None = None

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
        return self._contract_rules(symbol)

    def _contract_rules(self, symbol: str) -> ContractSpec:
        """The market's public rules. Order formatting reads these, so that it
        never waits on account data."""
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
        spec = self._contract_rules(symbol)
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
        spec = self._contract_rules(symbol)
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
        price = to_float(mids.get(symbol))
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
        price = to_float(context.get("markPx"))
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

    def get_ui_klines(
        self,
        symbol: str,
        interval: HyperliquidKlineIntervals | str,
        limit: int | None = None,
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> list[Kline]:
        """Candles in Binance-compatible form, oldest first, including the
        candle that is still open:
        [open_time_ms, open, high, low, close, volume, close_time_ms]."""
        limit = 500 if limit is None else limit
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
