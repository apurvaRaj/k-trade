"""Position from signed executions (addendum P0-02, A-POSITION-FROM-EXECUTIONS).

Net quantity is always the sum of signed execution quantities (buys positive). Average entry
and realised P&L use average cost: a fill that adds to the position moves the average; a
fill that reduces it realises (exit - average) x quantity in the position's direction; a fill
that crosses zero closes the old position and opens the excess at the fill price (REVERSED).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

ZERO = Decimal(0)
PAISE = Decimal("0.01")


@dataclass(frozen=True, slots=True)
class Fill:
    signed_qty: int
    price: Decimal
    charges: Decimal = ZERO


@dataclass(frozen=True, slots=True)
class PositionBook:
    net_qty: int
    max_entered_qty: int
    avg_entry: Decimal | None
    realised_pnl: Decimal
    charges: Decimal

    @property
    def net_pnl(self) -> Decimal:
        return (self.realised_pnl - self.charges).quantize(PAISE)

    def unrealised(self, mark: Decimal) -> Decimal:
        if self.net_qty == 0 or self.avg_entry is None:
            return ZERO
        return (mark - self.avg_entry) * self.net_qty


def book(fills: Iterable[Fill], *, intended_sign: int) -> PositionBook:
    """Fold executions in order into a position book. ``intended_sign`` is +1 long, -1 short;
    ``max_entered_qty`` counts the largest absolute quantity held in that direction."""
    if intended_sign not in (1, -1):
        raise ValueError("intended_sign must be +1 or -1")
    net = 0
    avg: Decimal | None = None
    realised = ZERO
    charges = ZERO
    max_entered = 0
    for f in fills:
        if f.signed_qty == 0:
            raise ValueError("an execution has a non-zero quantity")
        charges += f.charges
        if net == 0 or (net > 0) == (f.signed_qty > 0):
            # opening or adding
            assert avg is not None or net == 0  # noqa: S101 - invariant of the fold
            total = abs(net) + abs(f.signed_qty)
            avg = f.price if avg is None else (avg * abs(net) + f.price * abs(f.signed_qty)) / total
            net += f.signed_qty
        else:
            assert avg is not None  # noqa: S101 - a non-zero position has an average
            closing = min(abs(net), abs(f.signed_qty))
            direction = 1 if net > 0 else -1
            realised += (f.price - avg) * closing * direction
            net += f.signed_qty
            if net == 0:
                avg = None
            elif (net > 0) != (direction > 0):
                avg = f.price  # crossed zero: the excess opened at this price
        if net * intended_sign > 0:
            max_entered = max(max_entered, abs(net))
    return PositionBook(
        net_qty=net,
        max_entered_qty=max_entered,
        avg_entry=None if avg is None else avg.quantize(Decimal("0.0001")),
        realised_pnl=realised.quantize(PAISE),
        charges=charges.quantize(PAISE),
    )


__all__ = ["Fill", "PositionBook", "book"]
