"""Injected clocks (NFR-10). Code outside this package never reads the wall clock directly."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


class Clock(Protocol):
    """Source of the current time. Always timezone-aware UTC."""

    def now(self) -> datetime: ...


class WallClock:
    """Real time, used in paper and live modes."""

    def now(self) -> datetime:
        return datetime.now(UTC)


class SimClock:
    """Manually advanced clock for backtests and tests."""

    def __init__(self, start: datetime) -> None:
        if start.tzinfo is None:
            raise ValueError("SimClock needs a timezone-aware start time")
        self._now = start.astimezone(UTC)

    def now(self) -> datetime:
        return self._now

    def advance(self, delta: timedelta) -> None:
        if delta < timedelta(0):
            raise ValueError("time cannot move backwards")
        self._now += delta

    def set(self, when: datetime) -> None:
        if when.tzinfo is None:
            raise ValueError("SimClock needs timezone-aware times")
        when = when.astimezone(UTC)
        if when < self._now:
            raise ValueError("time cannot move backwards")
        self._now = when


__all__ = ["IST", "Clock", "SimClock", "WallClock"]
