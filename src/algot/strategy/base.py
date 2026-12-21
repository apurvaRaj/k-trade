"""Shared strategy types: per-instrument day context, session clock helpers, protocol."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Protocol

from algot.domain.types import Bar, EntryProposal, Side
from algot.marketdata.bars import UNUSABLE

SPEC_VERSION = "1.3"
SESSION_OPEN = time(9, 15)
SESSION_BARS = 375  # 09:15 to 15:29 bar starts; the longest session (spec v1.1 section 2)

# Frozen common values (spec section 9.2).
ENTRY_CHASE = 0.001
BAND_DISTANCE = 0.02
TIME_EXIT = {Side.LONG: time(15, 0), Side.SHORT: time(14, 50)}
RVOL_LOOKBACK = 14
RVOL_MIN_SESSIONS = 12
STOP_LIMIT_MIN_OFFSET = 0.005
STOP_LIMIT_ATR_FRACTION = 0.1


def bar_index(ts: datetime) -> int:
    """Minute index of a bar in the session: 09:15 -> 0."""
    return (ts.hour * 60 + ts.minute) - (SESSION_OPEN.hour * 60 + SESSION_OPEN.minute)


def index_time(idx: int) -> time:
    total = SESSION_OPEN.hour * 60 + SESSION_OPEN.minute + idx
    return time(total // 60, total % 60)


def close_index(close_at: time) -> int:
    """Index of the bar that closes at ``close_at`` (it starts one minute earlier)."""
    return (
        (close_at.hour * 60 + close_at.minute) - (SESSION_OPEN.hour * 60 + SESSION_OPEN.minute) - 1
    )


def usable(bar: Bar | None) -> bool:
    return bar is not None and not (bar.flags & UNUSABLE)


def bar_close_ts(bar: Bar) -> datetime:
    return bar.ts + timedelta(minutes=1)


@dataclass(frozen=True, slots=True)
class InstrumentDay:
    """What a strategy may know about one instrument before 09:15 (point in time)."""

    token: int
    symbol: str
    tick_paise: int
    prev_close: float  # adjusted
    atr: float  # Wilder ATR14d in rupees, up to the previous session
    rvol_baseline: Sequence[float] | None  # mean cumulative volume per bar index, 14 sessions
    band_low: float
    band_high: float
    short_eligible: bool
    band_fixed: bool = False  # a FIXED NSE band; "No Band" (dynamic) stocks have no hard limit
    # Multi-strategy v0.1 only (None for ORB and VWAP): previous session's range and the
    # mean cumulative volume per bar index over the previous 20 sessions.
    prev_high: float | None = None
    prev_low: float | None = None
    vol_baseline_20: Sequence[float] | None = None
    # Spec v1.4 only (None elsewhere): 50-session simple average of daily closes up to the
    # previous session, the same average 10 sessions earlier, and the smallest stop distance
    # (fraction of price) the cost floor allows for this instrument's bucket.
    sma50: float | None = None
    sma50_lag10: float | None = None
    cost_floor_pct: float | None = None

    @property
    def tick(self) -> float:
        return self.tick_paise / 100

    @property
    def atr_pct(self) -> float:
        return self.atr / self.prev_close

    def stop_limit_offset(self) -> float:
        return max(STOP_LIMIT_MIN_OFFSET, STOP_LIMIT_ATR_FRACTION * self.atr_pct)

    def band_ok(self, price: float) -> bool:
        return (
            price - self.band_low >= BAND_DISTANCE * price
            and self.band_high - price >= BAND_DISTANCE * price
        )


class Strategy(Protocol):
    """A strategy for one side of one family with one parameter set."""

    family: str
    version: str
    side: Side
    skips: Counter[str]

    def start_day(self, day: date, instruments: Mapping[int, InstrumentDay]) -> None: ...

    def on_bar_close(
        self, ts: datetime, bars: Mapping[int, Bar], index_bar: Bar | None
    ) -> list[EntryProposal]: ...


__all__ = [
    "BAND_DISTANCE",
    "ENTRY_CHASE",
    "RVOL_LOOKBACK",
    "RVOL_MIN_SESSIONS",
    "SESSION_BARS",
    "SESSION_OPEN",
    "SPEC_VERSION",
    "TIME_EXIT",
    "InstrumentDay",
    "Strategy",
    "bar_close_ts",
    "bar_index",
    "close_index",
    "index_time",
    "usable",
]
