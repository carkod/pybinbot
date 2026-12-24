import logging
import time
from collections import deque
from threading import Lock
from typing import Any, Callable

from okx.Account import AccountAPI
from okx.MarketData import MarketAPI
from okx.PublicData import PublicAPI
from okx.Trade import TradeAPI
from okx.TradingData import TradingDataAPI

from pybinbot.apis.okx.exceptions import OkxErrors

# Rate limit and busy-system codes. They are safe to retry after a pause.
RETRY_CODES = frozenset({"50011", "50013", "50026"})


class OkxRateLimiter:
    """Allow at most `max_requests` calls in any `window_seconds` window.

    OKX limits each endpoint separately (mostly 20 to 60 requests per 2
    seconds). One conservative window for the whole client keeps every
    endpoint below its limit.
    """

    def __init__(self, max_requests: int = 20, window_seconds: float = 2.0) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._calls: deque[float] = deque()
        self._lock = Lock()

    def wait(self) -> None:
        while True:
            with self._lock:
                now = time.monotonic()
                while self._calls and now - self._calls[0] >= self.window_seconds:
                    self._calls.popleft()
                if len(self._calls) < self.max_requests:
                    self._calls.append(now)
                    return
                delay = self.window_seconds - (now - self._calls[0])
            time.sleep(max(delay, 0.01))


class OkxRest:
    """Transport for the OKX v5 REST API, built on the official python-okx SDK.

    python-okx returns raw dicts, never raises for an error code and has no
    rate limiting. `call` adds those three.

    Domain: an EEA account must use https://eea.okx.com. Its keys do not exist
    on https://www.okx.com (error 50119). The python-okx default flag is demo
    trading, so this class always sets the flag from `demo`.
    """

    DEFAULT_DOMAIN = "https://eea.okx.com"
    MAX_RETRIES = 3

    def __init__(
        self,
        key: str,
        secret: str,
        passphrase: str,
        domain: str = DEFAULT_DOMAIN,
        demo: bool = False,
        rate_limiter: OkxRateLimiter | None = None,
    ) -> None:
        self.domain = domain
        credentials: dict[str, Any] = {
            "api_key": key,
            "api_secret_key": secret,
            "passphrase": passphrase,
            "flag": "1" if demo else "0",
            "domain": domain,
        }
        self.account_api = AccountAPI(**credentials)
        self.trade_api = TradeAPI(**credentials)
        self.market_api = MarketAPI(**credentials)
        self.public_api = PublicAPI(**credentials)
        self.trading_data_api = TradingDataAPI(**credentials)
        self.rate_limiter = rate_limiter or OkxRateLimiter()

    def call(
        self, fn: Callable[..., dict[str, Any]], *args: Any, **kwargs: Any
    ) -> list[Any]:
        """Call one SDK method and return its `data` list.

        Waits for the rate limiter, retries a rate-limit or busy answer, and
        raises OkxErrors for any other error code. Batch endpoints answer code
        0 with a per-item sCode, so an item error raises too.
        """
        endpoint = getattr(fn, "__name__", "okx")
        for attempt in range(self.MAX_RETRIES + 1):
            self.rate_limiter.wait()
            response = fn(*args, **kwargs)
            code = str(response.get("code", ""))
            if code in RETRY_CODES and attempt < self.MAX_RETRIES:
                logging.warning("OKX %s answered %s, retrying", endpoint, code)
                time.sleep(0.5 * (attempt + 1))
                continue
            break

        data = response.get("data") or []
        if code != "0":
            message = response.get("msg") or ""
            for item in data:
                if isinstance(item, dict) and item.get("sCode") not in (None, "", "0"):
                    code, message = str(item["sCode"]), item.get("sMsg") or message
                    break
            raise OkxErrors(code, message, endpoint)
        for item in data:
            if isinstance(item, dict) and item.get("sCode") not in (None, "", "0"):
                raise OkxErrors(str(item["sCode"]), item.get("sMsg") or "", endpoint)
        return data
