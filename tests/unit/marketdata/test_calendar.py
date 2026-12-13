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


def test_2026_has_the_circulars_fifteen_weekday_holidays_plus_15_jan(cal: NseCalendar) -> None:
    holidays = [
        d.trade_date
        for d in cal.days(date(2026, 1, 1), date(2026, 12, 31))
        if d.session_type == "HOLIDAY" and d.trade_date.weekday() < 5
    ]
    assert len(holidays) == 16  # 15 from the annual circular, 15 Jan added later
    assert date(2026, 1, 15) in holidays  # Maharashtra municipal elections (CMTR72260)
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


# ---------------------------------------------------------------- closing auction (CAS)


def test_fo_stocks_close_continuous_trading_at_1515_from_3_aug_to_4_dec_2026(
    cal: NseCalendar,
) -> None:
    for d in (date(2026, 8, 3), date(2026, 12, 4)):
        fo = cal.day(d, "FO")
        minutes = fo.minutes()
        assert len(minutes) == 360
        assert minutes[-1] == datetime(d.year, d.month, d.day, 9, 44, tzinfo=UTC)  # 15:14 IST
        assert fo.auction == (time(15, 15), time(15, 35))
        assert len(cal.day(d).minutes()) == 375  # non-F&O stocks unchanged
        assert cal.day(d).auction is None


def test_fo_stocks_return_to_1530_with_a_1530_to_1540_auction_from_7_dec_2026(
    cal: NseCalendar,
) -> None:
    fo = cal.day(date(2026, 12, 7), "FO")
    assert len(fo.minutes()) == 375
    assert fo.auction == (time(15, 30), time(15, 40))
    before = cal.day(date(2026, 7, 31), "FO")
    assert len(before.minutes()) == 375
    assert before.auction is None


def test_special_and_muhurat_sessions_keep_their_listed_hours_for_fo(cal: NseCalendar) -> None:
    muhurat = cal.day(date(2026, 11, 8), "FO")
    assert (muhurat.close_time, muhurat.auction) == (time(15, 15), None)
    assert not cal.day(date(2026, 11, 10), "FO").is_trading  # holiday inside the window


def test_unknown_group_is_refused(cal: NseCalendar) -> None:
    with pytest.raises(CalendarError, match="group"):
        cal.day(date(2026, 12, 7), "SME")


_BASE: dict[str, Any] = {"normal_hours": {"open": "09:15", "close": "15:30"}, "years": {}}


def _rule(**kw: Any) -> dict[str, Any]:
    return {"group": "FO", "from": date(2026, 8, 3), "close": "15:15", "source": "test", **kw}


@pytest.mark.parametrize(
    ("rules", "match"),
    [
        ([_rule(close="15:45")], "after the normal close"),
        ([_rule(auction=["15:10", "15:35"])], "auction must start"),
        ([_rule(group="SME")], "group must be"),
        ([_rule(to=date(2026, 8, 1))], "before 'from'"),
        ([_rule(**{"from": "2026-08-03"})], "must be dates"),
        ([_rule(), _rule(**{"from": date(2026, 12, 7)})], "overlap"),
        ([_rule(to=date(2026, 12, 7)), _rule(**{"from": date(2026, 12, 7)})], "overlap"),
    ],
)
def test_malformed_close_rules_are_refused(rules: list[dict[str, Any]], match: str) -> None:
    with pytest.raises(CalendarError, match=match):
        NseCalendar({**_BASE, "close_rules": rules})


def test_rules_of_one_group_do_not_touch_another() -> None:
    cal = NseCalendar(
        {
            "normal_hours": {"open": "09:15", "close": "15:30"},
            "years": {2026: {}},
            "close_rules": [_rule(to=date(2026, 12, 4), auction=["15:15", "15:35"])],
        }
    )
    assert len(cal.day(date(2026, 9, 1), "FO").minutes()) == 360
    assert len(cal.day(date(2026, 9, 1), "ALL").minutes()) == 375
    assert len(cal.day(date(2026, 12, 7), "FO").minutes()) == 375
