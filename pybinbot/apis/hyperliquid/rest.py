import logging
import time
from collections import deque
from functools import cached_property
from threading import Lock
from typing import TYPE_CHECKING, Any, Callable

from hyperliquid.info import Info
from hyperliquid.utils.constants import MAINNET_API_URL
from hyperliquid.utils.error import ClientError, ServerError

from pybinbot.apis.hyperliquid.exceptions import HyperliquidErrors

if TYPE_CHECKING:
    from hyperliquid.exchange import Exchange

# Hyperliquid's documented request weights (rate limits and user limits page).
INFO_WEIGHT = 20
LIGHT_INFO_WEIGHT = 2  # l2Book, allMids, clearinghouseState, orderStatus, ...
ACTION_BATCH_SIZE = 40  # an action weighs 1 + floor(batch length / 40)


def action_weight(batch_length: int = 1) -> int:
    return 1 + batch_length // ACTION_BATCH_SIZE


class HyperliquidRateLimiter:
    """Keep the REST weight under Hyperliquid's limit for one IP address.

    Hyperliquid allows an aggregated weight of 1200 per minute. Info requests
    weigh 2 or 20 and some add weight for each item they return; actions weigh
    1. The default budget leaves room for other processes on the same IP.
    """

    def __init__(self, max_weight: int = 1000, window_seconds: float = 60.0) -> None:
        self.max_weight = max_weight
        self.window_seconds = window_seconds
        self._calls: deque[tuple[float, int]] = deque()
        self._used = 0
        self._lock = Lock()

    def wait(self, weight: int) -> None:
        weight = min(weight, self.max_weight)
        while True:
            with self._lock:
                now = time.monotonic()
                while self._calls and now - self._calls[0][0] >= self.window_seconds:
                    self._used -= self._calls.popleft()[1]
                if self._used + weight <= self.max_weight:
                    self._calls.append((now, weight))
                    self._used += weight
                    return
                delay = self.window_seconds - (now - self._calls[0][0])
            time.sleep(max(delay, 0.01))


class HyperliquidRest:
    """Transport for the Hyperliquid API, built on the official
    hyperliquid-python-sdk.

    Authentication differs from KuCoin and OKX: there is no API key, secret or
    passphrase.
    - `account_address` is the main wallet that holds the funds. Every read
      uses it. Reads need no signature, so they work without a key.
    - `api_private_key` is an API (agent) wallet that the main wallet
      approved in the Hyperliquid app. It signs orders, cancels and leverage
      changes. It cannot sign fund transfers or withdrawals. Never pass the
      main wallet's own key: `verify_account` refuses it.

    The SDK loads exchange metadata over the network when its Info and
    Exchange objects are created, so this class creates them on first use.
    `call` adds rate limiting, retries and one error type; `act` also checks
    the per-order results of a signed action.
    """

    MAX_RETRIES = 3

    def __init__(
        self,
        account_address: str = "",
        api_private_key: str | None = None,
        base_url: str = MAINNET_API_URL,
        perp_dexs: tuple[str, ...] = ("", "xyz"),
        rate_limiter: HyperliquidRateLimiter | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.account_address = account_address
        self._api_private_key = api_private_key
        self.base_url = base_url
        self.perp_dexs = perp_dexs
        self.rate_limiter = rate_limiter or HyperliquidRateLimiter()
        self.timeout = timeout

    @cached_property
    def info(self) -> Info:
        """The SDK's read client. Creating it loads spot metadata, the DEX
        list and one meta per DEX over HTTP, so it is built through `call`:
        a failed load is retried and raised as HyperliquidErrors, never as a
        raw SDK error. A failed build is not cached; the next access retries.
        """
        return self.call(
            Info,
            self.base_url,
            skip_ws=True,
            perp_dexs=list(self.perp_dexs),
            timeout=self.timeout,
            weight=INFO_WEIGHT * (2 + len(self.perp_dexs)),
        )

    @cached_property
    def exchange(self) -> "Exchange":
        if not self._api_private_key:
            raise ValueError(
                "Hyperliquid trading needs an API wallet private key; "
                "reads need only the account address"
            )
        if not self.account_address:
            raise ValueError("Hyperliquid trading needs the main account address")
        # The signing stack (eth_account, and through it the ckzg C
        # extension) enables the GIL on free-threaded Python. Load it only
        # when the client first signs, so market-data readers such as
        # binquant keep the GIL off.
        from eth_account import Account
        from hyperliquid.exchange import Exchange

        # Exchange loads its own metadata over HTTP, like Info.
        return self.call(
            Exchange,
            Account.from_key(self._api_private_key),
            self.base_url,
            account_address=self.account_address,
            perp_dexs=list(self.perp_dexs),
            timeout=self.timeout,
            weight=INFO_WEIGHT * (2 + len(self.perp_dexs)),
        )

    @property
    def account(self) -> str:
        if not self.account_address:
            raise ValueError("This request needs the Hyperliquid account address")
        return self.account_address

    def call(
        self,
        fn: Callable[..., Any],
        *args: Any,
        weight: int = INFO_WEIGHT,
        **kwargs: Any,
    ) -> Any:
        """Call one SDK method under the rate limiter.

        Retries a rate-limit (429) or server error, and raises
        HyperliquidErrors for any other refusal.
        """
        endpoint = getattr(fn, "__name__", "hyperliquid")
        for attempt in range(self.MAX_RETRIES + 1):
            self.rate_limiter.wait(weight)
            try:
                return fn(*args, **kwargs)
            except ClientError as exc:
                if exc.status_code == 429 and attempt < self.MAX_RETRIES:
                    logging.warning("Hyperliquid %s rate limited, retrying", endpoint)
                    time.sleep(2.0 * (attempt + 1))
                    continue
                raise HyperliquidErrors(
                    str(exc.error_message), endpoint, exc.status_code
                ) from exc
            except ServerError as exc:
                if attempt < self.MAX_RETRIES:
                    logging.warning("Hyperliquid %s server error, retrying", endpoint)
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise HyperliquidErrors(
                    str(exc.message), endpoint, exc.status_code
                ) from exc
        raise HyperliquidErrors("retries exhausted", endpoint)

    def act(
        self, fn: Callable[..., Any], *args: Any, batch_length: int = 1, **kwargs: Any
    ) -> list[Any]:
        """Send one signed action and return its per-order statuses.

        An action answers {"status": "err", "response": message} when refused
        as a whole, and lists one status per order when it succeeds. A status
        of {"error": message} is a refused order, so it raises too.
        Actions are not retried: a resend could place an order twice.
        """
        endpoint = getattr(fn, "__name__", "hyperliquid")
        self.rate_limiter.wait(action_weight(batch_length))
        try:
            response = fn(*args, **kwargs)
        except (ClientError, ServerError) as exc:
            message = getattr(exc, "error_message", None) or getattr(exc, "message", "")
            raise HyperliquidErrors(str(message), endpoint, exc.status_code) from exc
        if not isinstance(response, dict) or response.get("status") != "ok":
            # Only {"status": "err"} is Hyperliquid saying no. The SDK also
            # answers {"error": "Could not parse JSON"} for a body it could
            # not decode, and then the action may have been applied.
            refused = isinstance(response, dict) and response.get("status") == "err"
            message = (
                response.get("response") if isinstance(response, dict) else response
            )
            if isinstance(response, dict) and "response" not in response:
                message = response.get("error", response)
            raise HyperliquidErrors(str(message), endpoint, refused=refused)
        body = response.get("response")
        data = body.get("data") if isinstance(body, dict) else None
        statuses: list[Any] = (data or {}).get("statuses", [])
        for status in statuses:
            if isinstance(status, dict) and "error" in status:
                raise HyperliquidErrors(str(status["error"]), endpoint, refused=True)
        return statuses
