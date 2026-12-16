"""A Kite login after the universe build time: the engine waits for the pre-open job to load
the previous session's candles (docs/oms.md point 18b)."""

from __future__ import annotations

import asyncio
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import Engine

from algot.backtest.universe import DayUniverse
from algot.clock import SimClock
from algot.engine.commands import command_status, submit_command
from algot.engine.daily import PaperDaemon, session_started
from algot.marketdata.calendar import NseCalendar
from algot.persistence.events import record_event
from algot.settings import Settings
from tests.integration.test_paper_engine import events, ist, run_of

pytestmark = pytest.mark.db


async def _no_gate() -> None:
    return None


@pytest.fixture
def db(migrated_db: Engine) -> Engine:
    return migrated_db


def backfill_step(db: Engine, day: date, result: str, at: datetime) -> None:
    """What deploy/preopen.sh records when the previous session's candles finish loading."""
    with db.begin() as conn:
        payload = {"step": "backfill", "day": day.isoformat(), "result": result}
        record_event(conn, "PREOPEN_STEP", payload, at)


class LateLogin:
    """A day whose token file is written late, up to the universe build. The universe is empty
    so the day ends there; ``built_at`` is when it was built."""

    def __init__(
        self,
        db: Engine,
        settings: Settings,
        login_at: datetime,
        *,
        origin: str = "file",
        at: dict[datetime, Callable[[], None]] | None = None,
    ) -> None:
        self.day = login_at.date()
        self.clock = SimClock(login_at)
        self.stop = asyncio.Event()
        self.at = dict(at or {})
        self.built_at: list[datetime] = []
        self.daemon = PaperDaemon(
            settings,
            db,
            clock=self.clock,
            gate=_no_gate,
            access_token=self._token,
            universe_loader=self._universe,
            sleep=self._sleep,
            tick_seconds=0.001,
        )
        self.origin = (origin, login_at if origin == "file" else None)

    def _token(self, fresh_after: datetime) -> str:
        self.daemon._token_origin = self.origin
        return "t"

    def _universe(self, day: date) -> tuple[DayUniverse, int | None]:
        self.built_at.append(self.clock.now())
        return DayUniverse(day, {}, Counter(), {}), None

    async def _sleep(self, seconds: float) -> None:
        self.clock.advance(timedelta(seconds=seconds))
        for when in sorted(self.at):
            if self.clock.now() >= when:
                self.at.pop(when)()

    async def run(self) -> None:
        sd = NseCalendar.load().day(self.day, "FO")
        await asyncio.wait_for(self.daemon._run_day_safely(self.day, sd, self.stop), 30)


async def test_late_login_waits_for_the_previous_sessions_candles(
    db: Engine, settings: Settings
) -> None:
    day = date(2026, 12, 16)
    login = ist(day, 11, 13, 12)
    loaded = ist(day, 11, 15, 1)
    ids: list[uuid.UUID] = []
    # an earlier login's failed load must not end the wait
    backfill_step(db, day, "FAILED", ist(day, 10, 0))
    late = LateLogin(
        db,
        settings,
        login,
        at={
            ist(day, 11, 14): lambda: ids.append(submit_command(db, "pause", {})),
            loaded: lambda: backfill_step(db, day, "OK", loaded),
        },
    )
    await late.run()
    (built,) = late.built_at
    assert loaded <= built <= loaded + timedelta(seconds=5)
    assert command_status(db, ids[0])[0] == "REJECTED"  # commands are handled while waiting
    assert events(db, ["HISTORY_NOT_LOADED"], day) == []


async def test_normal_login_does_not_wait_and_neither_does_a_restart(
    db: Engine, settings: Settings
) -> None:
    day = date(2026, 12, 17)
    backfill_step(db, day, "OK", ist(day, 8, 42))
    normal = LateLogin(db, settings, ist(day, 9, 0))
    await normal.run()
    assert normal.built_at == [ist(day, 9, 0)]
    run_id, _ = run_of(db, day)
    assert session_started(db, run_id)
    # restarted later with a newer login whose load has failed: no wait and no alert
    backfill_step(db, day, "FAILED", ist(day, 11, 1))
    restart = LateLogin(db, settings, ist(day, 11, 0))
    await restart.run()
    assert restart.built_at == [ist(day, 11, 0)]
    assert events(db, ["HISTORY_NOT_LOADED"], day) == []


async def test_failed_load_alerts_and_starts_at_once(db: Engine, settings: Settings) -> None:
    day = date(2026, 12, 18)
    failed = ist(day, 10, 2)
    late = LateLogin(
        db,
        settings,
        ist(day, 10, 0),
        at={failed: lambda: backfill_step(db, day, "FAILED", failed)},
    )
    await late.run()
    assert late.built_at == [failed]
    ((_, alert),) = events(db, ["HISTORY_NOT_LOADED"], day)
    assert alert["reason"] == "failed to load"


async def test_load_that_never_finishes_is_a_bounded_wait(db: Engine, settings: Settings) -> None:
    day = date(2026, 12, 21)
    late = LateLogin(db, settings, ist(day, 10, 0))
    await late.run()
    assert late.built_at == [ist(day, 10, 10)]
    ((_, alert),) = events(db, ["HISTORY_NOT_LOADED"], day)
    assert alert["reason"] == "did not load in time"


async def test_stop_ends_the_wait_and_an_env_token_never_waits(
    db: Engine, settings: Settings
) -> None:
    day = date(2026, 12, 15)
    late = LateLogin(db, settings, ist(day, 10, 0))
    late.at = {ist(day, 10, 1): late.stop.set}
    await late.run()
    assert late.built_at == []
    env = LateLogin(db, settings, ist(day, 10, 5), origin="env")
    await env.run()
    assert env.built_at == [ist(day, 10, 5)]
