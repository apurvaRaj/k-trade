"""Domain types shared by strategies, risk, the backtester and (from M4) the engine.

Prices inside the decision path are floats in rupees for speed; every price that becomes an
order is rounded to the instrument's tick in integer paise first (``ticks``), so order prices
are exact. Persistence converts to NUMERIC at the boundary.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time
from enum import StrEnum
from typing import Any


class Side(StrEnum):
    LONG = "LONG"
    SHORT = "SHORT"

    @property
    def sign(self) -> int:
        return 1 if self is Side.LONG else -1


class Label(StrEnum):
    """Evidence label for a historical filter (spec section 3.1)."""

    VERIFIED = "verified"
    ESTIMATED = "estimated"


@dataclass(frozen=True, slots=True)
class Bar:
    """A closed 1-minute bar labelled by its start time (IST-aware ``ts``)."""

    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int
    flags: int = 0

    @property
    def minute(self) -> time:
        return self.ts.time()


@dataclass(frozen=True, slots=True)
class DailyBar:
    day: date
    open: float
    high: float
    low: float
    close: float
    volume: int


@dataclass(frozen=True, slots=True)
class ExitPlan:
    """Extra exits on closed bars (spec v1.4 section 4). R is the proposal's risk per share.

    ``fail_bars`` and ``fail_r``: quick-failure exit. If no bar close within ``fail_bars``
    bars of the entry fill has reached ref + fail_r x R in the trade's favour, leave on the
    next bar. ``trail_start_r`` and ``trail_r``: once a close has reached ref + trail_start_r
    x R, leave on the next bar when a close is trail_r x R or more behind the best close.
    """

    fail_bars: int | None = None
    fail_r: float = 0.0
    trail_start_r: float | None = None
    trail_r: float = 0.0


@dataclass(frozen=True, slots=True)
class EntryProposal:
    """What a strategy asks for. It never carries money or quantity: risk sizes it."""

    family: str
    token: int
    side: Side
    signal_ts: datetime  # start time of the signal bar
    ref_price: float  # signal-bar close (entry reference, spec section 2)
    limit_price: float  # tick-rounded marketable limit (0.10% chase)
    stop_trigger: float  # tick-rounded initial stop
    stop_limit: float  # tick-rounded stop-limit price
    target: float | None  # price that a bar must close beyond; None = no target
    time_exit: time  # time exit: the bar closing at this time triggers it
    priority: float  # higher first (RVOL)
    features: dict[str, Any] = field(default_factory=dict)
    exit_plan: ExitPlan | None = None  # spec v1.4 families only; None = v1.2/v1.3 exits

    @property
    def risk_per_share(self) -> float:
        return abs(self.ref_price - self.stop_trigger)


__all__ = ["Bar", "DailyBar", "EntryProposal", "ExitPlan", "Label", "Side"]
