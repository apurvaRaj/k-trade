"""Strategies see each minute once, with every instrument's bar (14 Dec 2026 paper incident).

The bar builder hands out an instrument's bar as soon as that instrument's first tick of the
next minute arrives, inside the 2 s close delay. The session used to evaluate the minute on
that first partial batch and drop every later bar of it, so the opening-range strategy saw
about 11 of 180 instruments a minute and rejected every stock as incomplete.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Iterator, Mapping
from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import Engine, text

from algot.backtest.universe import DayUniverse, Member
from algot.broker.marketdata import FeedConnected, FeedEvent, FeedTick, FeedTicks
from algot.clock import IST
from algot.domain.types import Bar, EntryProposal, Label, Side
from algot.engine.replay import ReplayResult, default_plan, run_replay_day
from algot.engine.session import THIN_MINUTE_EVENT
from algot.risk.costs import Bucket
from algot.settings import Settings
from algot.strategy.base import InstrumentDay

pytestmark = pytest.mark.db

DAY = date(2026, 12, 14)
OPEN = datetime.combine(DAY, time(9, 15), tzinfo=IST)
STOCKS = [991001, 991002, 991003, 991004, 991005]
INDEX = 991999


class Recorder:
    """Records what each on_bar_close call saw."""

    def __init__(self) -> None:
        self.family = "orb"
        self.version = f"recorder-{uuid.uuid4().hex[:8]}"
        self.side = Side.SHORT
        self.skips: Counter[str] = Counter()
        self.calls: list[tuple[datetime, frozenset[int], bool]] = []

    def start_day(self, day: date, instruments: Mapping[int, InstrumentDay]) -> None:
        return None

    def on_bar_close(
        self, ts: datetime, bars: Mapping[int, Bar], index_bar: Bar | None
    ) -> list[EntryProposal]:
        self.calls.append((ts, frozenset(bars), index_bar is not None))
        return []


def universe() -> DayUniverse:
    members = {}
    for i, token in enumerate(STOCKS):
        ctx = InstrumentDay(
            token=token,
            symbol=f"STK{i}",
            tick_paise=5,
            prev_close=100.0,
            atr=4.0,
            rvol_baseline=None,
            band_low=80.0,
            band_high=120.0,
            short_eligible=True,
            band_fixed=False,
        )
        members[token] = Member(ctx, Bucket.A, 5e8, {"ban": Label.VERIFIED})
    return DayUniverse(DAY, members)


def at(minute: int, seconds: float) -> datetime:
    return OPEN + timedelta(minutes=minute, seconds=seconds)


def events(last_minute: int, *, thin_minute: int | None = None) -> Iterator[FeedEvent]:
    """Ticks for STOCKS and INDEX for minutes 0..last_minute.

    Each minute, the first two stocks tick within the 2 s close delay (0.3 s and 1.5 s past
    the minute), which closes their previous bar early; the others tick 10 s in, and the
    index last at 20 s. One late tick per minute (exchange time in the previous minute,
    received after it closed) must not drop anything. In ``thin_minute`` only one stock
    trades.
    """
    yield FeedConnected(OPEN - timedelta(minutes=8))
    cum: dict[int, int] = {}
    pre = OPEN - timedelta(minutes=7)
    yield FeedTicks(pre, [FeedTick(t, Decimal(100), 0, pre, pre) for t in [*STOCKS, INDEX]], b"")

    def tick(token: int, ts: datetime, received: datetime) -> FeedTicks:
        cum[token] = cum.get(token, 0) + 100
        price = Decimal(100) + Decimal(ts.minute % 7) / 10
        return FeedTicks(received, [FeedTick(token, price, cum[token], ts, ts)], b"")

    for m in range(last_minute + 1):
        early = STOCKS[:2]
        rest = STOCKS[2:]
        if m == thin_minute:
            early, rest = STOCKS[:1], []
        for token, s in zip(early, (0.3, 1.5), strict=False):
            yield tick(token, at(m, s), at(m, s))
        if m > 0:  # exchange time 59.9 s into the previous minute, received 3 s late
            late = at(m, -0.1)
            yield tick(STOCKS[-1], late, at(m, 3))
        for token in rest:
            yield tick(token, at(m, 10), at(m, 10))
        yield tick(INDEX, at(m, 20), at(m, 20))


async def replay(
    db: Engine, settings: Settings, strategy: Recorder, evs: Iterator[FeedEvent]
) -> ReplayResult:
    return await run_replay_day(
        db=db,
        settings=settings,
        universe=universe(),
        events=evs,
        strategies=[strategy],
        plan=default_plan(DAY, settings),
        index_token=INDEX,
    )


@pytest.mark.req("FR-08")
async def test_each_minute_is_evaluated_once_with_every_instrument(
    migrated_db: Engine, settings: Settings
) -> None:
    strategy = Recorder()
    result = await replay(migrated_db, settings, strategy, events(10))

    seen = [ts for ts, _, _ in strategy.calls]
    assert seen == sorted(set(seen)), "a minute was evaluated twice or out of order"
    first = {ts: (tokens, has_index) for ts, tokens, has_index in strategy.calls}
    for m in range(10):  # minute 10 has no next-minute ticks; it closes on the clock
        tokens, has_index = first[at(m, 0)]
        assert tokens == frozenset(STOCKS), f"minute {m} saw {sorted(tokens)}"
        assert has_index, f"minute {m} had no index bar"
    assert first[at(10, 0)] == (frozenset(STOCKS), True)  # the last minute is flushed too

    audit = result.summary["evaluation"]
    assert audit["expected"] == len(STOCKS) + 1
    assert audit["per_minute"]["09:15"] == len(STOCKS) + 1
    assert audit["minutes"] == audit["full_minutes"] == 11
    assert audit["min"] == len(STOCKS) + 1
    assert audit["thin_minutes"] == 0
    assert audit["index_missing"] == 0
    assert result.summary["skips"] == {"orb:SHORT": {}}

    with migrated_db.begin() as conn:
        end = conn.execute(
            text("SELECT payload FROM events WHERE type = 'SESSION_END' ORDER BY id DESC LIMIT 1")
        ).scalar_one()
    assert end["evaluation"]["per_minute"]["09:20"] == len(STOCKS) + 1


@pytest.mark.req("FR-08")
async def test_a_thin_minute_is_recorded_and_flagged(
    migrated_db: Engine, settings: Settings
) -> None:
    strategy = Recorder()
    result = await replay(migrated_db, settings, strategy, events(6, thin_minute=3))

    audit = result.summary["evaluation"]
    # One stock, the index, and the last stock's late tick (exchange time 09:18:59.9,
    # received 09:19:03 before the builder closed 09:18): it still lands in its minute.
    assert audit["per_minute"]["09:18"] == 3
    assert strategy.calls[3][1] == frozenset({STOCKS[0], STOCKS[-1]})
    assert audit["thin_minutes"] >= 1
    with migrated_db.begin() as conn:
        thin = conn.execute(
            text("SELECT payload FROM events WHERE type = :t ORDER BY id DESC LIMIT 1"),
            {"t": THIN_MINUTE_EVENT},
        ).scalar_one()
    assert thin["bars"] == 3
    assert thin["expected"] == len(STOCKS) + 1
