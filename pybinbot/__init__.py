"""Public API for the ``pybinbot`` distribution.

This package exposes a flat, convenient API for common types, enums and
models, while still allowing access to the structured subpackages via
``pybinbot.shared`` and ``pybinbot.models``.
"""

from pybinbot.shared.maths import (
    STOP_LIMIT_OFFSET_RATIO,
    ceil_price_to_tick,
    coerce_number,
    ema,
    floor_price_to_tick,
    format_ts,
    interval_to_millisecs,
    decimal_places,
    protective_stop_price,
    resolve_tick_size,
    round_numbers,
    round_numbers_ceiling,
    round_numbers_floor,
    stop_limit_price,
    supress_notation,
    supress_trailing,
    tick_size_at_price,
    zero_remainder,
)
from pybinbot.shared.timestamps import (
    ms_to_sec,
    round_timestamp,
    sec_to_ms,
    timestamp,
    timestamp_sort_key,
    timestamp_to_datetime,
    ts_to_day,
    ts_to_humandate,
)
from pybinbot.shared.utils import convert_from_kucoin_symbol, convert_to_kucoin_symbol
from pybinbot.shared.enums import (
    BaseKlineIntervals,
    BinanceKlineIntervals,
    BinanceOrderModel,
    CloseConditions,
    DealType,
    EntryMode,
    ExchangeId,
    FiatCurrency,
    KucoinKlineIntervals,
    MarketDominance,
    OkxKlineIntervals,
    HyperliquidKlineIntervals,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    QuoteAssets,
    Status,
    StopDirection,
    Strategy,
    TimeInForce,
    TrendEnum,
    TriggerPriceType,
    UserRoles,
    MarketType,
    AutotradeSettingsDocument,
)
from pybinbot.shared.indicators import Indicators
from pybinbot.strategy.breadth import breadth_momentum_reversal, btc_trend_confirms
from pybinbot.strategy.price_crossings import (
    CHOP_CROSSING_SCORE_PENALTY,
    CHOP_CROSSING_THRESHOLD,
    CHOP_LOOKBACK_HOURS,
    price_crossings_six_hours,
)
from pybinbot.strategy.swing_protection import (
    PROTECTION_LOOKBACK_MS,
    SwingProtection,
    refine_swing_protection,
)
from pybinbot.shared.telegram_delivery import TelegramDelivery
from pybinbot.models.bot_base import DEFAULT_ENTRY_EXPIRY_MS
from pybinbot.models.deal import ConditionalCloseOrder
from pybinbot.models.grid_ladder import GridSignalKind
from pybinbot.strategy.beta import latest_beta, rolling_beta
from pybinbot.shared.candles import Candles
from pybinbot.shared.heikin_ashi import HeikinAshi
from pybinbot.shared.logging_config import configure_logging
from pybinbot.shared.types import Amount, CombinedApis
from pybinbot.shared.cache import cache
from pybinbot.shared.handlers import (
    handle_binance_errors,
    aio_response_handler,
    handle_binbot_errors,
)
from pybinbot.models.bot_base import (
    NULLABLE_BOT_FIELDS,
    BotBase,
    BotUpdate,
    RecoveryParams,
)
from pybinbot.models.bot import (
    AlgoRankingItem,
    BotDataErrorResponse,
    BotListResponse,
    BotModel,
    BotPairsList,
    BotResponse,
    BulkDeleteRequest,
    DealModel,
    ErrorsRequestBody,
    GetBotParams,
    OrderModel,
    RecoveryBotModel,
)
from pybinbot.models.deal import DealBase
from pybinbot.models.order import OrderBase
from pybinbot.models.autotrade_settings import (
    AutotradeSettings,
    AutotradeSettingsResponse,
    AutotradeSettingsSchema,
)
from pybinbot.models.grid_ladder import (
    GridCalculation,
    GridCalculationResponse,
    GridDeploymentRequest,
    GridLadderCloseRequest,
    GridLadderListResponse,
    GridLadderRecord,
    GridLadderResponse,
    GridLadderStatus,
    GridLevelCalculation,
    GridLevelRecord,
    GridLevelStatus,
    GridOrderRecord,
    GridOrderRole,
)
from pybinbot.models.signals import (
    HABollinguerSpread,
    KlineProduceModel,
    KlineSchema,
    OpenInterestPositioningState,
    OpenInterestSizingDecision,
    OpenInterestSizingEvidence,
    SignalCreate,
    SignalListRecord,
    SignalListResponse,
    SignalModel,
    SignalResponse,
    SignalsConsumer,
)
from pybinbot.models.symbol import SymbolModel
from pybinbot.models.cvd import CvdPoint, CvdSymbolResponse
from pybinbot.models.fastest_movers import (
    FastestMoverEntry,
    FastestMoversResponse,
    FastestMoversSnapshot,
)
from pybinbot.models.routes import (
    GainerLoserEntry,
    GainersLosersSeriesResponse,
    GainersLosersSnapshot,
    MarketBreadthSeries,
    MarketBreadthSeriesResponse,
    StandardResponse,
)
from pybinbot.models.derivatives import (
    BinanceFundingRate,
    BinanceFundingRatesResponse,
    FundingRateHistoryPoint,
    FuturesContractMarketData,
    OpenInterestInterval,
    OpenInterestHistoryPoint,
    OpenInterestHistoryResponse,
)
from pybinbot.apis.binance.base import BinanceApi
from pybinbot.apis.binbot.base import BinbotApi
from pybinbot.apis.binbot.exceptions import (
    BinbotErrors,
    QuantityTooLow,
    IsolateBalanceError,
    DealCreationError,
    MarginShortError,
    MarginLoanNotFound,
    DeleteOrderError,
    LowBalanceCleanupError,
    SaveBotError,
    InsufficientBalance,
)
from pybinbot.apis.coingecko import CoinGecko
from pybinbot.apis.kucoin.base import KucoinApi
from pybinbot.apis.kucoin.exceptions import KucoinErrors, KucoinOrderRejected
from pybinbot.apis.kucoin.rest import KucoinRest
from pybinbot.apis.kucoin.orders import KucoinOrders
from pybinbot.apis.kucoin.market import KucoinMarket
from pybinbot.apis.kucoin.futures import KucoinFutures
from pybinbot.apis.okx.exceptions import OkxAccountErrors, OkxErrors, OkxOrderRejected
from pybinbot.apis.okx.rest import OkxRest
from pybinbot.apis.okx.futures import OkxFutures
from pybinbot.apis.hyperliquid.exceptions import (
    HyperliquidAccountErrors,
    HyperliquidErrors,
    HyperliquidOrderRejected,
)
from pybinbot.apis.hyperliquid.rest import HyperliquidRateLimiter, HyperliquidRest
from pybinbot.apis.hyperliquid.futures_public import HyperliquidFuturesPublic
from pybinbot.apis.hyperliquid.futures import HyperliquidFutures
from pybinbot.apis.futures_exchange import FuturesExchange, OrderRejected
from pybinbot.models.futures_exchange import (
    ContractSpec,
    ExchangeOrder,
    Fill,
    FuturesBalance,
    FuturesPosition,
    OrderBookSnapshot,
    ProtectiveOrder,
)
from pybinbot.apis.binance.exceptions import (
    BinanceErrors,
    InvalidSymbol,
    NotEnoughFunds,
)
from pybinbot.streaming.binance.async_socket_client import (
    AsyncSpotWebsocketStreamClient,
)
from pybinbot.streaming.binance.socket_client import SpotWebsocketStreamClient
from pybinbot.streaming.hyperliquid.hyperliquid_async_client import (
    AsyncHyperliquidWebsocketClient,
)
from pybinbot.streaming.kucoin.kucoin_async_client import AsyncKucoinWebsocketClient

from . import models, shared, apis

configure_logging()

__all__ = [
    "CHOP_CROSSING_SCORE_PENALTY",
    "CHOP_CROSSING_THRESHOLD",
    "CHOP_LOOKBACK_HOURS",
    "price_crossings_six_hours",
    "PROTECTION_LOOKBACK_MS",
    "SwingProtection",
    "refine_swing_protection",
    "TelegramDelivery",
    "DEFAULT_ENTRY_EXPIRY_MS",
    "ConditionalCloseOrder",
    "GridSignalKind",
    "BinanceFundingRate",
    "BinanceFundingRatesResponse",
    "FundingRateHistoryPoint",
    "FuturesContractMarketData",
    "OpenInterestInterval",
    "OpenInterestHistoryPoint",
    "OpenInterestHistoryResponse",
    "OpenInterestPositioningState",
    "OpenInterestSizingDecision",
    "OpenInterestSizingEvidence",
    # subpackages
    "shared",
    "models",
    "apis",
    # models
    "AlgoRankingItem",
    "BotDataErrorResponse",
    "BotBase",
    "BotUpdate",
    "NULLABLE_BOT_FIELDS",
    "BotListResponse",
    "BotModel",
    "BotPairsList",
    "BotResponse",
    "BulkDeleteRequest",
    "RecoveryParams",
    "OrderBase",
    "OrderModel",
    "RecoveryBotModel",
    "DealBase",
    "DealModel",
    "ErrorsRequestBody",
    "GetBotParams",
    "SymbolModel",
    "StandardResponse",
    "GainerLoserEntry",
    "GainersLosersSeriesResponse",
    "GainersLosersSnapshot",
    "FastestMoverEntry",
    "FastestMoversResponse",
    "FastestMoversSnapshot",
    "MarketBreadthSeries",
    "MarketBreadthSeriesResponse",
    "CvdPoint",
    "CvdSymbolResponse",
    "AutotradeSettings",
    "AutotradeSettingsResponse",
    "AutotradeSettingsSchema",
    "GridCalculation",
    "GridCalculationResponse",
    "GridDeploymentRequest",
    "GridLadderCloseRequest",
    "GridLadderListResponse",
    "GridLadderRecord",
    "GridLadderResponse",
    "GridLevelCalculation",
    "GridLevelRecord",
    "GridOrderRecord",
    "GridLadderStatus",
    "GridLevelStatus",
    "GridOrderRole",
    "HABollinguerSpread",
    "SignalCreate",
    "SignalListRecord",
    "SignalListResponse",
    "SignalModel",
    "SignalResponse",
    "SignalsConsumer",
    "KlineProduceModel",
    "KlineSchema",
    # misc
    "Amount",
    "CombinedApis",
    "configure_logging",
    "cache",
    "handle_binance_errors",
    "aio_response_handler",
    "handle_binbot_errors",
    "convert_to_kucoin_symbol",
    "convert_from_kucoin_symbol",
    # maths helpers
    "coerce_number",
    "ema",
    "supress_trailing",
    "round_numbers",
    "round_numbers_ceiling",
    "round_numbers_floor",
    "decimal_places",
    "resolve_tick_size",
    "tick_size_at_price",
    "floor_price_to_tick",
    "ceil_price_to_tick",
    "protective_stop_price",
    "stop_limit_price",
    "STOP_LIMIT_OFFSET_RATIO",
    "supress_notation",
    "interval_to_millisecs",
    "format_ts",
    "zero_remainder",
    # timestamp helpers
    "timestamp",
    "timestamp_sort_key",
    "round_timestamp",
    "ts_to_day",
    "ms_to_sec",
    "sec_to_ms",
    "ts_to_humandate",
    "timestamp_to_datetime",
    # dataframes
    "Indicators",
    "breadth_momentum_reversal",
    "btc_trend_confirms",
    "rolling_beta",
    "latest_beta",
    "Candles",
    "HeikinAshi",
    # enums
    "CloseConditions",
    "DealType",
    "EntryMode",
    "BinanceOrderModel",
    "Status",
    "Position",
    "Strategy",
    "OrderType",
    "TimeInForce",
    "OrderSide",
    "OrderStatus",
    "TrendEnum",
    "BaseKlineIntervals",
    "BinanceKlineIntervals",
    "KucoinKlineIntervals",
    "UserRoles",
    "QuoteAssets",
    "ExchangeId",
    "FiatCurrency",
    "HABollinguerSpread",
    "SignalsConsumer",
    "MarketDominance",
    "MarketType",
    "AutotradeSettingsDocument",
    # exchange apis
    "CoinGecko",
    "BinbotApi",
    "BinanceApi",
    "KucoinApi",
    "KucoinErrors",
    "KucoinOrderRejected",
    "KucoinRest",
    "KucoinOrders",
    "KucoinMarket",
    "KucoinFutures",
    "OkxErrors",
    "OkxOrderRejected",
    "OkxAccountErrors",
    "OkxRest",
    "OkxFutures",
    "HyperliquidErrors",
    "HyperliquidOrderRejected",
    "HyperliquidAccountErrors",
    "HyperliquidRateLimiter",
    "HyperliquidRest",
    "HyperliquidFuturesPublic",
    "HyperliquidFutures",
    "FuturesExchange",
    "OrderRejected",
    "ContractSpec",
    "ExchangeOrder",
    "Fill",
    "FuturesBalance",
    "FuturesPosition",
    "OrderBookSnapshot",
    "ProtectiveOrder",
    "OkxKlineIntervals",
    "HyperliquidKlineIntervals",
    "StopDirection",
    "TriggerPriceType",
    # exceptions
    "BinanceErrors",
    "InvalidSymbol",
    "NotEnoughFunds",
    "BinbotErrors",
    "QuantityTooLow",
    "IsolateBalanceError",
    "MarginShortError",
    "MarginLoanNotFound",
    "DeleteOrderError",
    "LowBalanceCleanupError",
    "DealCreationError",
    "SaveBotError",
    "InsufficientBalance",
    # streaming
    "AsyncSpotWebsocketStreamClient",
    "SpotWebsocketStreamClient",
    "AsyncKucoinWebsocketClient",
    "AsyncHyperliquidWebsocketClient",
]
