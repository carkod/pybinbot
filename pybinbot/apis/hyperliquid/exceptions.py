from pybinbot.apis.futures_exchange import OrderRejected


class HyperliquidErrors(Exception):
    """Hyperliquid refused a request or an action."""

    def __init__(
        self, message: str, endpoint: str = "", status_code: int | None = None
    ) -> None:
        self.message = message
        self.endpoint = endpoint
        self.status_code = status_code
        super().__init__(f"Hyperliquid {endpoint} error: {message}")


class HyperliquidOrderRejected(HyperliquidErrors, OrderRejected):
    """Hyperliquid refused the order; it was not placed."""


def is_order_rejection(exc: HyperliquidErrors) -> bool:
    """Hyperliquid answered and refused (no HTTP status), or the request was
    refused with a 4xx. A 5xx leaves the outcome unknown."""
    return exc.status_code is None or 400 <= exc.status_code < 500


class HyperliquidAccountErrors(HyperliquidErrors):
    """The account setup cannot be used: the signing key is the account's own
    key, the API wallet is not approved, or the account mode is not supported.
    Fix it in the Hyperliquid app or the environment; retrying does not help.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message, "verify_account")
