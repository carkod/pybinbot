class HyperliquidErrors(Exception):
    """Hyperliquid refused a request or an action."""

    def __init__(
        self, message: str, endpoint: str = "", status_code: int | None = None
    ) -> None:
        self.message = message
        self.endpoint = endpoint
        self.status_code = status_code
        super().__init__(f"Hyperliquid {endpoint} error: {message}")


class HyperliquidAccountErrors(HyperliquidErrors):
    """The account setup cannot be used: the signing key is the account's own
    key, the API wallet is not approved, or the account mode is not supported.
    Fix it in the Hyperliquid app or the environment; retrying does not help.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message, "verify_account")
