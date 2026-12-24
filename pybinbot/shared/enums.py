from enum import Enum
from pydantic import BaseModel, field_validator


class DealType(str, Enum):
    base_order = "base_order"
    take_profit = "take_profit"
    stop_loss = "stop_loss"
    margin_short = "margin_short"  # deprecated
    panic_close = "panic_close"
    trailing_profit = "trailing_profit"
    conversion = "conversion"  # converts one crypto to another
    algorithmic_close = "algorithmic_close"


class CloseConditions(str, Enum):
    # No trailing, standard stop loss
    timestamp = "timestamp"
    # binbot-research param (self.market_trend_reversal)
    market_reversal = "market_reversal"


class BinanceOrderModel(BaseModel):
    """
    Data model given by Binance,
    therefore it should be strings
    """

    order_type: str
    time_in_force: str
    timestamp: int
    order_id: int
    order_side: str
    pair: str
    qty: float
    status: str
    price: float
    deal_type: DealType

    @field_validator("timestamp", "order_id", "price", "qty", "order_id")
    @classmethod
    def validate_str_numbers(cls, v):
        if isinstance(v, float):
            return v
        elif isinstance(v, int):
            return v
        elif isinstance(v, str):
            return float(v)
        else:
            raise ValueError(f"{v} must be a number")


class Status(str, Enum):
    all = "all"
    inactive = "inactive"
    active = "active"
    pending = "pending"
    completed = "completed"
    closed = "closed"
    error = "error"


class EntryMode(str, Enum):
    immediate = "immediate"
    conditional_limit = "conditional_limit"


class Position(str, Enum):
    long = "long"
    short = "short"


# Backward-compatible alias
Strategy = Position


class OrderType(str, Enum):
    limit = "LIMIT"
    market = "MARKET"
    stop_loss = "STOP_LOSS"
    stop_loss_limit = "STOP_LOSS_LIMIT"
    take_profit = "TAKE_PROFIT"
    take_profit_limit = "TAKE_PROFIT_LIMIT"
    limit_maker = "LIMIT_MAKER"

    def to_kucoin_value(self):
        """
        Convert order type to Kucoin format.
        """
        mapping = {"LIMIT": "limit", "MARKET": "market"}
        return mapping.get(self.value, self.value.lower())


class TimeInForce(str, Enum):
    gtc = "GTC"
    ioc = "IOC"
    fok = "FOK"


class OrderSide(str, Enum):
    buy = "BUY"
    sell = "SELL"


class StopDirection(str, Enum):
    """
    Price direction that fires a conditional order, the same on every exchange.

    down: fires when the price falls to the trigger price or lower.
    up: fires when the price rises to the trigger price or higher.
    """

    down = "DOWN"
    up = "UP"


class OrderStatus(str, Enum):
    """
    Must be all uppercase for SQL alchemy
    and Alembic to do migration properly
    """

    NEW = "NEW"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELED = "CANCELED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"

    @classmethod
    def map_from_kucoin_status(cls, kucoin_status: str) -> "OrderStatus":
        """
        Map Kucoin order status to internal OrderStatus enum.
        Kucoin statuses: active, done, canceled
        """
        mapping = {
            "open": cls.NEW,
            "match": cls.PARTIALLY_FILLED,
            "done": cls.FILLED,
        }
        return mapping.get(kucoin_status, cls.REJECTED)

    @classmethod
    def map_from_okx_status(cls, okx_state: str) -> "OrderStatus":
        """
        Map an OKX order state to the internal OrderStatus enum.

        Normal order states: live, partially_filled, filled, canceled,
        mmp_canceled. A canceled order that filled in part reports canceled;
        callers that need the fill read the filled size separately.
        """
        mapping = {
            "live": cls.NEW,
            "partially_filled": cls.PARTIALLY_FILLED,
            "filled": cls.FILLED,
            "canceled": cls.CANCELED,
            "mmp_canceled": cls.CANCELED,
        }
        return mapping.get(okx_state, cls.REJECTED)

    @classmethod
    def map_from_okx_algo_state(cls, algo_state: str) -> "OrderStatus":
        """
        Map an OKX algo (conditional) order state to OrderStatus.

        An algo order that triggered has state effective. The order it
        created holds the fill, so the caller follows that order. An algo
        order that has not triggered yet, or is paused, is still NEW.
        """
        mapping = {
            "live": cls.NEW,
            "pause": cls.NEW,
            "partially_effective": cls.PARTIALLY_FILLED,
            "effective": cls.FILLED,
            "canceled": cls.CANCELED,
            "order_failed": cls.REJECTED,
            "partially_failed": cls.PARTIALLY_FILLED,
        }
        return mapping.get(algo_state, cls.REJECTED)

    @classmethod
    def map_from_hyperliquid_status(cls, status: str) -> "OrderStatus":
        """
        Map a Hyperliquid orderStatus value to OrderStatus.

        open, filled and canceled are direct. triggered means a trigger
        order fired and its fill is still to come, so it is NEW. Every other
        value names a reason: those that end in "Canceled" (marginCanceled,
        reduceOnlyCanceled, ...) are CANCELED, and those that end in
        "Rejected" (minTradeNtlRejected, tickRejected, ...) are REJECTED. The
        caller reads the filled size separately, as a canceled order can
        hold a partial fill.
        """
        mapping = {
            "open": cls.NEW,
            "triggered": cls.NEW,
            "filled": cls.FILLED,
            "canceled": cls.CANCELED,
            "scheduledCancel": cls.CANCELED,
        }
        if status in mapping:
            return mapping[status]
        if status.endswith("Canceled"):
            return cls.CANCELED
        return cls.REJECTED


class TrendEnum(str, Enum):
    up_trend = "uptrend"
    down_trend = "downtrend"
    neutral = None


class BinanceKlineIntervals(str, Enum):
    one_minute = "1m"
    three_minutes = "3m"
    five_minutes = "5m"
    fifteen_minutes = "15m"
    thirty_minutes = "30m"
    one_hour = "1h"
    two_hours = "2h"
    four_hours = "4h"
    six_hours = "6h"
    eight_hours = "8h"
    twelve_hours = "12h"
    one_day = "1d"
    three_days = "3d"
    one_week = "1w"
    one_month = "1M"

    def bin_size(self):
        return int(self.value[:-1])

    def unit(self):
        if self.value[-1:] == "m":
            return "minute"
        elif self.value[-1:] == "h":
            return "hour"
        elif self.value[-1:] == "d":
            return "day"
        elif self.value[-1:] == "w":
            return "week"
        elif self.value[-1:] == "M":
            return "month"

    def to_kucoin_interval(self) -> str:
        """
        Convert Binance interval format to Kucoin interval format.

        Binance: 1m, 5m, 15m, 1h, 4h, 1d, 1w
        Kucoin: 1min, 5min, 15min, 1hour, 4hour, 1day, 1week
        """
        interval_map = {
            "1m": "1min",
            "3m": "3min",
            "5m": "5min",
            "15m": "15min",
            "30m": "30min",
            "1h": "1hour",
            "2h": "2hour",
            "4h": "4hour",
            "6h": "6hour",
            "8h": "8hour",
            "12h": "12hour",
            "1d": "1day",
            "3d": "3day",
            "1w": "1week",
            "1M": "1month",
        }
        return interval_map.get(self.value, self.value)

    @staticmethod
    def get_interval_ms(interval_str: str) -> int:
        """Convert Binance interval string to milliseconds"""
        interval_map = {
            "1m": 60 * 1000,
            "3m": 3 * 60 * 1000,
            "5m": 5 * 60 * 1000,
            "15m": 15 * 60 * 1000,
            "30m": 30 * 1000,
            "1h": 60 * 60 * 1000,
            "2h": 2 * 60 * 60 * 1000,
            "4h": 4 * 60 * 60 * 1000,
            "6h": 6 * 60 * 60 * 1000,
            "8h": 8 * 60 * 60 * 1000,
            "12h": 12 * 60 * 60 * 1000,
            "1d": 24 * 60 * 60 * 1000,
            "3d": 3 * 24 * 60 * 60 * 1000,
            "1w": 7 * 24 * 60 * 60 * 1000,
            "1M": 30 * 24 * 60 * 60 * 1000,  # Approximate month as 30 days
        }
        return interval_map.get(interval_str, 60 * 1000)  # Default to 1 minute

    def get_ms(self) -> int:
        """
        Instance method to get interval duration in milliseconds
        """
        return self.get_interval_ms(self.value)


class KucoinKlineIntervals(str, Enum):
    ONE_MINUTE = "1min"
    THREE_MINUTES = "3min"
    FIVE_MINUTES = "5min"
    FIFTEEN_MINUTES = "15min"
    THIRTY_MINUTES = "30min"
    ONE_HOUR = "1hour"
    TWO_HOURS = "2hour"
    FOUR_HOURS = "4hour"
    SIX_HOURS = "6hour"
    EIGHT_HOURS = "8hour"
    TWELVE_HOURS = "12hour"
    ONE_DAY = "1day"
    ONE_WEEK = "1week"

    # Helper to calculate interval duration in milliseconds
    @staticmethod
    def get_interval_ms(interval_str: str | None = None) -> int:
        """Convert Kucoin interval string to milliseconds. Raises ValueError if not valid."""
        interval_map = {
            "1min": 60 * 1000,
            "3min": 3 * 60 * 1000,
            "5min": 5 * 60 * 1000,
            "15min": 15 * 60 * 1000,
            "30min": 30 * 60 * 1000,
            "1hour": 60 * 60 * 1000,
            "2hour": 2 * 60 * 60 * 1000,
            "4hour": 4 * 60 * 60 * 1000,
            "6hour": 6 * 60 * 60 * 1000,
            "8hour": 8 * 60 * 60 * 1000,
            "12hour": 12 * 60 * 60 * 1000,
            "1day": 24 * 60 * 60 * 1000,
            "1week": 7 * 24 * 60 * 60 * 1000,
        }
        valid_intervals = {e.value for e in KucoinKlineIntervals}
        if interval_str not in valid_intervals:
            raise ValueError(
                f"Invalid interval: {interval_str}. Must be one of: {sorted(valid_intervals)}"
            )
        return interval_map[interval_str]

    def to_minutes(self) -> int:
        """
        Convert enum value to total minutes.
        """
        value = self.value

        if "min" in value:
            return int(value.replace("min", ""))
        if "hour" in value:
            return int(value.replace("hour", "")) * 60
        if "day" in value:
            return int(value.replace("day", "")) * 60 * 24
        if "week" in value:
            return int(value.replace("week", "")) * 60 * 24 * 7

        raise ValueError(f"Unsupported interval format: {value}")

    def get_ms(self) -> int:
        """
        Instance method to get interval duration in milliseconds
        """
        return self.get_interval_ms(self.value)


class TriggerPriceType(str, Enum):
    """Which price fires a conditional order."""

    trade_price = "TRADE"
    mark_price = "MARK"
    index_price = "INDEX"


class OkxKlineIntervals(str, Enum):
    """OKX bar names. Day, week and 6/12 hour bars use the UTC variants so they
    open at the same time as KuCoin bars."""

    ONE_MINUTE = "1m"
    THREE_MINUTES = "3m"
    FIVE_MINUTES = "5m"
    FIFTEEN_MINUTES = "15m"
    THIRTY_MINUTES = "30m"
    ONE_HOUR = "1H"
    TWO_HOURS = "2H"
    FOUR_HOURS = "4H"
    SIX_HOURS = "6Hutc"
    TWELVE_HOURS = "12Hutc"
    ONE_DAY = "1Dutc"
    ONE_WEEK = "1Wutc"

    def to_minutes(self) -> int:
        minutes = {
            "1m": 1,
            "3m": 3,
            "5m": 5,
            "15m": 15,
            "30m": 30,
            "1H": 60,
            "2H": 120,
            "4H": 240,
            "6Hutc": 360,
            "12Hutc": 720,
            "1Dutc": 1440,
            "1Wutc": 10080,
        }
        return minutes[self.value]

    @classmethod
    def from_minutes(cls, minutes: int) -> "OkxKlineIntervals":
        for interval in cls:
            if interval.to_minutes() == minutes:
                return interval
        raise ValueError(f"OKX has no {minutes} minute bar")

    @classmethod
    def from_kucoin(
        cls, kucoin_interval: "KucoinKlineIntervals | str"
    ) -> "OkxKlineIntervals":
        """Translate a KuCoin interval (such as 15min) to the OKX bar."""
        return cls.from_minutes(KucoinKlineIntervals(kucoin_interval).to_minutes())

    def get_ms(self) -> int:
        return self.to_minutes() * 60 * 1000


class HyperliquidKlineIntervals(str, Enum):
    """Hyperliquid candle intervals. The monthly 1M interval is left out: it
    has no fixed length."""

    ONE_MINUTE = "1m"
    THREE_MINUTES = "3m"
    FIVE_MINUTES = "5m"
    FIFTEEN_MINUTES = "15m"
    THIRTY_MINUTES = "30m"
    ONE_HOUR = "1h"
    TWO_HOURS = "2h"
    FOUR_HOURS = "4h"
    EIGHT_HOURS = "8h"
    TWELVE_HOURS = "12h"
    ONE_DAY = "1d"
    THREE_DAYS = "3d"
    ONE_WEEK = "1w"

    def to_minutes(self) -> int:
        number, unit = int(self.value[:-1]), self.value[-1]
        return number * {"m": 1, "h": 60, "d": 1440, "w": 10080}[unit]

    @classmethod
    def from_minutes(cls, minutes: int) -> "HyperliquidKlineIntervals":
        for interval in cls:
            if interval.to_minutes() == minutes:
                return interval
        raise ValueError(f"Hyperliquid has no {minutes} minute candle")

    @classmethod
    def from_kucoin(
        cls, kucoin_interval: "KucoinKlineIntervals | str"
    ) -> "HyperliquidKlineIntervals":
        """Translate a KuCoin interval (such as 15min) to the Hyperliquid one."""
        return cls.from_minutes(KucoinKlineIntervals(kucoin_interval).to_minutes())

    def get_ms(self) -> int:
        return self.to_minutes() * 60 * 1000


class AutotradeSettingsDocument(str, Enum):
    settings = "autotrade_settings"


class UserRoles(str, Enum):
    # Full access to all resources
    user = "user"
    # Access to terminal and customer accounts
    admin = "admin"
    # Only access to funds and client website
    customer = "customer"


class QuoteAssets(str, Enum):
    """
    Quote assets supported by Binbot orders
    Includes both crypto assets and fiat currencies
    """

    # Crypto assets
    USDT = "USDT"
    USDC = "USDC"
    BTC = "BTC"
    ETH = "ETH"
    # Backwards compatibility
    TRY = "TRY"

    def is_fiat(self) -> bool:
        """Check if the asset is a fiat currency"""
        return self.value in ["TRY", "EUR", "USD"]

    @classmethod
    def get_fiat_currencies(cls) -> list["QuoteAssets"]:
        """
        Get all fiat currencies
        """
        return [asset for asset in cls if asset.is_fiat()]


class FiatCurrency(str, Enum):
    """
    Currencies that autotrade settings accept as the Binbot fiat: the currency
    that funds bots and that balances are totalled in. These are stablecoins,
    not the bank currencies that `QuoteAssets.is_fiat` checks.
    """

    USDT = "USDT"
    USDC = "USDC"


class ExchangeId(str, Enum):
    KUCOIN = "kucoin"
    BINANCE = "binance"
    OKX = "okx"
    HYPERLIQUID = "hyperliquid"


class MarketDominance(str, Enum):
    NEUTRAL = "neutral"
    GAINERS = "gainers"
    LOSERS = "losers"


class MarketType(str, Enum):
    SPOT = "SPOT"
    MARGIN = "MARGIN"
    FUTURES = "FUTURES"

    @classmethod
    def from_name(cls, name: str) -> "MarketType":
        """
        Map internal name to uppercase API market type.
        Accepts 'spot', 'margin', 'futures' (case-insensitive).
        """
        mapping = {
            "spot": cls.SPOT,
            "margin": cls.MARGIN,
            "futures": cls.FUTURES,
        }
        key = name.lower()
        if key not in mapping:
            raise ValueError(f"Unknown market type: {name}")
        return mapping[key]

    @classmethod
    def to_account_type(cls, market_type: "MarketType") -> str:
        """
        Convert MarketType to Kucoin account type string.
        """
        account_type_map = {
            cls.SPOT: "SPOT",
            cls.MARGIN: "MARGIN",
            cls.FUTURES: "CONTRACT",
        }
        return account_type_map.get(market_type, "SPOT")
