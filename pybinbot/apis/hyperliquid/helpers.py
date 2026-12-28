"""Stateless helpers that only the Hyperliquid client needs."""

from collections import Counter
from decimal import Decimal
from itertools import groupby

from pybinbot.models.futures_exchange import Fill
from pybinbot.shared.enums import OrderSide


def dex_of(symbol: str) -> str:
    """The perp DEX of a coin name: "" for the main DEX, "xyz" for xyz:TSLA."""
    return symbol.split(":", 1)[0] if ":" in symbol else ""


def side_from_code(value: str) -> OrderSide:
    """Hyperliquid writes B for a buy and A (ask) for a sell."""
    return OrderSide.buy if value == "B" else OrderSide.sell


def first_position_pnl(fills: list[Fill]) -> float:
    """Closed price P&L less fees of the first position that `fills` show
    opening, from a flat account or by a reversal.

    Fills of one millisecond have no known order, so they are read as a group:
    only a fill that starts flat, ends flat or reverses marks a boundary, and
    the sign of each other fill's starting size says which side of it the fill
    is on. A group with two boundaries is rejected. A reversing fill splits
    its fee by size; its closed P&L belongs to the position it closes.

    Raises ValueError when no position opens, when a group has two boundaries,
    or when starting sizes show that fills are missing.
    """
    position: Decimal | None = None  # None until the position opens
    total = 0.0
    for time, group in groupby(
        sorted(fills, key=lambda fill: fill.time), key=lambda fill: fill.time
    ):
        rows: list[tuple[Fill, Decimal, Decimal]] = []  # fill, start, end
        for fill in group:
            if fill.start_position is None or fill.closed_pnl is None:
                raise ValueError(
                    f"Hyperliquid sent no startPosition or closedPnl for fill "
                    f"{fill.trade_id}"
                )
            start = Decimal(str(fill.start_position))
            size = Decimal(str(fill.size))
            rows.append(
                (fill, start, start + (size if fill.side == OrderSide.buy else -size))
            )
        boundaries = [row for row in rows if row[1] * row[2] <= 0]
        if len(boundaries) > 1:
            raise ValueError(f"Hyperliquid fills at {time} have no known order")
        boundary = boundaries[0] if boundaries else None
        others = [row for row in rows if row is not boundary]

        if position is None:
            # Skip exposure from before the lookup until a position opens.
            if boundary is None or boundary[2] == 0:
                continue
            fill, start, begin = boundary
            side = others if start == 0 else [r for r in others if r[1] * begin > 0]
            end = begin + sum(after - before for _, before, after in side)
            total -= fill.fee * float(abs(begin) / Decimal(str(fill.size)))
        else:
            begin = position
            if boundary is None:
                side = others
                end = begin + sum(after - before for _, before, after in side)
            else:
                fill, end, after = boundary
                side = others if after == 0 else [r for r in others if r[1] * begin > 0]
                closed = fill.closed_pnl or 0
                total += closed - fill.fee * float(abs(end) / Decimal(str(fill.size)))

        # Each size that a fill starts from must be where another fill, or the
        # group itself, arrived. A boundary that starts flat cannot close.
        starts = Counter(before for _, before, _ in side) + Counter([end])
        arrivals = Counter(after for _, _, after in side) + Counter([begin])
        if starts != arrivals or (position is not None and boundary and end == 0):
            raise ValueError(
                f"Hyperliquid fills do not cover the position: a gap before {time}"
            )
        total += sum((row[0].closed_pnl or 0) - row[0].fee for row in side)
        if position is not None and boundary:
            return total
        position = end
    if position is None:
        raise ValueError("Hyperliquid fills show no position that opens")
    return total
