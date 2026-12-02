"""Live KuCoin futures market snapshot returned by binbot's charts endpoint."""

from typing import Any

from pydantic import BaseModel


class MarketObservation(BaseModel):
    """One market source, with either its data or the reason it is missing."""

    observed_at: float
    data: Any = None
    error: str | None = None


class FuturesMarketSnapshot(BaseModel):
    """Contract, book, trades and candles for one symbol, keyed by source name."""

    symbol: str
    captured_at: float
    sources: dict[str, MarketObservation]
