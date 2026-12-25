from pybinbot.apis.futures_exchange import OrderRejected


class OkxErrors(Exception):
    """OKX answered with an error code."""

    def __init__(self, code: str, message: str, endpoint: str = "") -> None:
        self.code = str(code)
        self.message = message
        self.endpoint = endpoint
        super().__init__(f"OKX {endpoint} error {self.code}: {message}")


class OkxOrderRejected(OkxErrors, OrderRejected):
    """OKX refused the order (a code in ORDER_REJECTION_CODES); it was not
    placed."""


# Codes where OKX says the order was refused: parameters, instrument, size,
# price, margin and account rules. Any other code is not proof that nothing
# was placed, so it raises plain OkxErrors and the caller reconciles. In
# particular these stay out, because the order may exist or still be in
# flight: 51149 (the order timed out; neither success nor failure), 51016
# (the client order id already exists) and 51784 (that id is still being
# processed), and the 50xxx service, auth and busy codes.
ORDER_REJECTION_CODES = frozenset(
    {
        "51000",  # parameter error
        "51001",  # instrument does not exist
        "51004",  # amount exceeds the tier limit
        "51005",  # amount exceeds the limit
        "51006",  # price outside the price limit
        "51007",  # below one contract
        "51008",  # insufficient balance or margin
        "51009",  # order placement blocked by the platform
        "51010",  # account level too low
        "51020",  # below the minimum order amount
        "51024",  # trading account blocked
        "51027",  # contract expired
        "51028",  # contract under delivery
        "51100",  # below the minimum tradable amount
        "51101",  # exceeds the maximum pending order amount
        "51112",  # close order larger than the available position
        "51119",  # insufficient balance
        "51120",  # quantity below the minimum
        "51121",  # quantity not a multiple of the lot size
        "51122",  # price below the minimum price
        "51127",  # available margin is zero
        "51131",  # insufficient balance
        "51150",  # amount or price precision exceeds the limit
        "51202",  # market order exceeds the maximum amount
        "51250",  # algo order price out of range
        "51252",  # algo order amount out of range
        "51261",  # exceeds the pending stop order limit
        "51277",  # take profit trigger price vs last price
        "51278",  # stop loss trigger price vs last price
        "51279",  # take profit trigger price vs last price
        "51280",  # stop loss trigger price vs last price
    }
)


def is_order_rejection(exc: OkxErrors) -> bool:
    return exc.code in ORDER_REJECTION_CODES


class OkxAccountErrors(OkxErrors):
    """The OKX account setup cannot be used: binbot needs net (one-way)
    position mode. Change it in the OKX app; retrying does not help."""

    def __init__(self, message: str) -> None:
        super().__init__("account", message, "verify_account")


# Codes that callers treat as "the exchange does not know this object".
ORDER_NOT_FOUND_CODES = frozenset({"51603"})
ALGO_NOT_FOUND_CODES = frozenset({"51603", "51000"})
