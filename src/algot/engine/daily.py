"""Scheduled trading (M4c): ``algot engine --env paper`` runs one session per trading day on
the live Kite feed, with the paper broker (ADR-0021, ADR-0023).

Paper and live run this same daemon (ADR-0008, CLAUDE.md "Paper is live"): the mode only
labels runs, events, the ledger and the venture latch, and picks the order broker in
``TradingDaemon._check_order_broker``. Live refuses every day there until M6 brings a Kite
order adapter; nothing else here may branch on the mode.

Each day, from ``session.universe_build`` (09:00 IST) on a trading day of the NSE calendar:

1. Plan the day from the calendar's F&O continuous-session close; refuse a day whose close
   does not fit the frozen exit times (alert, no trading).
2. Read the day's Kite access token (the env file ``algot kite login --token-file`` writes,
   or ``ALGOT_KITE_ACCESS_TOKEN``). Without a token from today, alert and keep checking until
   the entry window ends.
3. Wait for the pre-open job to load the previous session's candles (it starts when the
   login writes the token file), then build the universe from the database (fail closed on
   missing compliance evidence).
4. Find today's paper run or create it. After a restart the run is resumed: the paper
   exchange is rebuilt from the database, open positions and today's one-try keys are
   restored, and the strategies are warmed up from today's stored live bars.
5. Reconcile at start-up before any entry, then every minute, and at the end of the day.
6. Run the event loop until the close plus the bar delay: feed events go through a bounded
   queue (overflow trips a latching breaker, ADR-0005); the clock drives bars, exits, the
   exit ladder and breakers every second; operator commands are polled every second.
7. Finish: ledger, ``SESSION_END``, end-of-day reconciliation, the run marked COMPLETED and
   an end-of-day alert.

Market data comes from Kite's WebSocket (read only). Orders go only to the in-process
``PaperBroker`` through the rate limiter: no code path here reaches a Kite order endpoint.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, and_, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from algot.alerts.outbox import event_with_alert
from algot.backtest.families import FAMILIES
from algot.backtest.universe import DayUniverse, UniverseBuilder
from algot.broker.marketdata import AuthError, FeedEvent, TickFeed
from algot.broker.paper import PaperBroker
from algot.broker.ratelimit import RateLimitedBroker
from algot.clock import IST, Clock
from algot.domain.types import Side
from algot.engine.bands import exchange_band_limits
from algot.engine.commands import CommandProcessor
from algot.engine.session import SessionRefused, TradingSession, plan_session
from algot.marketdata.bars import Bar as LiveBar
from algot.marketdata.bars import BarBuilder, BarFlag
from algot.marketdata.calendar import CalendarError, NseCalendar, SessionDay
from algot.marketdata.live import (
    LiveBarService,
    TickRecorder,
    compress_finished_recordings,
    next_part_path,
    session_until,
)
from algot.oms import store
from algot.oms.manager import InstrumentRef, OrderManager
from algot.oms.reconcile import reconcile
from algot.persistence.audit import save_broker_login, save_universe
from algot.persistence.models import Candle1m, ConfigVersion, Run, table_of
from algot.settings import Settings
from algot.strategy.base import Strategy

log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[3]
LOOKBACK_DAYS = 60
TOKEN_RETRY = timedelta(seconds=60)
HISTORY_RETRY = timedelta(seconds=5)
HISTORY_WAIT = timedelta(minutes=10)  # the load takes about 2 minutes (docs/oms.md 18b)
TOKEN_FRESH_FROM = time(6, 0)  # Kite access tokens expire at 6 AM the next day
RUNS = table_of(Run)


class DayRefused(Exception):
    """Today's session cannot run (the reason is the message)."""


# ---------------------------------------------------------------- helpers


def read_access_token(path: Path, *, fresh_after: datetime) -> str | None:
    """The token in an env file written by ``algot kite login``, if written after
    ``fresh_after`` (an older one has expired). Never logged."""
    try:
        if datetime.fromtimestamp(path.stat().st_mtime, tz=IST) < fresh_after:
            return None
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        key, _, value = line.partition("=")
        if key.strip() == "ALGOT_KITE_ACCESS_TOKEN" and value.strip():
            return value.strip()
    return None


def default_strategies() -> list[Strategy]:
    """Both families, both sides, frozen default parameters (docs/oms.md point 7)."""
    out: list[Strategy] = []
    for fam in (FAMILIES["orb"], FAMILIES["vwap"]):
        for side in (Side.LONG, Side.SHORT):
            out.append(fam.make(side, fam.defaults))
    return out


def history_load_result(db: Engine, day: date, login_at: datetime) -> str | None:
    """How the load of the previous session's candles for ``day`` ended: "OK", "FAILED", or
    None while it has not finished. ``deploy/preopen.sh`` records it as the ``backfill``
    PREOPEN_STEP event. A failure from before ``login_at`` belongs to an earlier login and is
    ignored; a success counts whenever it happened today."""
    with db.begin() as conn:
        result = conn.execute(
            text(
                "SELECT payload->>'result' FROM events"
                " WHERE type = 'PREOPEN_STEP' AND occurred_at >= :day_start"
                " AND payload->>'step' = 'backfill' AND payload->>'day' = :day"
                " AND (payload->>'result' = 'OK' OR occurred_at >= :login_at)"
                " ORDER BY occurred_at DESC, id DESC LIMIT 1"
            ),
            {
                "day": day.isoformat(),
                "day_start": datetime.combine(day, time(0, 0), tzinfo=IST),
                "login_at": login_at,
            },
        ).scalar_one_or_none()
    return None if result is None else str(result)


def session_started(db: Engine, run_id: uuid.UUID) -> bool:
    """Whether this run already built a universe, so this start is a mid-session restart."""
    with db.begin() as conn:
        return bool(
            conn.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM events WHERE type = 'UNIVERSE_EXCLUSIONS'"
                    " AND payload->>'run_id' = :run_id)"
                ),
                {"run_id": str(run_id)},
            ).scalar_one()
        )


def db_universe(db: Engine, day: date) -> tuple[DayUniverse, int | None]:
    from algot.backtest.db import DbDataset

    # F&O membership on D is the previous session's list (docs/oms.md item 17), the same
    # for paper and live.
    ds = DbDataset(
        db, day - timedelta(days=LOOKBACK_DAYS), day, fo_membership_from_previous_session=True
    )
    if day not in ds.calendar():
        raise DayRefused(f"{day} is not in trading_calendar; run 'algot data calendar-sync'")
    return UniverseBuilder(ds).build(day), ds.index_token


def live_bars_today(
    db: Engine, tokens: Sequence[int], start: datetime, end: datetime
) -> list[LiveBar]:
    """Live bars stored earlier today (to warm up strategies after a restart)."""
    c = table_of(Candle1m)
    with db.begin() as conn:
        rows = conn.execute(
            select(c)
            .where(
                and_(
                    c.c.source == "live",
                    c.c.instrument_token.in_(list(tokens)),
                    c.c.ts >= start,
                    c.c.ts < end,
                )
            )
            .order_by(c.c.ts, c.c.instrument_token)
        ).all()
    return [
        LiveBar(
            instrument_token=int(r.instrument_token),
            ts=r.ts,
            open=Decimal(r.open),
            high=Decimal(r.high),
            low=Decimal(r.low),
            close=Decimal(r.close),
            volume=int(r.volume),
            unattributed_volume=int(r.unattributed_volume),
            flags=BarFlag(int(r.quality_flags)),
            tick_count=0,
        )
        for r in rows
    ]


def session_notes(day: date, mode: str = "paper") -> str:
    return f"{mode} session {day.isoformat()}"


def find_or_create_run(
    db: Engine, settings: Settings, day: date, git_sha: str
) -> tuple[uuid.UUID, uuid.UUID, str]:
    """(run id, config version id, 'new' | 'resumed' | 'completed') for today's run in the
    settings' mode (paper or live)."""
    mode = settings.config.environment
    notes = session_notes(day, mode)
    cv_table = table_of(ConfigVersion)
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
        existing = conn.execute(
            select(RUNS.c.id, RUNS.c.status, RUNS.c.config_version_id)
            .where(and_(RUNS.c.mode == mode, RUNS.c.notes == notes))
            .order_by(RUNS.c.started_at.desc())
            .limit(1)
        ).one_or_none()
        if existing is not None and existing.status in ("RUNNING", "COMPLETED"):
            state = "resumed" if existing.status == "RUNNING" else "completed"
            # A resumed run keeps its config version: orders record the one they were made with.
            return existing.id, existing.config_version_id, state
        run = conn.execute(
            insert(RUNS)
            .values(mode=mode, git_sha=git_sha, config_version_id=cv, notes=notes)
            .returning(RUNS.c.id)
        ).scalar_one()
    return uuid.UUID(str(run)), uuid.UUID(str(cv)), "new"


# ---------------------------------------------------------------- the daemon


@dataclass(frozen=True, slots=True)
class DayResult:
    day: date
    run_id: uuid.UUID
    summary: dict[str, Any]


TRADING_MODES = ("paper", "live")


class TradingDaemon:
    """One session per trading day, the same for paper and live (ADR-0008)."""

    def __init__(
        self,
        settings: Settings,
        db: Engine,
        *,
        clock: Clock,
        gate: Callable[[], Awaitable[None]],
        feed_factory: Callable[[str], TickFeed] | None = None,
        access_token: Callable[[datetime], str | None] | None = None,
        universe_loader: Callable[[date], tuple[DayUniverse, int | None]] | None = None,
        strategies: Callable[[], list[Strategy]] = default_strategies,
        calendar: NseCalendar | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        tick_seconds: float = 1.0,
        git_sha: str = "unknown",
        limiter_time: tuple[Callable[[], float], Callable[[float], Awaitable[None]]] | None = None,
    ) -> None:
        self.settings = settings
        self.cfg = settings.config
        if self.cfg.environment not in TRADING_MODES:
            raise ValueError(f"the trading daemon runs paper or live, not {self.cfg.environment}")
        self.mode: str = self.cfg.environment
        self.db = db
        self.clock = clock
        self.gate = gate
        self.feed_factory = feed_factory or self._kite_feed
        self.access_token = access_token or self._token_from_file
        self.universe_loader = universe_loader or (lambda d: db_universe(db, d))
        self.strategies = strategies
        self.calendar = calendar
        self.sleep = sleep
        self.tick_seconds = tick_seconds
        self.git_sha = git_sha
        self.limiter_time = limiter_time  # (monotonic, sleep) for the rate limiter; tests only
        self.commands = CommandProcessor(
            db, mode=self.mode, now=clock.now, session_close=self.cfg.session.close
        )
        self.session: TradingSession | None = None
        self._background: set[asyncio.Task[None]] = set()
        self.results: list[DayResult] = []
        self.processed = 0  # feed events handled by the session (tests and logs)
        self.iterations = 0  # passes of the session loop
        self._done: set[date] = set()
        self._token_origin: tuple[str, datetime | None] = ("injected", None)

    # ------------------------------------------------------------ defaults

    def _kite_feed(self, access_token: str) -> TickFeed:
        from algot.broker.kite import KiteTickFeed

        key = self.settings.secrets.kite_api_key
        if key is None:
            raise DayRefused("ALGOT_KITE_API_KEY is not set")
        return KiteTickFeed(key.get_secret_value(), access_token, now=self.clock.now)

    def _token_from_file(self, fresh_after: datetime) -> str | None:
        path = Path(self.cfg.paper.kite_session_file)
        if not path.is_absolute():
            path = REPO_ROOT / path
        token = read_access_token(path, fresh_after=fresh_after)
        if token is not None:
            self._token_origin = ("file", datetime.fromtimestamp(path.stat().st_mtime, tz=IST))
        elif self.settings.secrets.kite_access_token is not None:
            token = self.settings.secrets.kite_access_token.get_secret_value() or None
            self._token_origin = ("env", None)
        return token

    # ------------------------------------------------------------ scheduling

    def _alert(self, type_: str, payload: dict[str, Any], severity: Any, body: str) -> None:
        with self.db.begin() as conn:
            event_with_alert(
                conn,
                type_,
                {"mode": self.mode, **payload},
                self.clock.now(),
                severity=severity,
                body=body,
            )

    @staticmethod
    def _ticks_dir(cfg: Any) -> Path:
        data_dir = Path(cfg.market_data.data_dir)
        if not data_dir.is_absolute():
            data_dir = REPO_ROOT / data_dir
        return data_dir / "ticks"

    @staticmethod
    async def _compress_recordings(ticks_dir: Path, keep: Path | None = None) -> None:
        """Gzip closed recordings in a worker thread; a failure never reaches trading."""
        try:
            await asyncio.to_thread(compress_finished_recordings, ticks_dir, keep=keep)
        except Exception:
            log.exception("tick recording compression failed")

    def _tick_recorder(self, cfg: Any, day: date) -> TickRecorder | None:
        """Raw tick recorder, or None when off or the disk is already low. Never raises."""
        if not cfg.paper.record_ticks:
            return None
        min_free = int(cfg.paper.record_min_free_gb * 2**30)

        def stopped(reason: str) -> None:
            self._alert(
                "tick_recording_stopped",
                {"reason": reason},
                "CRITICAL",
                f"Audit data is being lost: tick recording stopped ({reason}). "
                "Trading continues. Free disk space or move old recordings off the server.",
            )

        try:
            ticks_dir = self._ticks_dir(cfg)
            ticks_dir.mkdir(parents=True, exist_ok=True)
            today = next_part_path(ticks_dir, day, self.mode)
            free = shutil.disk_usage(ticks_dir).free
            if free < min_free:
                stopped(f"not started: free disk {free // 2**20} MB is under the minimum")
                return None
            return TickRecorder(today, min_free_bytes=min_free, on_stop=stopped)
        except OSError as exc:
            stopped(f"not started: {exc}")
            return None

    def _calendar(self) -> NseCalendar:
        if self.calendar is None:
            self.calendar = NseCalendar.load()
        return self.calendar

    async def _wait(self, stop: asyncio.Event, seconds: float) -> None:
        if stop.is_set():
            return
        if self.sleep is not asyncio.sleep:  # tests: a simulated sleep
            await self.sleep(seconds)
            return
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), seconds)

    async def run(self, stop: asyncio.Event) -> None:
        """Run sessions day after day until ``stop`` is set."""
        while not stop.is_set():
            now = self.clock.now()
            day = now.astimezone(IST).date()
            if day not in self._done:
                try:
                    sd = self._calendar().day(day, "FO")
                except CalendarError as exc:
                    self._done.add(day)
                    self._alert(
                        "SESSION_SKIPPED", {"day": day.isoformat()}, "CRITICAL", f"{day}: {exc}"
                    )
                    continue
                if not sd.is_trading:
                    self._done.add(day)
                else:
                    start = datetime.combine(day, self.cfg.session.universe_build, tzinfo=IST)
                    end = session_until(
                        sd.close_at(),
                        timedelta(seconds=self.cfg.market_data.bar_close_delay_seconds),
                    )
                    if now >= end:
                        self._done.add(day)
                    elif now >= start:
                        await self._run_day_safely(day, sd, stop)
                        self._done.add(day)
                        continue
            await self.commands.poll(None)
            await self._wait(stop, self.cfg.engine.command_poll_seconds)

    async def _run_day_safely(self, day: date, sd: SessionDay, stop: asyncio.Event) -> None:
        try:
            result = await self.run_day(day, sd, stop)
        except (DayRefused, SessionRefused) as exc:
            log.warning("%s session refused: %s", self.mode, exc)
            self._alert(
                "SESSION_REFUSED",
                {"day": day.isoformat(), "reason": str(exc)},
                "WARNING",
                f"No {self.mode} session on {day}: {exc}",
            )
            return
        finally:
            self.session = None
        if result is not None:
            self.results.append(result)

    # ------------------------------------------------------------ one day

    async def _wait_for_token(
        self, day: date, entry_end: datetime, stop: asyncio.Event
    ) -> str | None:
        fresh_after = datetime.combine(day, TOKEN_FRESH_FROM, tzinfo=IST)
        alerted = False
        while not stop.is_set():
            token = self.access_token(fresh_after)
            if token:
                return token
            if not alerted:
                alerted = True
                self._alert(
                    "KITE_LOGIN_NEEDED",
                    {"day": day.isoformat()},
                    "CRITICAL",
                    f"Kite login needed for today's {self.mode} session: run 'algot kite login'",
                )
            if self.clock.now() >= entry_end:
                return None
            await self.commands.poll(None)
            await self._wait(stop, TOKEN_RETRY.total_seconds())
        return None

    async def _wait_for_history(
        self, day: date, login_at: datetime, entry_end: datetime, stop: asyncio.Event
    ) -> None:
        """Wait until the pre-open job has loaded the previous session's candles.

        Without them the universe silently loses every stock not loaded yet (16 Dec 2026: 82
        stocks instead of about 180 after a login at 11:13). The wait is bounded: if the load
        failed or does not finish in time, alert and go on; the universe then excludes what is
        missing (fail closed), as before.
        """
        deadline = min(self.clock.now() + HISTORY_WAIT, entry_end)
        waiting = False
        while not stop.is_set():
            result = history_load_result(self.db, day, login_at)
            if result == "OK":
                return
            if result is not None or self.clock.now() >= deadline:
                reason = "failed to load" if result is not None else "did not load in time"
                self._alert(
                    "HISTORY_NOT_LOADED",
                    {"day": day.isoformat(), "reason": reason},
                    "WARNING",
                    f"The previous session's candles {reason}. Today's {self.mode} session "
                    "starts anyway, without the stocks that lack them",
                )
                return
            if not waiting:
                waiting = True
                log.info("waiting for the previous session's candles before the universe build")
            await self.commands.poll(None)
            await self._wait(stop, HISTORY_RETRY.total_seconds())

    def _check_order_broker(self) -> None:
        """The one place paper and live differ: which broker takes the orders. Paper uses the
        in-process ``PaperBroker``; there is no Kite order adapter before M6 (CLAUDE.md hard
        rule 1, ADR-0021), so a live day is refused before a run is created."""
        if self.mode != "paper":
            raise DayRefused("no live order broker before M6; live mode does not trade")

    async def run_day(self, day: date, sd: SessionDay, stop: asyncio.Event) -> DayResult | None:
        cfg = self.cfg
        plan = plan_session(day, sd.open_time, sd.close_time, cfg.session)
        self._check_order_broker()
        run_id, cv, state = find_or_create_run(self.db, self.settings, day, self.git_sha)
        if state == "completed":
            log.info("today's %s session already completed", self.mode)
            return None
        token = await self._wait_for_token(day, plan.entry_end, stop)
        if token is None:
            if stop.is_set():
                return None
            raise DayRefused("no Kite access token from today before the entry window ended")
        source, file_mtime = self._token_origin
        save_broker_login(
            self.db,
            day=day,
            source=source,
            token_file_mtime=file_mtime,
            expires_at=datetime.combine(day + timedelta(days=1), TOKEN_FRESH_FROM, tzinfo=IST),
            now=self.clock.now(),
        )
        # Only a token file starts the pre-open Kite job. A mid-session restart never waits: it
        # may have open positions to manage.
        if file_mtime is not None and not session_started(self.db, run_id):
            await self._wait_for_history(day, file_mtime, plan.entry_end, stop)
            if stop.is_set():
                return None
        universe, index_token = self.universe_loader(day)
        save_universe(
            self.db,
            universe,
            mode=self.mode,
            run_id=run_id,
            config_version_id=cv,
            now=self.clock.now(),
        )
        if not universe.members:
            raise DayRefused("empty universe (missing data or compliance evidence?)")
        ticks = {t: Decimal(m.ctx.tick_paise) / 100 for t, m in universe.members.items()}
        paper = PaperBroker(
            tick_sizes=ticks,
            now=self.clock.now,
            slippage_ticks=cfg.paper.slippage_ticks,
            volume_cap_pct=cfg.paper.volume_cap_pct,
            bands=exchange_band_limits(universe.members),
            margin_capital=cfg.capital.capital_inr * cfg.capital.leverage,
        )
        if state == "resumed":
            with self.db.begin() as conn:
                orders, trades = store.broker_view(conn, run_id)
            paper.restore(orders, trades)
        rl = cfg.rate_limits
        timing: dict[str, Any] = {}
        if self.limiter_time is not None:
            timing = {"monotonic": self.limiter_time[0], "sleep": self.limiter_time[1]}
        broker = RateLimitedBroker(
            paper,
            orders_per_second=rl.orders_per_second,
            orders_per_minute=rl.orders_per_minute,
            reads_per_second=rl.reads_per_second,
            **timing,
        )
        instruments = {
            t: InstrumentRef(t, "NSE", m.ctx.symbol, ticks[t]) for t, m in universe.members.items()
        }
        oms = OrderManager(
            self.db,
            broker,
            run_id=run_id,
            config_version_id=cv,
            instruments=instruments,
            oms=cfg.oms,
            gate=self.gate,
            now=self.clock.now,
            band_limits=exchange_band_limits(universe.members),
        )
        delay = timedelta(seconds=cfg.market_data.bar_close_delay_seconds)
        recorder = self._tick_recorder(cfg, day)
        if cfg.paper.record_ticks:  # earlier parts: in the background, never delay the session
            task = asyncio.create_task(
                self._compress_recordings(
                    self._ticks_dir(cfg), keep=recorder.path if recorder else None
                )
            )
            self._background.add(task)
            task.add_done_callback(self._background.discard)
        bars = LiveBarService(
            BarBuilder(plan.open_at, plan.close_at, close_delay=delay),
            self.db,
            self.clock.now,
            recorder=recorder,
            reset_alert_count=cfg.market_data.reset_alert_count,
        )
        session = TradingSession(
            db=self.db,
            oms=oms,
            paper=paper,
            bars=bars,
            strategies=self.strategies(),
            universe=universe,
            cfg=cfg,
            plan=plan,
            now=self.clock.now,
            run_mode=self.mode,
            index_token=index_token,
        )
        session.reconciled = False  # no entries before the start-up reconciliation
        self.session = session
        session.start()
        tokens = sorted({*universe.members, *([index_token] if index_token else [])})
        if state == "resumed":
            session.resume(live_bars_today(self.db, tokens, plan.open_at, self.clock.now()))
        recon = await reconcile(
            self.db, broker, oms, trigger="startup", now=self.clock.now, mode=self.mode
        )
        session.on_reconciliation(mismatch=recon.mismatch, foreign=recon.foreign)

        queue: asyncio.Queue[FeedEvent] = asyncio.Queue(maxsize=cfg.engine.event_queue_max)
        feed = self.feed_factory(token)
        pump = asyncio.create_task(self._pump(feed, tokens, queue, session), name="feed")
        until = session_until(plan.close_at, delay)
        next_clock = next_cmd = self.clock.now()
        next_recon = self.clock.now() + timedelta(seconds=cfg.engine.reconcile_interval_seconds)
        try:
            while not stop.is_set() and self.clock.now() < until:
                event: FeedEvent | None = None
                try:
                    event = await asyncio.wait_for(queue.get(), self.tick_seconds)
                except TimeoutError:
                    event = None
                if event is not None:
                    await session.on_feed(event)
                    self.processed += 1
                now = self.clock.now()
                if now >= next_clock:
                    await session.on_clock()
                    next_clock = now + timedelta(seconds=1)
                if now >= next_cmd:
                    await self.commands.poll(session)
                    next_cmd = now + timedelta(seconds=cfg.engine.command_poll_seconds)
                if oms.incidents.has_open():  # closure needs reconciliations 5 s apart
                    next_recon = min(next_recon, now + timedelta(seconds=5))
                if now >= next_recon:
                    r = await reconcile(
                        self.db, broker, oms, trigger="minute", now=self.clock.now, mode=self.mode
                    )
                    session.on_reconciliation(mismatch=r.mismatch, foreign=r.foreign)
                    # An open incident closes on two clean reconciliations 5 s apart (A-INCIDENT).
                    gap = 5 if oms.incidents.has_open() else cfg.engine.reconcile_interval_seconds
                    next_recon = now + timedelta(seconds=gap)
                self.iterations += 1
        finally:
            pump.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pump
        if stop.is_set() and self.clock.now() < until:
            log.info("engine stopping mid-session; the run resumes on restart")
            return None
        while not queue.empty():  # events already received belong to the session
            await session.on_feed(queue.get_nowait())
        summary = await session.finish()
        bars.finish()
        eod = await reconcile(
            self.db, broker, oms, trigger="eod", now=self.clock.now, mode=self.mode
        )
        summary["reconciliation"] = eod.outcome
        summary["breakers"] = sorted(session.breakers)
        with self.db.begin() as conn:
            conn.execute(
                update(RUNS)
                .where(RUNS.c.id == run_id)
                .values(status="COMPLETED", ended_at=self.clock.now())
            )
            event_with_alert(
                conn,
                f"{self.mode.upper()}_DAY_END",
                {"mode": self.mode, **summary},
                self.clock.now(),
                severity="INFO" if eod.outcome != "MISMATCH" else "CRITICAL",
                body=(
                    f"{self.mode.capitalize()} day end {day}: {summary['approved']} entries, "
                    f"{summary['open_positions']} open, reconciliation {eod.outcome}"
                ),
            )
        if recorder is not None:  # the day is complete: now the slow gzip, off the loop
            await self._compress_recordings(recorder.path.parent)
        return DayResult(day, run_id, summary)

    async def _pump(
        self,
        feed: TickFeed,
        tokens: Sequence[int],
        queue: asyncio.Queue[FeedEvent],
        session: TradingSession,
    ) -> None:
        """Feed events into the bounded queue. Overflow drops the event and trips a latching
        breaker (ADR-0005); a refused login alerts and ends the feed (data then goes stale)."""
        try:
            async for event in feed.events(tokens):
                try:
                    queue.put_nowait(event)
                except asyncio.QueueFull:
                    session.trip("queue_overflow", "event queue full; a feed event was dropped")
        except AuthError as exc:
            self._alert(
                "KITE_FEED_REJECTED",
                {"day": session.plan.day.isoformat()},
                "CRITICAL",
                f"Kite feed refused the login: {exc}; run 'algot kite login' and restart",
            )
        except Exception as exc:
            log.exception("market data feed failed")
            self._alert(
                "KITE_FEED_FAILED",
                {"day": session.plan.day.isoformat(), "error": type(exc).__name__},
                "CRITICAL",
                f"Market data feed stopped ({type(exc).__name__}); entries stop on stale data",
            )


PaperDaemon = TradingDaemon  # the M4c name, kept for callers and tests


__all__ = [
    "DayRefused",
    "DayResult",
    "PaperDaemon",
    "TradingDaemon",
    "db_universe",
    "default_strategies",
    "find_or_create_run",
    "history_load_result",
    "live_bars_today",
    "read_access_token",
    "session_started",
]
