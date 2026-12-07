from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from algot.clock import IST, SimClock, WallClock


def test_wall_clock_is_utc_aware() -> None:
    now = WallClock().now()
    assert now.tzinfo is not None
    assert now.utcoffset() == timedelta(0)


def test_sim_clock_advances_and_never_goes_back() -> None:
    start = datetime(2026, 12, 7, 9, 15, tzinfo=IST)
    clock = SimClock(start)
    assert clock.now() == start
    assert clock.now().tzinfo == UTC
    clock.advance(timedelta(minutes=1))
    assert clock.now() == start + timedelta(minutes=1)
    clock.set(start + timedelta(minutes=5))
    assert clock.now() == start + timedelta(minutes=5)
    with pytest.raises(ValueError, match="backwards"):
        clock.advance(timedelta(seconds=-1))
    with pytest.raises(ValueError, match="backwards"):
        clock.set(start)


def test_sim_clock_rejects_naive_times() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        SimClock(datetime(2026, 12, 7, 9, 15))  # noqa: DTZ001
    clock = SimClock(datetime(2026, 12, 7, tzinfo=UTC))
    with pytest.raises(ValueError, match="timezone-aware"):
        clock.set(datetime(2026, 12, 8))  # noqa: DTZ001
