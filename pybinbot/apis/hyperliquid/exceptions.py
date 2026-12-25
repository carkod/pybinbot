from pybinbot.apis.futures_exchange import OrderRejected


class HyperliquidErrors(Exception):
    """Hyperliquid refused a request or an action, or its answer could not
    be used.

    `refused` is True only when Hyperliquid answered and said no: an
    {"status": "err"} envelope, or an {"error": ...} status for the order.
    An unreadable or unexpected reply leaves it False, because the action
    may have been applied."""

    def __init__(
        self,
        message: str,
        endpoint: str = "",
        status_code: int | None = None,
        *,
        refused: bool = False,
    ) -> None:
        self.message = message
        self.endpoint = endpoint
        self.status_code = status_code
        self.refused = refused
        super().__init__(f"Hyperliquid {endpoint} error: {message}")


class HyperliquidOrderRejected(HyperliquidErrors, OrderRejected):
    """Hyperliquid refused the order; it was not placed."""


def is_order_rejection(exc: HyperliquidErrors) -> bool:
    """Hyperliquid explicitly refused the order, or refused the request with
    a 4xx. A 5xx, a timeout (408) and a reply that could not be read leave
    the outcome unknown."""
    if exc.refused:
        return True
    return (
        exc.status_code is not None
        and 400 <= exc.status_code < 500
        and exc.status_code != 408
    )


class HyperliquidAccountErrors(HyperliquidErrors):
    """The account setup cannot be used: the signing key is the account's own
    key, the API wallet is not approved, or the account mode is not supported.
    Fix it in the Hyperliquid app or the environment; retrying does not help.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message, "verify_account")
