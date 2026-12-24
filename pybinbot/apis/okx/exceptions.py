class OkxErrors(Exception):
    """OKX answered with an error code."""

    def __init__(self, code: str, message: str, endpoint: str = "") -> None:
        self.code = str(code)
        self.message = message
        self.endpoint = endpoint
        super().__init__(f"OKX {endpoint} error {self.code}: {message}")


# Codes that callers treat as "the exchange does not know this object".
ORDER_NOT_FOUND_CODES = frozenset({"51603"})
ALGO_NOT_FOUND_CODES = frozenset({"51603", "51000"})
