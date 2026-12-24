class HyperliquidErrors(Exception):
    """Hyperliquid refused a request or an action."""

    def __init__(
        self, message: str, endpoint: str = "", status_code: int | None = None
    ) -> None:
        self.message = message
        self.endpoint = endpoint
        self.status_code = status_code
        super().__init__(f"Hyperliquid {endpoint} error: {message}")
