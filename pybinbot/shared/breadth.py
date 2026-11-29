"""Compatibility exports; import strategy calculations from pybinbot.strategy.breadth."""

from pybinbot.strategy.breadth import (
    DEFAULT_BREADTH_EXTENSION_THRESHOLD,
    DEFAULT_BREADTH_FAST_EMA_SPAN,
    DEFAULT_MIN_BREADTH_HISTORY,
    DEFAULT_MIN_TREND_HISTORY,
    DEFAULT_TREND_EMA_SPAN,
    breadth_momentum_reversal,
    btc_trend_confirms,
)

__all__ = [
    "DEFAULT_BREADTH_EXTENSION_THRESHOLD",
    "DEFAULT_BREADTH_FAST_EMA_SPAN",
    "DEFAULT_MIN_BREADTH_HISTORY",
    "DEFAULT_MIN_TREND_HISTORY",
    "DEFAULT_TREND_EMA_SPAN",
    "breadth_momentum_reversal",
    "btc_trend_confirms",
]
