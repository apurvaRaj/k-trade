"""NSE calendar file: holidays, weekends, special and Muhurat sessions (FR-01)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from typing import Any

import pytest

from algot.marketdata.calendar import CalendarError, NseCalendar, SessionDay

pytestmark = pytest.mark.req("FR-01")


@pytest.fixture(scope="module")
def cal() -> NseCalendar:
    return NseCalendar.load()


def test_2026_has_the_fifteen_weekday_holidays_of_the_nse_circular(cal: NseCalendar) -> None:
    holidays = [
        d.trade_date
        for d in cal.days(date(2026, 1, 1), date(2026, 12, 31))
        if d.session_type == "HOLIDAY" and d.trade_date.weekday() < 5
    ]
    assert len(holidays) == 15
    assert date(2026, 3, 3) in holidays  # Holi
    assert date(2026, 11, 10) in holidays  # Diwali Balipratipada


def test_normal_day_has_375_minutes_from_0915_ist(cal: NseCalendar) -> None:
    day = cal.day(date(2026, 12, 7))
    assert day.session_type == "NORMAL"
    minutes = day.minutes()
    assert len(minutes) == 375
    assert minutes[0] == datetime(2026, 12, 7, 3, 45, tzinfo=UTC)
    assert minutes[-1] == datetime(2026, 12, 7, 9, 59, tzinfo=UTC)


def test_weekend_is_closed_unless_a_special_session(cal: NseCalendar) -> None:
    assert not cal.day(date(2026, 12, 5)).is_trading
    budget = cal.day(date(2026, 2, 1))  # Sunday budget session
    assert budget.session_type == "SPECIAL"
    assert len(budget.minutes()) == 375


def test_muhurat_session_hours_and_exclusion_from_research_days(cal: NseCalendar) -> None:
    m = cal.day(date(2024, 11, 1))
    assert m.session_type == "MUHURAT"
    assert (m.open_time, m.close_time) == (time(18, 0), time(19, 0))
    assert date(2024, 11, 1) not in cal.trading_days(date(2024, 10, 28), date(2024, 11, 4))
    assert date(2024, 11, 1) in cal.trading_days(
        date(2024, 10, 28), date(2024, 11, 4), include_muhurat=True
    )


def test_special_session_break_minutes_are_not_expected(cal: NseCalendar) -> None:
    dr = cal.day(date(2024, 3, 2))
    assert len(dr.minutes()) == 45 + 60  # 09:15-10:00 and 11:30-12:30


def test_previous_trading_day_skips_weekends_and_holidays(cal: NseCalendar) -> None:
    assert cal.previous_trading_day(date(2026, 3, 4)) == date(2026, 3, 2)  # Holi on 3 Mar
    assert cal.previous_trading_day(date(2026, 12, 7)) == date(2026, 12, 4)


def test_year_outside_the_file_is_refused(cal: NseCalendar) -> None:
    with pytest.raises(CalendarError, match="2031"):
        cal.day(date(2031, 1, 2))


@pytest.mark.parametrize(
    ("data", "match"),
    [
        (
            {
                "normal_hours": {"open": "09:15", "close": "15:30"},
                "years": {2026: {"holidays": {date(2026, 12, 5): "Saturday"}}},
            },
            "weekend",
        ),
        (
            {
                "normal_hours": {"open": "09:15", "close": "15:30"},
                "years": {2026: {"holidays": {date(2025, 12, 1): "wrong year"}}},
            },
            "not a date in",
        ),
        (
            {
                "normal_hours": {"open": "09:15", "close": "15:30"},
                "years": {
                    2026: {
                        "sessions": [
                            {
                                "date": date(2026, 1, 3),
                                "type": "X",
                                "open": "09:15",
                                "close": "10:00",
                            }
                        ]
                    }
                },
            },
            "SPECIAL",
        ),
        ({"years": {}}, "malformed"),
    ],
)
def test_malformed_calendar_is_refused(data: dict[str, Any], match: str) -> None:
    with pytest.raises(CalendarError, match=match):
        NseCalendar(data)


def test_holiday_has_no_session_times() -> None:
    with pytest.raises(CalendarError):
        SessionDay(date(2026, 1, 26), "HOLIDAY", None, None).open_at()
    with pytest.raises(CalendarError):
        SessionDay(date(2026, 1, 26), "HOLIDAY", None, None).close_at()
    assert SessionDay(date(2026, 1, 26), "HOLIDAY", None, None).minutes() == []
