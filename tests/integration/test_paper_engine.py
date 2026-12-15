"""The scheduled paper engine (M4c) on a simulated live feed: start-up, minute and end-of-day
reconciliation, operator commands, breakers, restart mid-session, and the day's schedule.

The feed below stands in for Kite's WebSocket: it moves a simulated clock to each tick's
time and waits until the engine has handled the tick, so a whole day runs in seconds and
the same way every time.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Engine, select, text

from algot.backtest.universe import DayUniverse, Member
from algot.broker.marketdata import FeedConnected, FeedEvent, FeedTick, FeedTicks
from algot.clock import IST, SimClock
from algot.domain.types import Bar, EntryProposal, Label, Side
from algot.engine.commands import CommandProcessor, command_status, submit_command
from algot.engine.daily import DayRefused, PaperDaemon, read_access_token
from algot.engine.session import _previous_day_blocked
from algot.marketdata.calendar import NseCalendar
from algot.persistence.audit import save_universe
from algot.persistence.models import Event, Order, OrderEvent, Reconciliation, table_of
from algot.risk.costs import Bucket
from algot.settings import Settings
from algot.strategy.base import InstrumentDay
from tests.integration.test_paper_session import TOKEN, Scripted, proposal

pytestmark = pytest.mark.db

STEP = timedelta(seconds=20)
DAYS = [date(2026, 12, d) for d in (23, 24, 28, 29, 30)]  # unused by other test files


def ist(day: date, hh: int, mm: int, ss: int = 0) -> datetime:
    return datetime.combine(day, time(hh, mm, ss), tzinfo=IST)


def day_bars(day: date, price: Callable[[int], float]) -> list[Bar]:
    start = ist(day, 9, 15)
    return [
        Bar(start + timedelta(minutes=i), price(i), price(i), price(i), price(i), 3000)
        for i in range(375)
    ]


def universe(day: date) -> DayUniverse:
    ctx = InstrumentDay(
        token=TOKEN,
        symbol="TESTSTK",
        tick_paise=5,
        prev_close=100.0,
        atr=4.0,
        rvol_baseline=None,
        band_low=80.0,
        band_high=120.0,
        short_eligible=True,
    )
    return DayUniverse(
        day,
        {TOKEN: Member(ctx, Bucket.A, 5e8, {"ban": Label.VERIFIED})},
        Counter({"price": 1}),
        {999_001: "price", 999_002: "not_fo_member"},
    )


class SimFeed:
    """Three ticks a minute (at :05, :25, :45) from 1-minute bars, on the simulated clock."""

    def __init__(
        self,
        clock: SimClock,
        bars: Sequence[Bar],
        until: datetime,
        *,
        stop_at: datetime | None = None,
        stop: asyncio.Event | None = None,
        silent: tuple[datetime, datetime] | None = None,
        hooks: dict[datetime, Callable[[], Awaitable[None]]] | None = None,
    ) -> None:
        self.clock = clock
        self.bars = bars
        self.until = until
        self.stop_at = stop_at
        self.stop = stop
        self.silent = silent
        self.hooks = dict(hooks or {})
        self.daemon: PaperDaemon | None = None

    async def _iteration(self) -> None:
        assert self.daemon is not None
        seen = self.daemon.iterations
        while self.daemon.iterations <= seen:  # noqa: ASYNC110 - polling the engine's counter
            await asyncio.sleep(0)

    async def _advance(self, at: datetime) -> None:
        while self.clock.now() < at:
            self.clock.set(min(at, self.clock.now() + STEP))
            await self._iteration()

    async def _hooks(self) -> None:
        for at in sorted(self.hooks):
            if self.clock.now() >= at:
                await self.hooks.pop(at)()

    async def events(self, tokens: Sequence[int]) -> AsyncIterator[FeedEvent]:
        assert self.daemon is not None
        yield FeedConnected(self.clock.now())
        cumulative = 0
        for bar in self.bars:
            for sec in (5, 25, 45):
                at = bar.ts + timedelta(seconds=sec)
                cumulative += bar.volume // 3
                if at <= self.clock.now():
                    continue
                if self.stop_at is not None and at >= self.stop_at:
                    await self._advance(self.stop_at)
                    assert self.stop is not None
                    self.stop.set()
                    await asyncio.Event().wait()
                if self.silent and self.silent[0] <= at < self.silent[1]:
                    await self._advance(at)
                    await self._hooks()
                    continue
                await self._advance(at)
                done = self.daemon.processed
                yield FeedTicks(
                    at, [FeedTick(TOKEN, Decimal(str(bar.close)), cumulative, at, at)], b""
                )
                while self.daemon.processed <= done:  # noqa: ASYNC110 - as above
                    await asyncio.sleep(0)
                await self._hooks()
        await self._advance(self.until)
        await asyncio.Event().wait()


@pytest.fixture
def db(migrated_db: Engine) -> Engine:
    with migrated_db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO instruments (instrument_token, exchange, tradingsymbol,"
                " instrument_type, segment, tick_size, lot_size, valid_from) VALUES"
                " (:t, 'NSE', 'TESTSTK', 'EQ', 'NSE', 0.05, 1, '2020-01-01')"
                " ON CONFLICT DO NOTHING"
            ),
            {"t": TOKEN},
        )
        for d in DAYS:
            conn.execute(
                text(
                    "INSERT INTO trading_calendar (trade_date, session_type, open_time,"
                    " close_time) VALUES (:d, 'NORMAL', '09:15', '15:30') ON CONFLICT DO NOTHING"
                ),
                {"d": d},
            )
    return migrated_db


async def _no_gate() -> None:
    return None


class LimiterTime:
    """The rate limiter's time: moves only when it waits, so limits apply without real waits."""

    def __init__(self) -> None:
        self.t = 0.0

    def monotonic(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.t += seconds
        await asyncio.sleep(0)


def make_daemon(
    db: Engine, settings: Settings, clock: SimClock, feed: SimFeed, strategy: Scripted
) -> PaperDaemon:
    lt = LimiterTime()
    daemon = PaperDaemon(
        settings,
        db,
        clock=clock,
        gate=_no_gate,
        feed_factory=lambda token: feed,
        access_token=lambda fresh_after: "paper-test-token",
        universe_loader=lambda d: (universe(d), None),
        strategies=lambda: [strategy],
        tick_seconds=0.001,
        limiter_time=(lt.monotonic, lt.sleep),
    )
    feed.daemon = daemon
    return daemon


STALL_SECONDS = 10.0  # real seconds without simulated progress before a day counts as stuck


async def run_day(daemon: PaperDaemon, day: date, stop: asyncio.Event) -> Any:
    """Run one simulated day, failing only if it stops making progress.

    A whole day takes 10-20 real seconds, more under coverage or a loaded machine, so a
    fixed deadline on the whole day failed intermittently in full runs. Progress is the
    simulated clock and the feed events handled; while either moves, the day is not stuck.
    """
    sd = NseCalendar.load().day(day, "FO")
    task = asyncio.create_task(daemon.run_day(day, sd, stop))
    last: tuple[datetime, int] | None = None
    while True:
        done, _ = await asyncio.wait({task}, timeout=STALL_SECONDS)
        if done:
            return task.result()
        progress = (daemon.clock.now(), daemon.processed)
        if progress == last:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            raise AssertionError(
                f"stuck at {daemon.clock.now()} it={daemon.iterations} ev={daemon.processed}"
            )
        last = progress


def events(db: Engine, types: Sequence[str], day: date) -> list[tuple[str, dict[str, Any]]]:
    ev = table_of(Event)
    with db.begin() as conn:
        rows = conn.execute(
            select(ev.c.type, ev.c.payload)
            .where(ev.c.type.in_(list(types)), ev.c.payload["day"].astext == day.isoformat())
            .order_by(ev.c.id)
        ).all()
    return [(t, p) for t, p in rows]


def recs(db: Engine, run_id: uuid.UUID) -> list[tuple[str, str]]:
    r = table_of(Reconciliation)
    with db.begin() as conn:
        rows = conn.execute(
            select(r.c.trigger, r.c.outcome).where(r.c.run_id == run_id).order_by(r.c.started_at)
        ).all()
    return [(a, b) for a, b in rows]


def run_of(db: Engine, day: date) -> tuple[uuid.UUID, str]:
    with db.begin() as conn:
        r = conn.execute(
            text("SELECT id, status FROM runs WHERE mode = 'paper' AND notes = :n"),
            {"n": f"paper session {day.isoformat()}"},
        ).one()
    return r[0], r[1]


def positions(db: Engine, run_id: uuid.UUID) -> list[Any]:
    with db.begin() as conn:
        return list(
            conn.execute(
                text(
                    "SELECT id, state, net_qty FROM positions WHERE run_id = :r ORDER BY opened_at"
                ),
                {"r": run_id},
            ).all()
        )


def decisions(db: Engine, run_id: uuid.UUID) -> list[str | None]:
    with db.begin() as conn:
        return list(
            conn.execute(
                text(
                    "SELECT d.reason FROM risk_decisions d JOIN signals s ON s.id = d.signal_id"
                    " WHERE s.run_id = :r ORDER BY s.bar_ts"
                ),
                {"r": run_id},
            ).scalars()
        )


def rising(i: int) -> float:
    return 100.0 if i < 60 else 101.5


# ---------------------------------------------------------------- a whole day


@pytest.mark.req("FR-11", "FR-14", "FR-15")
async def test_scheduled_day_on_the_live_feed(db: Engine, settings: Settings) -> None:
    day = DAYS[0]
    clock = SimClock(ist(day, 9, 5))
    strat = Scripted(Side.LONG, {10: proposal(Side.LONG, target=101.0)})
    feed = SimFeed(clock, day_bars(day, rising), ist(day, 15, 30, 4))
    daemon = make_daemon(db, settings, clock, feed, strat)
    result = await run_day(daemon, day, asyncio.Event())
    assert result is not None
    assert result.summary["approved"] == 1
    assert result.summary["exits"] == {"target": 1}
    assert result.summary["reconciliation"] == "CLEAN"
    run_id, status = run_of(db, day)
    assert (run_id, status) == (result.run_id, "COMPLETED")
    ((_, state, net),) = positions(db, run_id)
    assert (state, net) == ("CLOSED", 0)
    got = recs(db, run_id)
    assert got[0] == ("startup", "CLEAN")
    assert got[-1] == ("eod", "CLEAN")
    assert len([g for g in got if g[0] == "minute"]) >= 370
    assert {o for _, o in got} == {"CLEAN"}
    (end,) = events(db, ["PAPER_DAY_END"], day)
    assert end[1]["approved"] == 1
    with db.begin() as conn:
        sev = conn.execute(
            text(
                "SELECT a.severity FROM alerts_outbox a JOIN events e ON e.id = a.event_id"
                " WHERE e.type = 'PAPER_DAY_END' AND e.payload->>'day' = :d"
            ),
            {"d": day.isoformat()},
        ).scalar_one()
        assert sev == "INFO"
        stored = conn.execute(
            text(
                "SELECT count(*) FROM candles_1m WHERE instrument_token = :t AND source = 'live'"
                " AND ts >= :a AND ts < :b"
            ),
            {"t": TOKEN, "a": ist(day, 9, 15), "b": ist(day, 15, 30)},
        ).scalar_one()
        assert stored >= 370
        # FR-15: every order's current state is the last state its events recorded
        orders, oe = table_of(Order), table_of(OrderEvent)
        for o in conn.execute(select(orders).where(orders.c.run_id == run_id)).all():
            last = conn.execute(
                select(oe.c.to_state).where(oe.c.order_id == o.id).order_by(oe.c.id.desc()).limit(1)
            ).scalar_one()
            for key, value in last.items():
                assert getattr(o, key) == value, (o.leg, key)
    # audit trail: the universe with its context, every exclusion, and the broker login
    with db.begin() as conn:
        sid = conn.execute(
            text("SELECT id FROM universe_snapshots WHERE trade_date = :d"), {"d": day}
        ).scalar_one()
        member = conn.execute(
            text("SELECT filter_values FROM universe_members WHERE snapshot_id = :s"),
            {"s": sid},
        ).scalar_one()
    assert member["atr"] == 4.0
    assert member["bucket"] == "A"
    assert member["tick_paise"] == 5
    assert member["band_low"] == 80.0
    assert member["labels"] == {"ban": "verified"}
    ((_, excl),) = events(db, ["UNIVERSE_EXCLUSIONS"], day)
    assert excl["snapshot_id"] == str(sid)
    assert excl["run_id"] == str(run_id)
    assert excl["instruments"] == {"999001": "price", "999002": "not_fo_member"}
    assert excl["reason_counts"] == {"price": 1}
    assert excl["members"] == [TOKEN]
    ((_, login),) = events(db, ["BROKER_LOGIN"], day)
    assert login["source"] == "injected"
    assert "paper-test-token" not in str(login)
    # the same day again: the run is complete, nothing runs twice
    again = PaperDaemon(
        settings, db, clock=clock, gate=_no_gate, access_token=lambda _: "t", tick_seconds=0.001
    )
    assert await run_day(again, day, asyncio.Event()) is None


# ---------------------------------------------------------------- kill switch


def unfillable(bar: Bar) -> EntryProposal:
    return replace(proposal(Side.LONG)(bar), family="vwap", limit_price=99.0)


@pytest.mark.req("FR-12")
async def test_kill_exits_everything_and_blocks_the_next_session(
    db: Engine, settings: Settings
) -> None:
    day = DAYS[1]
    clock = SimClock(ist(day, 9, 5))
    stop = asyncio.Event()
    strat = Scripted(Side.LONG, {10: proposal(Side.LONG)})
    other = Scripted(Side.LONG, {20: unfillable})
    other.family = "vwap"
    ids: dict[str, uuid.UUID] = {}

    async def kill() -> None:
        ids["kill"] = submit_command(db, "kill", {"reason": "test"})

    async def resume() -> None:
        ids["resume"] = submit_command(db, "resume", {})

    feed = SimFeed(
        clock,
        day_bars(day, lambda i: 100.0),
        ist(day, 15, 30, 4),
        stop_at=ist(day, 10, 30),
        stop=stop,
        hooks={ist(day, 10, 0): kill, ist(day, 10, 10): resume},
    )
    daemon = make_daemon(db, settings, clock, feed, strat)
    daemon.strategies = lambda: [strat, other]
    assert await run_day(daemon, day, stop) is None  # stopped mid-session
    run_id, status = run_of(db, day)
    assert status == "RUNNING"
    assert command_status(db, ids["kill"])[0] == "DONE"
    st, res = command_status(db, ids["resume"])
    assert st == "REJECTED"
    assert res is not None
    assert "killed" in res["reason"]
    assert [s for _, s, _ in positions(db, run_id)] == ["CLOSED", "FLAT"]
    types = [t for t, _ in events(db, ["KILL_SWITCH", "NEXT_SESSION_BLOCKED"], day)]
    assert types == ["KILL_SWITCH", "NEXT_SESSION_BLOCKED"]
    with db.begin() as conn:
        assert _previous_day_blocked(conn, day + timedelta(days=1), "paper")
        audit = (
            conn.execute(
                text("SELECT type FROM events WHERE payload->>'command_id' = :c"),
                {"c": str(ids["kill"])},
            )
            .scalars()
            .all()
        )
        assert audit == ["COMMAND_DONE"]
    # the operator clears the block with no session running
    proc = CommandProcessor(db, mode="paper", now=clock.now)
    cid = submit_command(db, "unblock", {"reason": "checked the account"})
    assert await proc.poll(None) == 1
    assert command_status(db, cid)[0] == "DONE"
    with db.begin() as conn:
        assert not _previous_day_blocked(conn, day + timedelta(days=1), "paper")


# ---------------------------------------------------------------- breakers and pause


@pytest.mark.req("FR-13", "NFR-02")
async def test_breakers_and_pause_block_entries(db: Engine, settings: Settings) -> None:
    day = DAYS[2]
    clock = SimClock(ist(day, 9, 5))
    stop = asyncio.Event()
    strat = Scripted(Side.LONG, {})

    async def pause() -> None:
        submit_command(db, "pause", {"reason": "test"})

    async def resume() -> None:
        submit_command(db, "resume", {})

    async def overflow() -> None:
        assert daemon.session is not None
        daemon.session.trip("queue_overflow", "test")
        daemon.session.trip("queue_overflow", "again")  # already tripped: one event

    async def flatten() -> None:
        ids["flatten"] = submit_command(db, "flatten", {"reason": "test"})

    ids: dict[str, uuid.UUID] = {}

    feed = SimFeed(
        clock,
        day_bars(day, lambda i: 100.0),
        ist(day, 15, 30, 4),
        stop_at=ist(day, 11, 0),
        stop=stop,
        silent=(ist(day, 10, 0), ist(day, 10, 3)),
        hooks={
            ist(day, 10, 30): pause,
            ist(day, 10, 40): resume,
            ist(day, 10, 50): overflow,
            ist(day, 10, 55): flatten,
        },
    )
    daemon = make_daemon(db, settings, clock, feed, strat)
    await run_day(daemon, day, stop)
    trips = [(p["breaker"], t) for t, p in events(db, ["BREAKER_TRIPPED", "BREAKER_CLEARED"], day)]
    assert ("stale_data", "BREAKER_TRIPPED") in trips
    assert ("stale_data", "BREAKER_CLEARED") in trips
    assert ("queue_overflow", "BREAKER_TRIPPED") in trips
    assert trips.count(("queue_overflow", "BREAKER_TRIPPED")) == 1
    controls = [t for t, _ in events(db, ["ENTRIES_PAUSED", "ENTRIES_RESUMED"], day)]
    assert controls == ["ENTRIES_PAUSED", "ENTRIES_RESUMED", "ENTRIES_PAUSED"]
    assert command_status(db, ids["flatten"]) == ("DONE", {"exiting": 0, "paused": True})
    assert daemon.results == []


@pytest.mark.req("FR-13", "FR-12")
async def test_pause_refuses_and_resume_allows_entries(db: Engine, settings: Settings) -> None:
    day = DAYS[4]
    clock = SimClock(ist(day, 9, 5))
    stop = asyncio.Event()
    long_ = Scripted(Side.LONG, {30: proposal(Side.LONG, time_exit=time(10, 0))})
    make_short = proposal(Side.SHORT, time_exit=time(10, 30))
    short = Scripted(Side.SHORT, {50: lambda bar: replace(make_short(bar), family="vwap")})
    short.family = "vwap"

    async def pause() -> None:
        submit_command(db, "pause", {})

    async def resume() -> None:
        submit_command(db, "resume", {})

    feed = SimFeed(
        clock,
        day_bars(day, lambda i: 100.0),
        ist(day, 15, 30, 4),
        stop_at=ist(day, 10, 15),
        stop=stop,
        hooks={ist(day, 9, 40): pause, ist(day, 9, 50): resume},
    )
    daemon = make_daemon(db, settings, clock, feed, long_)
    daemon.strategies = lambda: [long_, short]
    await run_day(daemon, day, stop)
    run_id, _ = run_of(db, day)
    assert decisions(db, run_id) == ["risk:breaker", None]  # 09:45 paused, 10:05 resumed


# ---------------------------------------------------------------- restart mid-session


@pytest.mark.req("NFR-04", "FR-10")
async def test_restart_mid_session_resumes_the_run(db: Engine, settings: Settings) -> None:
    day = DAYS[3]
    clock = SimClock(ist(day, 9, 5))
    price = lambda i: 100.0 if i < 120 else 101.5  # noqa: E731 - target after the restart
    strat = Scripted(Side.LONG, {10: proposal(Side.LONG, target=101.0)})
    stop = asyncio.Event()
    feed = SimFeed(
        clock, day_bars(day, price), ist(day, 15, 30, 4), stop_at=ist(day, 11, 0), stop=stop
    )
    first = make_daemon(db, settings, clock, feed, strat)
    assert await run_day(first, day, stop) is None
    run_id, status = run_of(db, day)
    ((pid, state, net),) = positions(db, run_id)
    assert (status, state) == ("RUNNING", "PROTECTED")
    assert net > 0

    # the engine process is replaced: nothing in memory survives
    strat2 = Scripted(Side.LONG, {10: proposal(Side.LONG, target=101.0)})
    strat2.version = strat.version
    feed2 = SimFeed(clock, day_bars(day, price), ist(day, 15, 30, 4))
    second = make_daemon(db, settings, clock, feed2, strat2)
    result = await run_day(second, day, asyncio.Event())
    assert result is not None
    assert result.run_id == run_id
    ((pid2, state2, net2),) = positions(db, run_id)  # one position: the entry was not redone
    assert (pid2, state2, net2) == (pid, "CLOSED", 0)
    assert result.summary["exits"] == {"target": 1}
    got = recs(db, run_id)
    assert [g for g in got if g[0] == "startup"] == [("startup", "CLEAN"), ("startup", "CLEAN")]
    assert got[-1] == ("eod", "CLEAN")
    (resumed,) = events(db, ["SESSION_RESUMED"], day)
    assert resumed[1]["positions"] == [str(pid)]
    with db.begin() as conn:
        n = conn.execute(
            text("SELECT count(*) FROM orders WHERE run_id = :r AND leg = 'ENTRY'"), {"r": run_id}
        ).scalar_one()
    assert n == 1


# ---------------------------------------------------------------- schedule and refusals


async def test_no_login_refuses_the_day_with_an_alert(db: Engine, settings: Settings) -> None:
    day = date(2026, 12, 31)
    clock = SimClock(ist(day, 14, 50))  # after the entry window
    daemon = PaperDaemon(
        settings, db, clock=clock, gate=_no_gate, access_token=lambda _: None, tick_seconds=0.001
    )
    with pytest.raises(DayRefused, match="access token"):
        await run_day(daemon, day, asyncio.Event())
    assert [t for t, _ in events(db, ["KITE_LOGIN_NEEDED"], day)] == ["KITE_LOGIN_NEEDED"]
    await daemon._run_day_safely(day, NseCalendar.load().day(day, "FO"), asyncio.Event())
    ((_, refused),) = events(db, ["SESSION_REFUSED"], day)
    assert "access token" in refused["reason"]
    assert refused["mode"] == "paper"


async def test_empty_universe_is_saved_with_every_reason_then_refused(
    db: Engine, settings: Settings
) -> None:
    day = date(2026, 12, 22)
    clock = SimClock(ist(day, 9, 5))
    empty = DayUniverse(day, {}, Counter({"fo_ban": 1}), {1: "fo_ban"})
    daemon = PaperDaemon(
        settings,
        db,
        clock=clock,
        gate=_no_gate,
        access_token=lambda _: "t",
        universe_loader=lambda d: (empty, None),
        tick_seconds=0.001,
    )
    await daemon._run_day_safely(day, NseCalendar.load().day(day, "FO"), asyncio.Event())
    ((_, refused),) = events(db, ["SESSION_REFUSED"], day)
    assert "empty universe" in refused["reason"]
    ((_, excl),) = events(db, ["UNIVERSE_EXCLUSIONS"], day)
    assert excl["instruments"] == {"1": "fo_ban"}
    assert excl["members"] == []
    # a later start the same day with a full universe fills the snapshot and adds its own event
    cv = db_config_version(db, settings)
    sid = save_universe(
        db, universe(day), mode="paper", run_id=None, config_version_id=cv, now=clock.now()
    )
    with db.begin() as conn:
        n = conn.execute(
            text("SELECT count(*) FROM universe_members WHERE snapshot_id = :s"), {"s": sid}
        ).scalar_one()
    assert n == 1
    later = events(db, ["UNIVERSE_EXCLUSIONS"], day)
    assert [p["members"] for _, p in later] == [[], [TOKEN]]


def db_config_version(db: Engine, settings: Settings) -> uuid.UUID:
    with db.begin() as conn:
        return uuid.UUID(
            str(
                conn.execute(
                    text("SELECT id FROM config_versions WHERE config_hash = :h"),
                    {"h": settings.config_hash},
                ).scalar_one()
            )
        )


async def test_idle_engine_handles_commands_on_a_holiday(db: Engine, settings: Settings) -> None:
    clock = SimClock(ist(date(2026, 12, 26), 10, 0))  # a Saturday
    stop = asyncio.Event()
    calls = 0

    async def sleep(seconds: float) -> None:
        nonlocal calls
        calls += 1
        clock.advance(timedelta(seconds=seconds))
        if calls >= 3:
            stop.set()

    daemon = PaperDaemon(
        settings, db, clock=clock, gate=_no_gate, sleep=sleep, access_token=lambda _: None
    )
    pause = submit_command(db, "pause", {})
    kill = submit_command(db, "kill", {"reason": "weekend test"})
    await asyncio.wait_for(daemon.run(stop), 10)
    assert command_status(db, pause)[0] == "REJECTED"
    assert command_status(db, kill)[0] == "DONE"
    with db.begin() as conn:
        assert _previous_day_blocked(conn, date(2026, 12, 28), "paper")  # Monday is blocked
    cid = submit_command(db, "unblock", {"reason": "done"})
    await CommandProcessor(db, mode="paper", now=clock.now).poll(None)
    assert command_status(db, cid)[0] == "DONE"
    with db.begin() as conn:
        assert not _previous_day_blocked(conn, date(2026, 12, 28), "paper")


def test_access_token_file_must_be_from_today(tmp_path: Any) -> None:
    import os

    f = tmp_path / "kite-token.env"
    f.write_text("OTHER=1\nALGOT_KITE_ACCESS_TOKEN=abc\n")
    now = datetime.now(IST)
    assert read_access_token(f, fresh_after=now - timedelta(hours=1)) == "abc"
    old = (now - timedelta(days=1)).timestamp()
    os.utime(f, (old, old))
    assert read_access_token(f, fresh_after=now - timedelta(hours=1)) is None
    assert read_access_token(tmp_path / "missing.env", fresh_after=now) is None


# ---------------------------------------------------------------- feed failures, CLI, process


class BrokenFeed:
    def __init__(self, exc: Exception, before: int = 0) -> None:
        self.exc = exc
        self.before = before

    async def events(self, tokens: Sequence[int]) -> AsyncIterator[FeedEvent]:
        for i in range(self.before):
            yield FeedConnected(datetime(2026, 12, 31, 4, 0, i, tzinfo=IST))
        raise self.exc


class StubSession:
    def __init__(self, day: date) -> None:
        self.plan = type("Plan", (), {"day": day})()
        self.trips: list[str] = []

    def trip(self, name: str, reason: str) -> None:
        self.trips.append(name)


async def test_feed_failures_alert_and_overflow_trips(db: Engine, settings: Settings) -> None:
    from algot.broker.marketdata import AuthError

    day = date(2026, 12, 31)
    clock = SimClock(ist(day, 10, 0))
    daemon = PaperDaemon(settings, db, clock=clock, gate=_no_gate, access_token=lambda _: "t")
    stub = StubSession(day)
    small: asyncio.Queue[FeedEvent] = asyncio.Queue(maxsize=1)
    await daemon._pump(BrokenFeed(AuthError("rejected"), before=3), [TOKEN], small, stub)  # type: ignore[arg-type]
    assert stub.trips == ["queue_overflow", "queue_overflow"]  # the session de-duplicates
    await daemon._pump(BrokenFeed(RuntimeError("boom")), [TOKEN], small, stub)  # type: ignore[arg-type]
    got = [t for t, _ in events(db, ["KITE_FEED_REJECTED", "KITE_FEED_FAILED"], day)]
    assert got == ["KITE_FEED_REJECTED", "KITE_FEED_FAILED"]


def test_default_feed_and_token_sources(settings: Settings, tmp_path: Any) -> None:
    from algot.broker.kite import KiteTickFeed
    from algot.settings import load_settings
    from tests.conftest import CONFIG_DIR

    clock = SimClock(ist(date(2026, 12, 31), 9, 0))
    with_keys = load_settings(
        "paper",
        CONFIG_DIR,
        environ={"ALGOT_KITE_API_KEY": "k", "ALGOT_KITE_ACCESS_TOKEN": "from-env"},
    )
    d = PaperDaemon(with_keys, None, clock=clock, gate=_no_gate)  # type: ignore[arg-type]
    assert isinstance(d.feed_factory("tok"), KiteTickFeed)
    # no session file: the environment's token is used
    assert d.access_token(datetime(2026, 12, 31, 6, 0, tzinfo=IST)) == "from-env"
    bare = PaperDaemon(settings, None, clock=clock, gate=_no_gate)  # type: ignore[arg-type]
    with pytest.raises(DayRefused, match="API_KEY"):
        bare.feed_factory("tok")
    assert bare.access_token(datetime(2026, 12, 31, 6, 0, tzinfo=IST)) is None


def test_ops_cli_queues_and_reports(
    db: Engine, db_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from algot.cli import main

    monkeypatch.setenv("ALGOT_DATABASE_URL", db_url)
    assert main(["ops", "pause", "--env", "paper", "--reason", "cli test"]) == 0
    out = capsys.readouterr().out
    assert "pause: queued as" in out
    assert '"status": "PENDING"' in out
    assert main(["ops", "status", "--env", "paper"]) == 0
    status = capsys.readouterr().out
    assert '"recent_commands"' in status
    assert '"next_session_blocked"' in status
    # the engine (here a processor with no session) answers; --wait prints the outcome
    asyncio.run(CommandProcessor(db, mode="paper", now=lambda: ist(DAYS[0], 20, 0)).poll(None))
    assert main(["ops", "resume", "--env", "paper", "--wait", "0.6"]) == 0  # still pending
    asyncio.run(CommandProcessor(db, mode="paper", now=lambda: ist(DAYS[0], 20, 0)).poll(None))
    with pytest.raises(SystemExit):
        main(["ops", "unblock", "--env", "paper"])  # a reason is required
    with pytest.raises(ValueError, match="unknown command"):
        submit_command(db, "explode")


async def test_engine_runs_the_service_and_exits_when_it_fails(
    db: Engine, db_url: str, settings: Settings
) -> None:
    from algot.alerts.sender import AlertSender, LogChannel
    from algot.engine.app import EngineApp, ExitCode, build_engine_app
    from algot.engine.lock import ENGINE_LOCK_KEY, EngineLock
    from algot.persistence.db import libpq_url

    class Failing:
        async def run(self, stop: asyncio.Event) -> None:
            raise RuntimeError("session crashed")

    class Waiting:
        async def run(self, stop: asyncio.Event) -> None:
            await stop.wait()

    def app(factory: Any) -> EngineApp:
        return EngineApp(
            settings,
            lock=EngineLock(libpq_url(db_url), key=ENGINE_LOCK_KEY ^ 0x4D34),
            db_engine=db,
            service_factory=factory,
            alert_sender=AlertSender(db, LogChannel(), now=lambda: ist(DAYS[0], 20, 0)),
        )

    assert await asyncio.wait_for(app(lambda a: Failing()).run(asyncio.Event()), 10) == (
        ExitCode.SESSION_ERROR
    )
    stop = asyncio.Event()
    task = asyncio.create_task(app(lambda a: Waiting()).run(stop))
    await asyncio.sleep(0.3)
    stop.set()
    assert await asyncio.wait_for(task, 10) == ExitCode.OK
    built = build_engine_app(settings.model_copy(update={"secrets": _secrets(db_url)}))
    assert built._service_factory is not None
    assert built._telegram_operator is None  # no bot token: alerts go to the log
    built.db_engine.dispose()
    from algot.settings import Secrets

    tg = Secrets.model_validate(
        {"database_url": db_url, "telegram_bot_token": "1:x", "telegram_chat_id": "42"}
    )
    built = build_engine_app(settings.model_copy(update={"secrets": tg}))
    assert built._telegram_operator is not None
    assert built._telegram_operator.chat_id == "42"
    # the operator runs beside the session and is cancelled with it (no network here)
    polls: list[int] = []

    async def poll_once() -> int:
        polls.append(1)
        await asyncio.sleep(3600)
        return 0

    built._telegram_operator.poll_once = poll_once  # type: ignore[method-assign]
    built._service_factory = lambda a: Waiting()
    stop = asyncio.Event()
    task = asyncio.create_task(built.run(stop))
    await asyncio.sleep(0.3)
    stop.set()
    assert await asyncio.wait_for(task, 10) == ExitCode.OK
    assert polls == [1]
    await built._telegram_operator.aclose()
    built.db_engine.dispose()


def _secrets(db_url: str) -> Any:
    from algot.settings import Secrets

    return Secrets.model_validate({"database_url": db_url})
