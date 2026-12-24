"""Stateless helpers that only the Hyperliquid client needs."""

from pybinbot.shared.enums import OrderSide


def dex_of(symbol: str) -> str:
    """The perp DEX of a coin name: "" for the main DEX, "xyz" for xyz:TSLA."""
    return symbol.split(":", 1)[0] if ":" in symbol else ""


def side_from_code(value: str) -> OrderSide:
    """Hyperliquid writes B for a buy and A (ask) for a sell."""
    return OrderSide.buy if value == "B" else OrderSide.sell
