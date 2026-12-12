"""NSE trading calendar: which days trade, and the session hours of each (FR-01).

The calendar is a reviewed data file (``nse_calendar.yaml``), not scraped: NSE publishes one
circular a year plus occasional notices, and a wrong holiday silently corrupts the
completeness report. ``sync_calendar`` writes it into ``trading_calendar`` (and special-session
breaks into ``market_halts``) idempotently.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import Connection, delete, select
from sqlalchemy.dialects.postgresql import insert

from algot.clock import IST
from algot.persistence.models import MarketHalt, TradingCalendar, table_of

CALENDAR_FILE = Path(__file__).with_name("nse_calendar.yaml")
CALENDAR_SOURCE = "nse_calendar"


class CalendarError(Exception):
    """The calendar file is malformed, or a date outside its years was asked for."""


# Stock groups for dated session rules. FO: cash stocks with derivatives contracts, the stocks
# NSE's closing auction session (CAS) covers. ALL: every other cash stock.
GROUPS = ("ALL", "FO")


@dataclass(frozen=True, slots=True)
class CloseRule:
    """A dated change to a group's continuous-trading close on NORMAL sessions (NSE CAS).

    ``close`` ends continuous trading (the last 1-minute bar starts a minute earlier);
    ``auction`` is the closing auction window after it, where no 1-minute bars are expected.
    """

    group: str
    start: date
    end: date | None  # inclusive; None = until further notice
    close: time
    auction: tuple[time, time] | None
    source: str

    def covers(self, d: date) -> bool:
        return self.start <= d and (self.end is None or d <= self.end)


@dataclass(frozen=True, slots=True)
class SessionDay:
    trade_date: date
    session_type: str  # NORMAL, HOLIDAY, SPECIAL, MUHURAT; weekends without a session: HOLIDAY
    open_time: time | None
    close_time: time | None
    note: str | None = None
    breaks: tuple[tuple[time, time], ...] = ()
    auction: tuple[time, time] | None = None  # closing auction after close_time (CAS)

    @property
    def is_trading(self) -> bool:
        return self.session_type != "HOLIDAY"

    def open_at(self) -> datetime:
        if self.open_time is None:
            raise CalendarError(f"{self.trade_date} has no session")
        return datetime.combine(self.trade_date, self.open_time, IST).astimezone(UTC)

    def close_at(self) -> datetime:
        if self.close_time is None:
            raise CalendarError(f"{self.trade_date} has no session")
        return datetime.combine(self.trade_date, self.close_time, IST).astimezone(UTC)

    def minutes(self) -> list[datetime]:
        """Every 1-minute bar start of the session (UTC), breaks excluded."""
        if not self.is_trading:
            return []
        out, m, end = [], self.open_at(), self.close_at()
        breaks = [
            (
                datetime.combine(self.trade_date, a, IST).astimezone(UTC),
                datetime.combine(self.trade_date, b, IST).astimezone(UTC),
            )
            for a, b in self.breaks
        ]
        while m < end:
            if not any(a <= m < b for a, b in breaks):
                out.append(m)
            m += timedelta(minutes=1)
        return out

    def for_group(self, group: str, rules: Sequence[CloseRule]) -> SessionDay:
        """This session as a stock of ``group`` trades it: a NORMAL session takes the close and
        closing auction of the group's rule for the date. Special and Muhurat sessions keep
        their listed hours (NSE sets their auction offsets separately; not modelled)."""
        if group not in GROUPS:
            raise CalendarError(f"unknown stock group {group!r}; use one of {GROUPS}")
        if self.session_type != "NORMAL":
            return self
        for r in rules:
            if r.group == group and r.covers(self.trade_date):
                return replace(self, close_time=r.close, auction=r.auction)
        return self


def _t(value: str) -> time:
    return time.fromisoformat(value)


def _close_rule(spec: dict[str, Any], normal_close: time) -> CloseRule:
    start, end = spec["from"], spec.get("to")
    if not isinstance(start, date) or not (end is None or isinstance(end, date)):
        raise CalendarError(f"close rule {spec!r}: from/to must be dates")
    if end is not None and end < start:
        raise CalendarError(f"close rule from {start}: 'to' is before 'from'")
    group = spec["group"]
    if group not in GROUPS:
        raise CalendarError(f"close rule from {start}: group must be one of {GROUPS}")
    close = _t(spec["close"])
    if close > normal_close:
        raise CalendarError(f"close rule from {start}: close {close} is after the normal close")
    auction = None
    if spec.get("auction"):
        a, b = (_t(x) for x in spec["auction"])
        if not close <= a < b:
            raise CalendarError(f"close rule from {start}: auction must start at or after close")
        auction = (a, b)
    return CloseRule(group, start, end, close, auction, str(spec["source"]))


class NseCalendar:
    def __init__(self, data: dict[str, Any]) -> None:
        try:
            hours = data["normal_hours"]
            self._normal = (_t(hours["open"]), _t(hours["close"]))
            self._years: set[int] = set()
            self._holidays: dict[date, str] = {}
            self._sessions: dict[date, SessionDay] = {}
            for year, spec in data["years"].items():
                self._years.add(int(year))
                for d, note in (spec.get("holidays") or {}).items():
                    if not isinstance(d, date) or d.year != int(year):
                        raise CalendarError(f"holiday {d!r} is not a date in {year}")
                    if d.weekday() >= 5:
                        raise CalendarError(f"holiday {d} falls on a weekend; list weekdays only")
                    self._holidays[d] = str(note)
                for s in spec.get("sessions") or []:
                    d = s["date"]
                    if s["type"] not in ("SPECIAL", "MUHURAT"):
                        raise CalendarError(f"session {d}: type must be SPECIAL or MUHURAT")
                    self._sessions[d] = SessionDay(
                        trade_date=d,
                        session_type=s["type"],
                        open_time=_t(s["open"]),
                        close_time=_t(s["close"]),
                        note=s.get("note"),
                        breaks=tuple((_t(a), _t(b)) for a, b in s.get("breaks") or []),
                    )
            self.close_rules: tuple[CloseRule, ...] = tuple(
                _close_rule(r, self._normal[1]) for r in data.get("close_rules") or []
            )
            for g in GROUPS:
                spans = sorted((r.start, r.end) for r in self.close_rules if r.group == g)
                for (_, end), (start, _) in itertools.pairwise(spans):
                    if end is None or end >= start:
                        raise CalendarError(f"close rules for group {g} overlap at {start}")
        except (KeyError, TypeError, ValueError) as exc:
            raise CalendarError(f"malformed calendar: {exc}") from exc

    @classmethod
    def load(cls, path: Path = CALENDAR_FILE) -> NseCalendar:
        return cls(yaml.safe_load(path.read_text(encoding="utf-8")))

    @property
    def years(self) -> list[int]:
        return sorted(self._years)

    def day(self, d: date, group: str = "ALL") -> SessionDay:
        return self._day(d).for_group(group, self.close_rules)

    def _day(self, d: date) -> SessionDay:
        if d.year not in self._years:
            raise CalendarError(f"{d.year} is not in the NSE calendar file; add its circular")
        if d in self._sessions:
            return self._sessions[d]
        if d.weekday() >= 5:
            return SessionDay(d, "HOLIDAY", None, None, "weekend")
        if d in self._holidays:
            return SessionDay(d, "HOLIDAY", None, None, self._holidays[d])
        return SessionDay(d, "NORMAL", *self._normal)

    def days(self, start: date, end: date, group: str = "ALL") -> Iterator[SessionDay]:
        d = start
        while d <= end:
            yield self.day(d, group)
            d += timedelta(days=1)

    def trading_days(self, start: date, end: date, *, include_muhurat: bool = False) -> list[date]:
        return [
            s.trade_date
            for s in self.days(start, end)
            if s.is_trading and (include_muhurat or s.session_type != "MUHURAT")
        ]

    def previous_trading_day(self, d: date) -> date:
        p = d - timedelta(days=1)
        while not self.day(p).is_trading or self.day(p).session_type == "MUHURAT":
            p -= timedelta(days=1)
        return p


def sync_calendar(conn: Connection, cal: NseCalendar) -> int:
    """Upsert every day of the file's years into trading_calendar. Returns rows written."""
    rows = []
    for year in cal.years:
        for s in cal.days(date(year, 1, 1), date(year, 12, 31)):
            rows.append(
                {
                    "trade_date": s.trade_date,
                    "session_type": s.session_type,
                    "open_time": s.open_time,
                    "close_time": s.close_time,
                    "note": s.note,
                }
            )
    stmt = insert(TradingCalendar).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=[TradingCalendar.trade_date],
        set_={k: stmt.excluded[k] for k in ("session_type", "open_time", "close_time", "note")},
    )
    conn.execute(stmt)
    conn.execute(delete(MarketHalt).where(MarketHalt.source == CALENDAR_SOURCE))
    for year in cal.years:
        for s in cal.days(date(year, 1, 1), date(year, 12, 31)):
            for a, b in s.breaks:
                conn.execute(
                    insert(MarketHalt).values(
                        instrument_token=None,
                        kind="HALT",
                        start_ts=datetime.combine(s.trade_date, a, IST),
                        end_ts=datetime.combine(s.trade_date, b, IST),
                        source=CALENDAR_SOURCE,
                        note=f"special-session break: {s.note}",
                    )
                )
    return len(rows)


def load_session_days(conn: Connection, start: date, end: date) -> dict[date, SessionDay]:
    """Session days from the database (the synced calendar), for jobs and reports."""
    t = table_of(TradingCalendar)
    rows = conn.execute(select(t).where(t.c.trade_date.between(start, end))).all()
    return {
        r.trade_date: SessionDay(r.trade_date, r.session_type, r.open_time, r.close_time, r.note)
        for r in rows
    }
