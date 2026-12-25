from kucoin_universal_sdk.model.common import RestError

from pybinbot.apis.futures_exchange import OrderRejected

# KuCoin codes that refuse an order outright: 3xxxxx order and position
# rules, 4xxxxx request, account and rate limits, and the request errors.
ORDER_REJECTION_CODE_PREFIXES = ("3", "4")
ORDER_REJECTION_CODES = frozenset({"100001", "100003", "100004", "100005"})
# Not a refusal of the order: the client id was already used, so the first
# order with that id may exist, and may still fill. Callers reconcile it.
DUPLICATE_CLIENT_ID_CODES = frozenset({"300018"})


class KucoinOrderRejected(RestError, OrderRejected):
    """KuCoin refused the order; it was not placed."""


def is_order_rejection(exc: RestError) -> bool:
    code = str(exc.response.code) if exc.response is not None else ""
    if code in DUPLICATE_CLIENT_ID_CODES:
        return False
    return code.startswith(ORDER_REJECTION_CODE_PREFIXES) or (
        code in ORDER_REJECTION_CODES
    )


class KucoinErrors(Exception):
    def __init__(self, msg, code):
        self.code = code
        self.message = msg
        super().__init__(self.code, self.message)
        return None

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"
