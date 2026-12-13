"""Paper sessions on replayed prices (M4b): synthetic ticks or a recorded Kite session.

A replay drives the same ``TradingSession`` as live paper trading, with a ``SimClock`` that
follows the ticks. Replays are recorded as ``backtest``-mode runs so they never touch the
paper ledger or the paper venture stop.

- Synthetic: each 1-minute bar of the generated test market becomes four ticks (open at
  :05, the nearer extreme at :20, the other at :40, close at :55) carrying the bar's
  volume. It needs no data or keys and writes synthetic instruments, so it refuses to run
  unless the database name ends in ``_test`` or ``_scratch``.
- Recording: a tick file written by ``algot data record`` (NDJSON of raw Kite frames),
  decoded with the same parser as the live feed; the universe comes from the database.
"""

from __future__ import annotations

import base64
import json
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, insert, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from algot.backtest.dataset import Dataset
from algot.backtest.universe import CompliancePolicy, DayUniverse, UniverseBuilder
from algot.broker.kite import parse_tick_frame
from algot.broker.marketdata import (
    FeedConnected,
    FeedDisconnected,
    FeedEvent,
    FeedTick,
    FeedTicks,
)
from algot.broker.paper import PaperBroker
from algot.clock import IST, SimClock
from algot.domain.types import Bar
from algot.engine.bands import exchange_band_limits
from algot.engine.session import SessionPlan, TradingSession, plan_session
from algot.marketdata.bars import BarBuilder
from algot.marketdata.live import LiveBarService
from algot.oms.manager import InstrumentRef, OrderManager
from algot.persistence.models import ConfigVersion, Instrument, Run, table_of
from algot.settings import Settings
from algot.strategy.base import Strategy

SCRATCH_SUFFIXES = ("_test", "_scratch")
CLOCK_STEP = timedelta(seconds=1)
PREOPEN_TICK = time(9, 8)
REPLAY_BREAKER_CHECK = timedelta(minutes=1)


class ReplayError(Exception):
    """The replay cannot run as asked."""


# ---------------------------------------------------------------- tick sources


def bar_ticks(token: int, bar: Bar) -> list[tuple[datetime, Decimal, int]]:
    """Four (time, price, traded volume) ticks inside one bar, in a plausible order."""
    ts = bar.ts
    first, second = (bar.low, bar.high) if bar.close >= bar.open else (bar.high, bar.low)
    vols = [bar.volume // 4] * 4
    vols[-1] += bar.volume - sum(vols)
    points = [(5, bar.open), (20, first), (40, second), (55, bar.close)]
    return [
        (ts + timedelta(seconds=s), Decimal(str(round(p, 2))), v)
        for (s, p), v in zip(points, vols, strict=True)
    ]


def synthetic_events(ds: Dataset, day: date, tokens: Sequence[int]) -> Iterator[FeedEvent]:
    """Feed events for one synthetic day, in time order, one batch per tick time."""
    return events_from_bars(day, {t: ds.minute_bars(t, day) for t in tokens})


def events_from_bars(day: date, bars: Mapping[int, Sequence[Bar]]) -> Iterator[FeedEvent]:
    """Ticks from 1-minute bars: a pre-open baseline tick, then four ticks per bar."""
    by_time: dict[datetime, list[tuple[int, Decimal, int]]] = {}
    for token, token_bars in bars.items():
        for bar in token_bars:
            for at, price, vol in bar_ticks(token, bar):
                by_time.setdefault(at, []).append((token, price, vol))
    cumulative: dict[int, int] = {}
    times = sorted(by_time)
    if not times:
        return
    # Pre-open (09:08): one tick per instrument at zero volume sets the bar builder's
    # volume baseline, as the live feed does when subscribed before 09:15.
    preopen = datetime.combine(day, PREOPEN_TICK, tzinfo=IST)
    yield FeedConnected(preopen - timedelta(seconds=1))
    first_price = {tok: p for at in reversed(times) for tok, p, _ in by_time[at]}
    yield FeedTicks(
        received_at=preopen,
        ticks=[FeedTick(t, first_price[t], 0, preopen, preopen) for t in sorted(first_price)],
        raw=b"",
    )
    for at in times:
        ticks = []
        for token, price, vol in by_time[at]:
            cumulative[token] = cumulative.get(token, 0) + vol
            ticks.append(FeedTick(token, price, cumulative[token], at, at))
        yield FeedTicks(received_at=at, ticks=ticks, raw=b"")


def recorded_events(path: Path) -> Iterator[FeedEvent]:
    """Events from an ``algot data record`` file, decoded like the live feed."""
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            rec = json.loads(line)
            at = datetime.fromisoformat(rec["t"])
            if rec["k"] == "connected":
                yield FeedConnected(at)
            elif rec["k"] == "disconnected":
                yield FeedDisconnected(at, rec.get("reason", ""))
            else:
                raw = base64.b64decode(rec["b64"])
                yield FeedTicks(received_at=at, ticks=parse_tick_frame(raw), raw=raw)


# ---------------------------------------------------------------- run rows


def _event_time(e: FeedEvent) -> datetime:
    return e.received_at if isinstance(e, FeedTicks) else e.at


def create_run(
    db: Engine, settings: Settings, *, mode: str, git_sha: str, notes: str
) -> tuple[uuid.UUID, uuid.UUID]:
    """The config version (shared when unchanged) and a new run row."""
    cv_table, runs = table_of(ConfigVersion), table_of(Run)
    with db.begin() as conn:
        conn.execute(
            pg_insert(cv_table)
            .values(config_hash=settings.config_hash, config_text=settings.config_text)
            .on_conflict_do_nothing(index_elements=["config_hash"])
        )
        cv = conn.execute(
            text("SELECT id FROM config_versions WHERE config_hash = :h"),
            {"h": settings.config_hash},
        ).scalar_one()
        run = conn.execute(
            insert(runs)
            .values(mode=mode, git_sha=git_sha, config_version_id=cv, notes=notes)
            .returning(runs.c.id)
        ).scalar_one()
    return uuid.UUID(str(cv)), uuid.UUID(str(run))


def ensure_scratch_database(db: Engine) -> None:
    name = db.url.database or ""
    if not name.endswith(SCRATCH_SUFFIXES):
        raise ReplayError(
            f"synthetic replay writes synthetic instruments; use a database whose name ends "
            f"in {' or '.join(SCRATCH_SUFFIXES)} (this one is {name!r})"
        )


def upsert_synthetic_instruments(db: Engine, ds: Dataset, day: date) -> None:
    rows = [
        {
            "instrument_token": m.token,
            "exchange": "NSE",
            "tradingsymbol": m.symbol,
            "instrument_type": "EQ",
            "segment": "SYNTHETIC",
            "tick_size": Decimal(m.tick_paise) / 100,
            "lot_size": 1,
            "valid_from": day,
        }
        for m in ds.instruments().values()
    ]
    with db.begin() as conn:
        conn.execute(pg_insert(table_of(Instrument)).values(rows).on_conflict_do_nothing())


# ---------------------------------------------------------------- driver


@dataclass(frozen=True, slots=True)
class ReplayResult:
    run_id: uuid.UUID
    summary: dict[str, Any]


async def run_replay_day(
    *,
    db: Engine,
    settings: Settings,
    universe: DayUniverse,
    events: Iterator[FeedEvent],
    strategies: Sequence[Strategy],
    plan: SessionPlan,
    index_token: int | None,
    git_sha: str = "unknown",
    notes: str = "replay",
) -> ReplayResult:
    """Drive one session from replayed events with a simulated clock."""
    cfg = settings.config
    clock = SimClock(plan.open_at - timedelta(minutes=1))
    cv, run_id = create_run(db, settings, mode="backtest", git_sha=git_sha, notes=notes)
    ticks = {t: Decimal(m.ctx.tick_paise) / 100 for t, m in universe.members.items()}
    paper = PaperBroker(
        tick_sizes=ticks,
        now=clock.now,
        slippage_ticks=cfg.paper.slippage_ticks,
        volume_cap_pct=cfg.paper.volume_cap_pct,
        bands=exchange_band_limits(universe.members),
        margin_capital=cfg.capital.capital_inr * cfg.capital.leverage,
    )
    instruments = {
        t: InstrumentRef(t, "NSE", m.ctx.symbol, ticks[t]) for t, m in universe.members.items()
    }

    async def no_gate() -> None:
        return None

    oms = OrderManager(
        db,
        paper,
        run_id=run_id,
        config_version_id=cv,
        instruments=instruments,
        oms=cfg.oms,
        gate=no_gate,  # a replay holds no engine lock and reaches no broker
        now=clock.now,
        tag_salt=str(run_id),  # replays of one day never share order identities
        band_limits=exchange_band_limits(universe.members),
    )
    builder = BarBuilder(
        plan.open_at,
        plan.close_at,
        close_delay=timedelta(seconds=cfg.market_data.bar_close_delay_seconds),
    )
    bars = LiveBarService(builder, None, clock.now)  # replayed bars are not stored
    session = TradingSession(
        db=db,
        oms=oms,
        paper=paper,
        bars=bars,
        strategies=strategies,
        universe=universe,
        cfg=cfg,
        plan=plan,
        now=clock.now,
        run_mode="backtest",
        index_token=index_token,
        breaker_check_every=REPLAY_BREAKER_CHECK,
    )
    session.start()
    last = clock.now()
    for event in events:
        at = _event_time(event)
        while last + CLOCK_STEP < at:
            last += CLOCK_STEP
            clock.advance(last - clock.now())
            if last.second % 5 == 0:
                await session.on_clock()
        if at > clock.now():
            clock.advance(at - clock.now())
        last = clock.now()
        await session.on_feed(event)
    end = plan.close_at + timedelta(seconds=cfg.market_data.bar_close_delay_seconds + 1)
    while clock.now() < end:
        clock.advance(min(timedelta(seconds=5), end - clock.now()))
        await session.on_clock()
    summary = await session.finish()
    with db.begin() as conn:
        conn.execute(
            text("UPDATE runs SET status = 'COMPLETED', ended_at = :t WHERE id = :r"),
            {"t": clock.now(), "r": run_id},
        )
    return ReplayResult(run_id, summary)


def synthetic_universe(ds: Dataset, day: date) -> DayUniverse:
    """The synthetic market has no compliance evidence: exploratory estimate policy."""
    return UniverseBuilder(ds, compliance=CompliancePolicy.ESTIMATE).build(day)


def default_plan(day: date, settings: Settings) -> SessionPlan:
    return plan_session(day, time(9, 15), time(15, 30), settings.config.session)


__all__ = [
    "ReplayError",
    "ReplayResult",
    "bar_ticks",
    "create_run",
    "default_plan",
    "ensure_scratch_database",
    "events_from_bars",
    "recorded_events",
    "run_replay_day",
    "synthetic_events",
    "synthetic_universe",
    "upsert_synthetic_instruments",
]
