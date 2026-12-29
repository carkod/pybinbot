import asyncio
import logging
from typing import Any
from uuid import UUID
from aiohttp import ClientSession
from requests import Session
from pybinbot import (
    AutotradeSettingsSchema,
    BinanceApi,
    BotBase,
    BotResponse,
    BotUpdate,
    BotModel,
    BulkDeleteRequest,
    ExchangeId,
    ErrorsRequestBody,
    GainersLosersSeriesResponse,
    GainersLosersSnapshot,
    GridCalculation,
    GridDeploymentRequest,
    GridLadderRecord,
    MarketBreadthSeries,
    MarketBreadthSeriesResponse,
    SignalCreate,
    SignalModel,
    SignalResponse,
    Status,
    SymbolModel,
    aio_response_handler,
    handle_binbot_errors,
)
from datetime import datetime, timezone
from dateutil.parser import parse
from pybinbot.models.cvd import CvdSymbolResponse
from pybinbot.models.fastest_movers import FastestMoversResponse, FastestMoversSnapshot
from pybinbot.models.bot import BotListResponse
from pybinbot.models.signals import SignalListRecord, SignalListResponse
from pybinbot.apis.binbot.exceptions import BinbotErrors
from kucoin_universal_sdk.generate.futures.positions.model_get_position_details_resp import (
    GetPositionDetailsResp,
)
from kucoin_universal_sdk.generate.futures.positions.model_get_position_list_data import (
    GetPositionListData,
)

logger = logging.getLogger(__name__)


class BinbotApi:
    """
    Process level caching
    """

    token: str | None = None
    expiry_date: str | None = None

    def __init__(
        self, base_url: str, service_email: str, service_password: str
    ) -> None:
        """
        API endpoints on this project itself
        includes Binance Api
        """
        # Service credentials from environment
        self.service_email = service_email
        self.service_password = service_password
        self.token: str | None = None
        self.expiry_date: str | None = None

        # Background tasks for fire-and-forget POSTs (e.g. signal records).
        # Holding strong references prevents asyncio.create_task results from
        # being garbage-collected before the HTTP round-trip completes.
        self._background_tasks: set[asyncio.Task] = set()

        if not all([self.service_email, self.service_password]):
            raise EnvironmentError("SERVICE_EMAIL and SERVICE_PASSWORD must be set")

        if not base_url:
            raise ValueError("Base URL must be provided for BinbotApi")

        bb_base_url = base_url

        self.bb_login = f"{bb_base_url}/user/login"

        self.bb_symbols_raw = f"{bb_base_url}/account/symbols"
        self.bb_gainers_losers = f"{bb_base_url}/account/gainers-losers"
        self.bb_market_domination = f"{bb_base_url}/charts/market-domination"
        self.bb_top_gainers = f"{bb_base_url}/charts/top-gainers"
        self.bb_top_losers = f"{bb_base_url}/charts/top-losers"
        self.bb_timeseries_url = f"{bb_base_url}/charts/timeseries"
        self.bb_market_breadth_url = f"{bb_base_url}/charts/market-breadth"
        self.bb_cvd_symbol_url = f"{bb_base_url}/charts/cvd-symbol"
        self.bb_futures_position_url = f"{bb_base_url}/order/kucoin/futures/position"
        self.bb_futures_positions_url = f"{bb_base_url}/order/kucoin/futures/positions"
        self.bb_gainers_losers_series_url = (
            f"{bb_base_url}/charts/gainers-losers-series"
        )
        self.bb_fastest_movers_url = f"{bb_base_url}/charts/fastest_movers"
        self.bb_signals_url = f"{bb_base_url}/signals"
        self.bb_grid_ladders_url = f"{bb_base_url}/grid-ladders"
        self.bb_grid_ladder_calculate_url = f"{bb_base_url}/grid-ladders/calculate"
        self.bb_active_grid_ladders_url = f"{bb_base_url}/grid-ladders/active"

        # Trade operations
        self.bb_buy_order_url = f"{bb_base_url}/order/buy"
        self.bb_tp_buy_order_url = f"{bb_base_url}/order/buy/take-profit"
        self.bb_buy_market_order_url = f"{bb_base_url}/order/buy/market"
        self.bb_sell_order_url = f"{bb_base_url}/order/sell"
        self.bb_tp_sell_order_url = f"{bb_base_url}/order/sell/take-profit"
        self.bb_sell_market_order_url = f"{bb_base_url}/order/sell/market"
        self.bb_opened_orders_url = f"{bb_base_url}/order/open"
        self.bb_close_order_url = f"{bb_base_url}/order/close"
        self.bb_stop_buy_order_url = f"{bb_base_url}/order/buy/stop-limit"
        self.bb_stop_sell_order_url = f"{bb_base_url}/order/sell/stop-limit"
        self.bb_submit_errors = f"{bb_base_url}/bot/errors"
        self.bb_liquidation_url = f"{bb_base_url}/account/one-click-liquidation"

        # balances
        self.bb_balance_url = f"{bb_base_url}/account/balance"
        self.bb_balance_series_url = f"{bb_base_url}/account/balance/series"
        self.bb_kucoin_balance_url = f"{bb_base_url}/account/kucoin-balance"

        # research
        self.bb_autotrade_settings_url = f"{bb_base_url}/autotrade-settings/bots"
        self.bb_blacklist_url = f"{bb_base_url}/research/blacklist"
        self.bb_symbols = f"{bb_base_url}/symbols"
        self.bb_one_symbol_url = f"{bb_base_url}/symbol"

        # bots
        self.bb_bot_url = f"{bb_base_url}/bot"
        self.bb_activate_bot_url = f"{bb_base_url}/bot/activate"
        self.bb_active_pairs = f"{bb_base_url}/bot/active-pairs"
        self.bb_deactivate_bot_url = f"{bb_base_url}/bot/deactivate"

        # paper trading bots: simulated fills, same bot model as live bots
        self.bb_paper_trading_url = f"{bb_base_url}/paper-trading"
        self.bb_activate_paper_bot_url = f"{bb_base_url}/paper-trading/activate"
        self.bb_paper_active_pairs = f"{bb_base_url}/paper-trading/active-pairs"
        self.bb_deactivate_paper_bot_url = f"{bb_base_url}/paper-trading/deactivate"
        self.bb_paper_autotrade_settings_url = (
            f"{bb_base_url}/autotrade-settings/paper-trading"
        )

        # service account login
        if not self.token:
            self._login_service_account()

    def _login_service_account(self):
        """
        Logs in using service credentials and stores JWT for future requests.
        it has to be a separate session and request,
        because we still don't have the
        """
        form_data = {
            "username": self.service_email,
            "password": self.service_password,
        }
        content = self.request(
            url=self.bb_login, method="POST", authenticate=False, data=form_data
        )
        if content["error"] > 0:
            raise RuntimeError(
                f"Service login failed: {content['error']} {content['message']}"
            )
        else:
            self.token = content["data"]["access_token"]
            self.expiry_date = content["data"]["expires_in"]

    def _auth_headers(self):
        """
        Returns headers with Bearer token. Refresh token if expired.
        """
        if self.expiry_date:
            date = parse(self.expiry_date)
            is_expired = datetime.now(timezone.utc) >= date
        else:
            is_expired = False

        if self.token is None or is_expired:
            self._login_service_account()

        return {"Authorization": f"Bearer {self.token}"}

    def request(
        self,
        url,
        method="GET",
        session: Session = Session(),
        authenticate=True,
        **kwargs,
    ) -> dict[Any, Any]:
        if authenticate:
            headers = self._auth_headers()
        else:
            headers = None
        res = session.request(url=url, method=method, headers=headers, **kwargs)
        data = handle_binbot_errors(res)
        return data

    async def fetch(
        self, url, method="GET", authenticate=True, **kwargs
    ) -> dict[Any, Any]:
        """
        Async HTTP client/server for asyncio
        that replaces requests library
        """
        if authenticate:
            headers = self._auth_headers()
        else:
            headers = None
        async with ClientSession() as session:
            async with session.request(
                method=method, url=url, headers=headers, **kwargs
            ) as response:
                data = await aio_response_handler(response)
                return data

    @staticmethod
    def _symbol_model(data: dict) -> SymbolModel:
        payload = dict(data)
        if "id" not in payload and "symbol" in payload:
            payload["id"] = payload["symbol"]
        return SymbolModel.model_validate(payload)

    @classmethod
    def _symbol_models(cls, data: list[dict] | None) -> list[SymbolModel]:
        return [cls._symbol_model(item) for item in (data or [])]

    def get_symbols(self, active: bool | None = None) -> list[SymbolModel]:
        """Read registered symbols.

        ``active=True`` returns only symbols that can take new trades: active
        and out of cooldown. ``None`` returns every registered symbol.
        """
        params = {"active": str(active).lower()} if active is not None else None
        response = self.request(url=self.bb_symbols, params=params)
        return self._symbol_models(response["data"])

    def get_single_symbol(self, symbol: str) -> SymbolModel:
        response = self.request(url=f"{self.bb_one_symbol_url}/{symbol}")
        return self._symbol_model(response["data"])

    @staticmethod
    def _bot_model(data: dict | None) -> BotModel | None:
        if data is None:
            return None
        return BotModel.model_validate(data)

    @classmethod
    def _bot_models(cls, data: list[dict] | None) -> list[BotModel]:
        return [
            bot
            for bot in (cls._bot_model(item) for item in (data or []))
            if bot is not None
        ]

    def edit_symbol(
        self,
        symbol: str,
        exchange_id: ExchangeId | str,
        *,
        created_at: int | None = None,
        updated_at: int | None = None,
        active: bool | None = None,
        blacklist_reason: str | None = None,
        description: str | None = None,
        quote_asset: str | None = None,
        base_asset: str | None = None,
        cooldown: int | None = None,
        cooldown_start_ts: int | None = None,
        futures_leverage: int | None = None,
        is_margin_trading_allowed: bool | None = None,
        price_precision: int | None = None,
        qty_precision: int | None = None,
        min_notional: float | None = None,
        multiplier: float | None = None,
    ) -> SymbolModel:
        """
        PUT /symbol — update a symbol row.

        Only explicitly passed SymbolModel fields are sent in the payload.
        """
        payload = SymbolModel.to_update_payload(
            id=symbol,
            created_at=created_at,
            updated_at=updated_at,
            active=active,
            blacklist_reason=blacklist_reason,
            description=description,
            quote_asset=quote_asset,
            base_asset=base_asset,
            cooldown=cooldown,
            cooldown_start_ts=cooldown_start_ts,
            futures_leverage=futures_leverage,
            exchange_id=exchange_id,
            is_margin_trading_allowed=is_margin_trading_allowed,
            price_precision=price_precision,
            qty_precision=qty_precision,
            min_notional=min_notional,
            multiplier=multiplier,
        )
        payload["symbol"] = payload.pop("id")
        response = self.request(
            url=self.bb_one_symbol_url,
            method="PUT",
            json=payload,
        )
        response_data = {**payload, **response["data"]}
        return self._symbol_model(response_data)

    def get_bot_by_symbol(self, symbol: str) -> BotModel | None:
        response = self.request(url=f"{self.bb_bot_url}/symbol/{symbol}")
        return self._bot_model(response["data"])

    def get_bot(self, bot_id: str) -> BotModel:
        response = self.request(url=f"{self.bb_bot_url}/{bot_id}")
        return BotModel.model_validate(response["data"])

    def get_bots(
        self,
        *,
        status: Status | None = None,
        include_closed: bool = False,
        start_date: int | None = None,
        end_date: int | None = None,
        bot_name: str | None = None,
        page_size: int = 200,
    ) -> list[BotModel]:
        """Return all matching live bots (GET /bot), paging through the API
        and deduplicating UUIDs."""
        return self._list_bots(
            self.bb_bot_url,
            status=status,
            include_closed=include_closed,
            start_date=start_date,
            end_date=end_date,
            bot_name=bot_name,
            page_size=page_size,
        )

    def get_paper_bots(
        self,
        *,
        status: Status | None = None,
        include_closed: bool = False,
        start_date: int | None = None,
        end_date: int | None = None,
        bot_name: str | None = None,
        page_size: int = 200,
    ) -> list[BotModel]:
        """Return all matching paper trading bots (GET /paper-trading), with
        the same filters and paging as get_bots."""
        return self._list_bots(
            self.bb_paper_trading_url,
            status=status,
            include_closed=include_closed,
            start_date=start_date,
            end_date=end_date,
            bot_name=bot_name,
            page_size=page_size,
        )

    def _list_bots(
        self,
        url: str,
        *,
        status: Status | None,
        include_closed: bool,
        start_date: int | None,
        end_date: int | None,
        bot_name: str | None,
        page_size: int,
    ) -> list[BotModel]:
        """Page through a bot list route (live or paper trading) and
        deduplicate UUIDs."""
        if page_size <= 0:
            raise ValueError("page_size must be positive")
        filters = {
            "include_closed": include_closed,
            "status": status.value if status is not None else None,
            "start_date": start_date,
            "end_date": end_date,
            "bot_name": bot_name,
        }
        params = {key: value for key, value in filters.items() if value is not None}
        bots: dict[UUID, BotModel] = {}
        offset = 0
        while True:
            payload = self.request(
                url=url,
                params={**params, "limit": page_size, "offset": offset},
                timeout=(5, 30),
            )
            response = BotListResponse.model_validate(payload)
            if response.error:
                raise BinbotErrors(response.message, response.error)
            bots.update((bot.id, bot) for bot in response.data)
            if len(response.data) < page_size:
                return list(bots.values())
            offset += len(response.data)

    def get_futures_position(self, symbol: str) -> GetPositionDetailsResp:
        """Read the live KuCoin futures position through binbot's authenticated proxy."""
        response = self.request(
            url=f"{self.bb_futures_position_url}/{symbol.upper()}",
            timeout=(5, 30),
        )
        if response.get("error"):
            raise BinbotErrors(response["message"], response["error"])
        return GetPositionDetailsResp.model_validate(response["data"])

    def get_futures_positions(self) -> list[GetPositionListData]:
        """Read every open KuCoin USDT futures position in one authenticated request.

        The account uses one-way position mode, so each symbol has at most one
        row, and a symbol that is not in the list has no open position. Rows
        that do not decode, such as hedge-mode LONG or SHORT rows, raise an
        error on the server and here; they never become an empty list.
        """
        response = self.request(url=self.bb_futures_positions_url, timeout=(5, 30))
        if response.get("error"):
            raise BinbotErrors(response["message"], response["error"])
        return [GetPositionListData.model_validate(row) for row in response["data"]]

    def get_signals(
        self,
        *,
        symbol: str | None = None,
        algorithm_name: str | None = None,
        current_regime: str | None = None,
        autotrade: bool | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
        include_payload: bool = True,
    ) -> list[SignalListRecord]:
        """Read a typed page of stored signals, including optional indicator payloads."""
        if not 1 <= limit <= 1000 or offset < 0:
            raise ValueError(
                "Signals require limit between 1 and 1000 and a nonnegative offset"
            )
        filters = {
            "symbol": symbol.upper() if symbol is not None else None,
            "algorithm_name": algorithm_name,
            "current_regime": current_regime,
            "autotrade": autotrade,
            "since": since.isoformat() if since is not None else None,
            "until": until.isoformat() if until is not None else None,
            "limit": limit,
            "offset": offset,
            "include_payload": include_payload,
        }
        response = self.request(
            url=self.bb_signals_url,
            params={key: value for key, value in filters.items() if value is not None},
            timeout=(5, 30),
        )
        if response.get("error"):
            raise BinbotErrors(response["message"], response["error"])
        return SignalListResponse.model_validate(response).data

    async def get_market_breadth(self, size: int = 400) -> MarketBreadthSeries | None:
        """
        Get market breadth data
        """
        response = await self.fetch(
            url=self.bb_market_breadth_url, params={"size": size}
        )
        if response.get("data") is None:
            return None
        return MarketBreadthSeriesResponse.model_validate(response).data

    async def get_gainers_losers_series(
        self, limit: int = 200
    ) -> list[GainersLosersSnapshot]:
        """
        Get the stored top-gainers/top-losers snapshots, newest first.
        """
        response = await self.fetch(
            url=self.bb_gainers_losers_series_url, params={"limit": limit}
        )
        if response.get("data") is None:
            return []
        return GainersLosersSeriesResponse.model_validate(response).data

    async def get_fastest_movers(self, limit: int = 10) -> FastestMoversSnapshot:
        """Return one-hour price-move rankings with three-hour and 24h context."""
        response = await self.fetch(
            url=self.bb_fastest_movers_url, params={"limit": limit}
        )
        return FastestMoversResponse.model_validate(response).data

    async def get_cvd_symbol(self, symbol: str, limit: int = 15) -> CvdSymbolResponse:
        """Read oldest-first one-minute contract CVD, including coverage flags.

        The endpoint returns a bare snapshot, not a StandardResponse envelope.
        HTTP and validation failures propagate so callers can distinguish an
        unavailable feed from an observed zero or empty collection.
        """
        response = await self.fetch(
            url=self.bb_cvd_symbol_url,
            params={"symbol": symbol.upper(), "limit": limit},
        )
        return CvdSymbolResponse.model_validate(response)

    async def create_signal(
        self,
        algorithm_name: str,
        symbol: str,
        generated_at: datetime,
        direction: str,
        autotrade: bool = False,
        current_regime: str | None = None,
        context: dict[str, Any] | None = None,
        bot_params: dict[str, Any] | None = None,
        indicators: dict[str, Any] | None = None,
        signal_kind: str = "bot",
        grid_params: dict[str, Any] | None = None,
    ) -> SignalModel | None:
        """
        Persist a strategy-emitted signal via POST /signals. Returns the
        created record on success, None on failure (errors are logged but
        never raised so signal recording can't break the trade path).
        """
        try:
            signal = SignalCreate(
                algorithm_name=algorithm_name,
                symbol=symbol,
                generated_at=generated_at,
                direction=direction,
                autotrade=autotrade,
                current_regime=current_regime,
                signal_kind=signal_kind,
                context=context or {},
                bot_params=bot_params or {},
                grid_params=grid_params or {},
                indicators=indicators or {},
            )
            response = await self.fetch(
                url=self.bb_signals_url,
                method="POST",
                json=signal.model_dump(mode="json"),
            )
            return SignalResponse.model_validate(response).data
        except Exception as exc:
            logger.warning(
                "create_signal failed for %s %s: %s", algorithm_name, symbol, exc
            )
            return None

    def dispatch_create_signal(
        self,
        algorithm_name: str,
        symbol: str,
        generated_at: datetime,
        direction: str,
        autotrade: bool = False,
        current_regime: str | None = None,
        context: dict[str, Any] | None = None,
        bot_params: dict[str, Any] | None = None,
        indicators: dict[str, Any] | None = None,
        signal_kind: str = "bot",
        grid_params: dict[str, Any] | None = None,
    ) -> asyncio.Task[SignalModel | None]:
        """
        Fire-and-forget version of create_signal. Returns immediately so the
        caller (strategy / autotrade path) is not blocked by the HTTP write.
        """
        task = asyncio.create_task(
            self.create_signal(
                algorithm_name=algorithm_name,
                symbol=symbol,
                generated_at=generated_at,
                direction=direction,
                autotrade=autotrade,
                current_regime=current_regime,
                context=context,
                bot_params=bot_params,
                indicators=indicators,
                signal_kind=signal_kind,
                grid_params=grid_params,
            )
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    async def create_grid_signal(
        self, grid_params: GridDeploymentRequest, autotrade: bool
    ) -> SignalModel | None:
        """Persist a grid deployment signal using the generic signal endpoint."""
        return await self.create_signal(
            algorithm_name=grid_params.algorithm_name,
            symbol=grid_params.symbol,
            generated_at=grid_params.generated_at,
            direction="grid",
            autotrade=autotrade,
            current_regime=grid_params.current_regime,
            context=grid_params.context,
            bot_params={},
            indicators=grid_params.indicators,
            signal_kind="grid_deploy",
            grid_params=grid_params.model_dump(mode="json"),
        )

    def get_latest_btc_price(self):
        binance_api = BinanceApi()
        # Get 24hr last BTCUSDC
        btc_ticker_24 = binance_api.get_ticker_price("BTCUSDC")
        self.btc_change_perc = float(btc_ticker_24["priceChangePercent"])
        return self.btc_change_perc

    def post_error(self, msg):
        data = self.request(
            method="PUT", url=self.bb_autotrade_settings_url, json={"system_logs": msg}
        )
        return data

    def get_autotrade_settings(self) -> AutotradeSettingsSchema:
        data = self.request(url=self.bb_autotrade_settings_url)
        return AutotradeSettingsSchema.model_validate(data["data"])

    def get_paper_autotrade_settings(self) -> AutotradeSettingsSchema:
        """Autotrade settings of paper trading bots, kept apart from the live
        ones (for example their own max_active_autotrade_bots)."""
        data = self.request(url=self.bb_paper_autotrade_settings_url)
        return AutotradeSettingsSchema.model_validate(data["data"])

    def get_bots_by_name(
        self, name: str, symbol: str, collection_name="bots"
    ) -> list[BotModel]:
        if collection_name != "bots":
            raise ValueError("Only the bots collection is supported")
        url = self.bb_bot_url

        data = self.request(
            url=url,
            params={"bot_name": name, "symbol": symbol, "status": Status.active.value},
        )
        return self._bot_models(data["data"])

    def get_bots_by_status(
        self,
        start_date,
        end_date,
        collection_name="bots",
        status=Status.active,
    ) -> list[BotModel]:
        if collection_name != "bots":
            raise ValueError("Only the bots collection is supported")
        url = self.bb_bot_url

        status_value = status.value if isinstance(status, Status) else status
        data = self.request(
            url=url,
            params={
                "status": status_value,
                "start_date": start_date,
                "end_date": end_date,
            },
        )
        return self._bot_models(data["data"])

    def submit_bot_event_logs(
        self, bot_id: str, message: str | list[str]
    ) -> BotResponse:
        """
        Submit errors or logs to bot.logs field for debugging and monitoring purposes

        it accepts both string or list (this is supported on Binbot's end)
        """

        payload = ErrorsRequestBody(
            errors=message if isinstance(message, str) else list(message)
        ).model_dump(mode="json")
        data = self.request(
            url=f"{self.bb_submit_errors}/{bot_id}",
            method="POST",
            json=payload,
        )
        return BotResponse.model_validate(data)

    def create_grid_ladder(self, data: dict) -> GridLadderRecord:
        response = self.request(url=self.bb_grid_ladders_url, method="POST", json=data)
        grid_ladder = GridLadderRecord.model_validate(response["detail"])
        return grid_ladder

    def calculate_grid_levels(self, data: dict) -> GridCalculation:
        response = self.request(
            url=self.bb_grid_ladder_calculate_url, method="POST", json=data
        )
        return GridCalculation.model_validate(response["detail"])

    def get_grid_ladders(self) -> list[GridLadderRecord]:
        response = self.request(url=self.bb_grid_ladders_url)
        data = [GridLadderRecord.model_validate(item) for item in response["detail"]]
        return data

    def get_active_grid_ladders(self) -> list[GridLadderRecord]:
        response = self.request(url=self.bb_active_grid_ladders_url)
        data = [GridLadderRecord.model_validate(item) for item in response["detail"]]
        return data

    def get_grid_ladder(self, ladder_id: str) -> GridLadderRecord:
        response = self.request(url=f"{self.bb_grid_ladders_url}/{ladder_id}")
        data = GridLadderRecord.model_validate(response["detail"])
        return data

    def close_grid_ladder(
        self, ladder_id: str, data: dict | None = None
    ) -> GridLadderRecord:
        response = self.request(
            url=f"{self.bb_grid_ladders_url}/{ladder_id}/close",
            method="POST",
            json=data or {},
        )
        return GridLadderRecord.model_validate(response["detail"])

    def create_bot(self, bot: BotBase) -> BotResponse:
        """Create a bot with POST /bot.

        Only the fields you set are sent. Binbot treats a field that is present
        as an explicit choice, so sending BotBase's defaults would override its
        own: a futures bot built without `futures_leverage` would be created at
        1x instead of the symbol's configured leverage.
        """
        response = self.request(
            url=self.bb_bot_url,
            method="POST",
            json=bot.model_dump(mode="json", exclude_unset=True),
        )
        return BotResponse.model_validate(response)

    def edit_bot(self, bot_id: str | UUID, **fields: Any) -> BotResponse:
        """Change only the named fields of a bot with PUT /bot/{id}.

        `edit_bot(bot_id, stop_loss=2.5, trailing=False)` leaves every other
        field as saved. The fields are validated as a BotUpdate (an unknown
        field or a value out of range raises before anything is sent) and only
        those fields are sent.

        This only stores the bot. For an active bot, the new parameters reach
        the exchange after activate_bot recalculates its protection, which is
        the terminal's "Update deal" flow. Binbot rejects invalid edits with
        HTTP 422, raised here as BinbotErrors. activate_bot can instead fail
        with HTTP 200 and error=1, so callers must check BotResponse.error.
        """
        response = self.request(
            url=f"{self.bb_bot_url}/{bot_id}",
            method="PUT",
            json=BotUpdate.from_edit_fields(fields).model_dump(
                mode="json", exclude_unset=True
            ),
        )
        return BotResponse.model_validate(response)

    def activate_bot(self, bot_id: str) -> BotResponse:
        response = self.request(
            url=f"{self.bb_activate_bot_url}/{bot_id}", method="POST"
        )
        return BotResponse.model_validate(response)

    def deactivate_bot(
        self, bot_id: str, algorithmic_close: bool = False
    ) -> BotResponse:
        response = self.request(
            method="POST",
            url=f"{self.bb_deactivate_bot_url}/{bot_id}",
            params={"algorithmic_close": algorithmic_close},
        )
        return BotResponse.model_validate(response)

    def create_paper_bot(self, bot: BotBase) -> BotResponse:
        """Create a paper trading bot with POST /paper-trading. Like
        create_bot, only the fields you set are sent."""
        response = self.request(
            url=self.bb_paper_trading_url,
            method="POST",
            json=bot.model_dump(mode="json", exclude_unset=True),
        )
        return BotResponse.model_validate(response)

    def edit_paper_bot(self, bot_id: str | UUID, **fields: Any) -> BotResponse:
        """Change only the named fields of a paper trading bot with
        PUT /paper-trading/{id}. The fields are validated as for edit_bot."""
        response = self.request(
            url=f"{self.bb_paper_trading_url}/{bot_id}",
            method="PUT",
            json=BotUpdate.from_edit_fields(fields).model_dump(
                mode="json", exclude_unset=True
            ),
        )
        return BotResponse.model_validate(response)

    def activate_paper_bot(self, bot_id: str) -> BotResponse:
        response = self.request(
            url=f"{self.bb_activate_paper_bot_url}/{bot_id}", method="POST"
        )
        return BotResponse.model_validate(response)

    def deactivate_paper_bot(
        self, bot_id: str, algorithmic_close: bool = False
    ) -> BotResponse:
        response = self.request(
            method="POST",
            url=f"{self.bb_deactivate_paper_bot_url}/{bot_id}",
            params={"algorithmic_close": algorithmic_close},
        )
        return BotResponse.model_validate(response)

    def delete_bot(self, bot_id: str | list[str]) -> BotResponse:
        bot_ids = [bot_id] if isinstance(bot_id, str) else bot_id
        payload = BulkDeleteRequest(ids=bot_ids).model_dump(mode="json")

        data = self.request(
            url=self.bb_bot_url,
            method="DELETE",
            json=payload,
        )
        return BotResponse.model_validate(data)

    def get_active_pairs(self, collection_name="bots") -> list[str]:
        """
        Get distinct (non-repeating) bots by status active
        """
        if collection_name != "bots":
            raise ValueError("Only the bots collection is supported")
        url = self.bb_active_pairs

        res = self.request(
            url=url,
            authenticate=True,
        )

        if res["data"] is None:
            return []

        return res["data"]

    def get_paper_active_pairs(self) -> list[str]:
        """Distinct pairs of active paper trading bots."""
        res = self.request(url=self.bb_paper_active_pairs, authenticate=True)
        if res["data"] is None:
            return []
        return res["data"]

    def filter_excluded_symbols(self) -> list[str]:
        """
        all symbols that are active, not blacklisted
        minus active bots
        minus all symbols that match base asset of these active bots
        i.e. BTC in BTCUSDC
        """
        active_pairs = self.get_active_pairs()
        all_symbols = self.get_symbols()
        exclusion_list = []
        exclusion_list.extend(active_pairs)

        for s in all_symbols:
            for ap in active_pairs:
                if (ap.startswith(s.base_asset) and s.id not in exclusion_list) or (
                    not s.active
                ):
                    exclusion_list.append(s.id)

        return exclusion_list

    def add_to_blacklist(self, symbol: str, reason: str | None = None) -> dict:
        payload = {"symbol": symbol, "reason": reason}
        data = self.request(url=self.bb_blacklist_url, method="POST", json=payload)
        return data

    def clean_margin_short(self, pair: str) -> dict:
        """
        Liquidate and disable margin_short trades
        """
        data = self.request(url=f"{self.bb_liquidation_url}/{pair}", method="DELETE")
        return data

    def get_balances(self):
        data = self.request(url=self.bb_balance_url)
        return data

    def get_balances_by_type(self):
        data = self.request(url=self.bb_kucoin_balance_url)
        return data

    def get_available_fiat(
        self, exchange: str, fiat: str = "USDT", is_margin=False
    ) -> float:
        if exchange == ExchangeId.KUCOIN.value:
            all_balances = self.get_balances_by_type()
            available_fiat = 0.0

            for item in all_balances["data"]["balances"]:
                if is_margin:
                    if item == "margin":
                        for key in all_balances["data"]["balances"]["margin"]:
                            if key == fiat:
                                available_fiat += float(
                                    all_balances["data"]["balances"]["margin"][key]
                                )
                else:
                    if item == "trade":
                        for key in all_balances["data"]["balances"]["trade"]:
                            if key == fiat:
                                available_fiat += float(
                                    all_balances["data"]["balances"]["trade"][key]
                                )

                if item == "main":
                    for key in all_balances["data"]["balances"]["main"]:
                        if key == fiat:
                            available_fiat += float(
                                all_balances["data"]["balances"]["main"][key]
                            )

            return float(all_balances["data"]["fiat_available"])
        else:
            all_balances = self.get_balances()
            return float(all_balances["data"]["fiat_available"])

    async def get_top_gainers(self):
        """
        Top crypto/token/coin gainers of the day
        """
        response = await self.fetch(url=self.bb_top_gainers)
        return response["data"]

    async def get_top_losers(self):
        """
        Top crypto/token/coin losers of the day
        """
        response = await self.fetch(url=self.bb_top_losers)
        return response["data"]

    def price_precision(self, symbol) -> int:
        """
        Get price decimals from API db
        """
        symbol_info = self.get_single_symbol(symbol)
        return symbol_info.price_precision

    def qty_precision(self, symbol) -> int:
        """
        Get qty decimals from API db
        """
        symbol_info = self.get_single_symbol(symbol)
        return symbol_info.qty_precision
