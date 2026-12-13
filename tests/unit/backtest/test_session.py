"""Session length per instrument-day from the NSE calendar (spec v1.1 section 2)."""

from __future__ import annotations

from datetime import date, time

import pytest

from algot.backtest.session import last_bar_start, session_bars

pytestmark = pytest.mark.req("FR-01")

IN_WINDOW, AFTER, BEFORE = date(2026, 9, 1), date(2026, 12, 7), date(2026, 7, 31)


def test_fo_stocks_have_360_bars_in_the_closing_auction_window() -> None:
    assert session_bars(IN_WINDOW, True) == 360
    assert last_bar_start(IN_WINDOW, True) == time(15, 14)
    assert session_bars(date(2026, 8, 3), True) == 360
    assert session_bars(date(2026, 12, 4), True) == 360


@pytest.mark.parametrize(
    ("day", "fo"),
    [
        (IN_WINDOW, False),
        (IN_WINDOW, None),
        (AFTER, True),
        (BEFORE, True),
        (date(2025, 9, 1), True),
    ],
)
def test_every_other_instrument_day_has_375_bars(day: date, fo: bool | None) -> None:
    assert session_bars(day, fo) == 375
    assert last_bar_start(day, fo) == time(15, 29)
