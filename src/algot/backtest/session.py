"""Session length per instrument-day (spec v1.1 section 2).

A session runs from 09:15 to the stock's continuous-trading close on that date, taken from the
reviewed NSE calendar's close rules: F&O stocks (NSE's closing-auction group) closed at 15:15
from 3 Aug to 4 Dec 2026, so their last bar was 15:14 (360 bars). Every other instrument-day
has the normal 375 bars. Auction minutes are never bars.
"""

from __future__ import annotations

import functools
from datetime import date, time

from algot.marketdata.calendar import CloseRule, NseCalendar
from algot.strategy.base import SESSION_BARS, SESSION_OPEN, index_time


@functools.cache
def _fo_rules() -> tuple[CloseRule, ...]:
    return tuple(r for r in NseCalendar.load().close_rules if r.group == "FO")


def session_bars(day: date, fo_member: bool | None) -> int:
    """Number of 1-minute bars in the session; at most SESSION_BARS."""
    if fo_member:
        for r in _fo_rules():
            if r.covers(day):
                minutes = (r.close.hour * 60 + r.close.minute) - (
                    SESSION_OPEN.hour * 60 + SESSION_OPEN.minute
                )
                return min(minutes, SESSION_BARS)
    return SESSION_BARS


def last_bar_start(day: date, fo_member: bool | None) -> time:
    """Start time of the session's last bar (15:29 normally, 15:14 for F&O stocks in the window)."""
    return index_time(session_bars(day, fo_member) - 1)


__all__ = ["last_bar_start", "session_bars"]
