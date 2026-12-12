"""One paper trading session: ticks -> bars -> strategies -> risk -> OMS (M4b).

The session owns the bar service and drives the OMS. It is the same code for live ticks, a
replayed recording and synthetic ticks: only the feed and the clock differ (ADR-0008).

Per closed minute (all instruments' bars for that minute):

1. Exits on the bar close, as in the backtester: flatten from ``session.flatten``, the
   strategy's time exit, or a target closed beyond.
2. Strategy proposals, highest priority first, one per family and instrument per day,
   inside the entry window: sizing (spec 4.5), then the runtime pre-trade check with
   exposure measured from the database (working and UNKNOWN orders included). Every
   proposal is recorded as a signal and a risk decision, approved or not.

On the clock (every second in live, every event in replay):

- Exit ladder (addendum P0-01): an exit starts as a marketable limit at the first
  offset from the last price and steps to the next offset every ``step_seconds``; after the
  last offset it goes to the circuit band.
- From ``session.flatten`` every open position is exited and working entries cancelled.
- At ``session.flatten_escalate`` a position still open raises a CRITICAL alert and blocks
  the next session until the operator clears it (FR-09, A-DAY-END).

The session refuses to trade a day whose continuous session closes earlier than five
minutes after ``flatten_escalate`` (the 15:15 closes of Aug to Dec 2026): frozen exit times
are never moved silently.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Engine, and_, func, insert, select

from algot.backtest.universe import DayUniverse, Member
from algot.broker.marketdata import FeedEvent, FeedTicks
from algot.broker.paper import PaperBroker
from algot.domain.types import Bar, EntryProposal, Side
from algot.marketdata.bars import Bar as LiveBar
from algot.marketdata.live import LiveBarService
from algot.oms import store
from algot.oms.manager import OrderManager
from algot.persistence.events import record_event
from algot.persistence.models import AlertOutbox, Event, table_of
from algot.risk.costs import CostModel
from algot.risk.pretrade import (
    EngineFlags,
    Exposure,
    RuntimeLimits,
    pretrade_check,
    venture_loss,
    venture_stop_breached,
)
from algot.risk.sizing import SizingLimits, size_entry
from algot.settings import AppConfig, SessionConfig
from algot.strategy.base import Strategy

log = logging.getLogger(__name__)

IST = ZoneInfo("Asia/Kolkata")
CLOSE_MARGIN = timedelta(minutes=5)
BLOCK_EVENT = "NEXT_SESSION_BLOCKED"
UNBLOCK_EVENT = "NEXT_SESSION_UNBLOCKED"


class SessionRefused(Exception):
    """The day cannot be traded under the frozen session times."""


@dataclass(frozen=True, slots=True)
class SessionPlan:
    day: date
    open_at: datetime
    close_at: datetime  # end of continuous trading
    entry_start: datetime
    entry_end: datetime
    flatten_at: datetime
    escalate_at: datetime


def plan_session(
    day: date, open_time: time | None, close_time: time | None, cfg: SessionConfig
) -> SessionPlan:
    """Session times for ``day`` from the trading calendar's continuous-session close."""
    if open_time is None or close_time is None:
        raise SessionRefused(f"{day} is not a trading day")

    def at(t: time) -> datetime:
        return datetime.combine(day, t, tzinfo=IST)

    close_at = at(close_time)
    escalate_at = at(cfg.flatten_escalate)
    if close_at < escalate_at + CLOSE_MARGIN:
        raise SessionRefused(
            f"{day}: continuous trading ends at {close_time}, before "
            f"{cfg.flatten_escalate} + 5 min; frozen exit times would not fit (spec v1.1 needed)"
        )
    return SessionPlan(
        day=day,
        open_at=at(open_time),
        close_at=close_at,
        entry_start=at(cfg.entry_window_start),
        entry_end=at(cfg.entry_window_end),
        flatten_at=at(cfg.flatten),
        escalate_at=escalate_at,
    )


def _to_domain(b: LiveBar) -> Bar:
    return Bar(
        ts=b.ts.astimezone(IST),
        open=float(b.open),
        high=float(b.high),
        low=float(b.low),
        close=float(b.close),
        volume=b.volume,
        flags=int(b.flags),
    )


def _round(price: Decimal, tick: Decimal, *, up: bool) -> Decimal:
    steps = (price / tick).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR)
    return steps * tick


@dataclass(slots=True)
class _Open:
    position_id: uuid.UUID
    proposal: EntryProposal
    member: Member
    exit_reason: str | None = None
    exit_step: int = 0
    last_step_at: datetime | None = None


@dataclass(slots=True)
class SessionStats:
    signals: int = 0
    approved: int = 0
    rejected: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    exits: dict[str, int] = field(default_factory=lambda: defaultdict(int))


class TradingSession:
    def __init__(
        self,
        *,
        db: Engine,
        oms: OrderManager,
        paper: PaperBroker,
        bars: LiveBarService,
        strategies: Sequence[Strategy],
        universe: DayUniverse,
        cfg: AppConfig,
        plan: SessionPlan,
        now: Callable[[], datetime],
        run_mode: str = "paper",
        index_token: int | None = None,
        cost_model: CostModel | None = None,
    ) -> None:
        self.db = db
        self.oms = oms
        self.paper = paper
        self.bars = bars
        self.strategies = list(strategies)
        self.universe = universe
        self.cfg = cfg
        self.plan = plan
        self.now = now
        self.run_mode = run_mode
        self.index_token = index_token
        self.costs = cost_model or CostModel()
        self.limits = RuntimeLimits.from_config(cfg)
        capital = float(cfg.capital.capital_inr)
        self.sizing = SizingLimits(
            risk_per_trade=capital * float(cfg.risk.risk_per_trade_pct) / 100,
            notional_cap=float(self.limits.position_notional_cap),
        )
        self.open: dict[uuid.UUID, _Open] = {}
        self.taken: set[tuple[str, int]] = set()
        self.last_price: dict[int, Decimal] = {}
        self.last_tick_at: datetime | None = None
        self.stats = SessionStats()
        self._done_minutes: set[datetime] = set()
        self._flattened = False
        self._escalated = False
        self._blocked_reason: str | None = None

    # ================================================================ lifecycle

    def start(self) -> None:
        ctx = {t: m.ctx for t, m in self.universe.members.items()}
        for s in self.strategies:
            s.start_day(self.plan.day, ctx)
        with self.db.begin() as conn:
            if _previous_day_blocked(conn, self.plan.day, self.run_mode):
                self._blocked_reason = "previous_day_unresolved"
            record_event(
                conn,
                "SESSION_START",
                {
                    "day": self.plan.day.isoformat(),
                    "mode": self.run_mode,
                    "instruments": len(self.universe.members),
                    "strategies": [f"{s.family}:{s.side.value}" for s in self.strategies],
                    "blocked": self._blocked_reason,
                    "close_at": self.plan.close_at.isoformat(),
                },
                self.now(),
            )

    async def finish(self) -> dict[str, Any]:
        await self.on_clock()
        await self.oms.sync()
        summary = {
            "day": self.plan.day.isoformat(),
            "signals": self.stats.signals,
            "approved": self.stats.approved,
            "rejected": dict(self.stats.rejected),
            "exits": dict(self.stats.exits),
            "open_positions": len(self.open),
        }
        with self.db.begin() as conn:
            self._ledger(conn)
            record_event(conn, "SESSION_END", summary, self.now())
        return summary

    # ================================================================ inputs

    async def on_feed(self, event: FeedEvent) -> None:
        if isinstance(event, FeedTicks):
            for t in event.ticks:
                self.last_price[t.instrument_token] = t.last_price
            self.last_tick_at = event.received_at
            if self.paper.on_ticks(event):
                await self.oms.sync()
                self._drop_closed()
        await self._on_bars(self.bars.handle(event))
        await self._timed()

    async def on_clock(self) -> None:
        await self._on_bars(self.bars.on_clock())
        await self._timed()

    # ================================================================ bar close

    async def _on_bars(self, bars: Sequence[LiveBar]) -> None:
        by_minute: dict[datetime, dict[int, Bar]] = defaultdict(dict)
        for b in bars:
            by_minute[b.ts][b.instrument_token] = _to_domain(b)
        for ts in sorted(by_minute):
            if ts in self._done_minutes:
                continue
            self._done_minutes.add(ts)
            minute = by_minute[ts]
            index_bar = minute.pop(self.index_token, None) if self.index_token else None
            ist = ts.astimezone(IST)
            await self._exits_on_close(ist, minute)
            proposals: list[EntryProposal] = []
            for s in self.strategies:
                proposals.extend(s.on_bar_close(ist, minute, index_bar))
            if proposals:
                await self._entries(proposals)

    async def _exits_on_close(self, ts: datetime, bars: Mapping[int, Bar]) -> None:
        close_t = (ts + timedelta(minutes=1)).timetz().replace(tzinfo=None)
        flatten_t = self.plan.flatten_at.timetz().replace(tzinfo=None)
        for pos in list(self.open.values()):
            if pos.exit_reason is not None:
                continue
            p = pos.proposal
            reason: str | None = None
            bar = bars.get(p.token)
            if close_t >= flatten_t:
                reason = "flatten"
            elif close_t >= p.time_exit:
                reason = "time"
            elif p.target is not None and bar is not None:
                hit = bar.close >= p.target if p.side is Side.LONG else bar.close <= p.target
                if hit:
                    reason = "target"
            if reason is not None:
                await self._start_exit(pos, reason)

    async def _entries(self, proposals: list[EntryProposal]) -> None:
        proposals.sort(key=lambda p: (-p.priority, p.token, p.side.value))
        now = self.now()
        for p in proposals:
            self.stats.signals += 1
            key = (p.family, p.token)
            member = self.universe.members.get(p.token)
            reason: str | None = None
            qty = 0
            checks: dict[str, Any] = {}
            if key in self.taken:
                reason = "one_per_day"
            elif not self.plan.entry_start <= now <= self.plan.entry_end:
                reason = "entry_window"
            elif member is None:  # pragma: no cover - strategies only see members
                reason = "not_in_universe"
            else:
                self.taken.add(key)
                sizing = size_entry(
                    ref_price=p.ref_price,
                    stop=p.stop_trigger,
                    atr=member.ctx.atr,
                    bucket=member.bucket,
                    tick=member.ctx.tick,
                    limits=self.sizing,
                    model=self.costs,
                )
                if not sizing.approved:
                    reason = f"sizing:{sizing.reason}"
                else:
                    decision = pretrade_check(
                        qty=sizing.qty,
                        limit_price=Decimal(str(p.limit_price)),
                        limits=self.limits,
                        exposure=self._exposure(),
                        flags=self._flags(),
                    )
                    checks = decision.checks
                    reason = None if decision.approved else f"risk:{decision.reason}"
                    qty = decision.qty
            await self._record_and_submit(p, member, qty, reason, checks)

    async def _record_and_submit(
        self,
        p: EntryProposal,
        member: Member | None,
        qty: int,
        reason: str | None,
        checks: dict[str, Any],
    ) -> None:
        version = self._version(p)
        with self.db.begin() as conn:
            signal_id = store.record_signal(
                conn,
                run_id=self.oms.run_id,
                strategy_version=version,
                instrument_token=p.token,
                bar_ts=p.signal_ts,
                side=p.side.value,
                entry=Decimal(str(p.ref_price)),
                stop=Decimal(str(p.stop_trigger)),
                target=None if p.target is None else Decimal(str(p.target)),
                features={
                    **{k: v for k, v in p.features.items() if _jsonable(v)},
                    "family": p.family,
                    "limit": str(p.limit_price),
                    "stop_limit": str(p.stop_limit),
                    "priority": p.priority,
                    "time_exit": p.time_exit.isoformat(),
                },
            )
            decision_id = store.record_decision(
                conn,
                signal_id=signal_id,
                approved=reason is None,
                qty=qty,
                reason=reason,
                checks=checks,
            )
        if reason is not None:
            self.stats.rejected[reason] += 1
            return
        assert member is not None  # noqa: S101 - approved proposals have a member
        self.stats.approved += 1
        pid = await self.oms.open_entry(
            proposal=p, qty=qty, strategy_version=version, risk_decision_id=decision_id
        )
        self.open[pid] = _Open(pid, p, member)
        self._drop_closed()

    def _version(self, p: EntryProposal) -> str:
        for s in self.strategies:
            if s.family == p.family and s.side is p.side:
                return s.version
        return p.family  # pragma: no cover - a proposal comes from one of the strategies

    # ================================================================ exits

    def _exit_price(self, pos: _Open) -> Decimal | None:
        p = pos.proposal
        tick = Decimal(pos.member.ctx.tick_paise) / 100
        long = p.side is Side.LONG
        offsets = self.cfg.exit_pricing.ladder_offsets_pct
        if pos.exit_step < len(offsets):
            ltp = self.last_price.get(p.token)
            if ltp is None:
                return None
            off = offsets[pos.exit_step] / 100
            raw = ltp * (1 - off) if long else ltp * (1 + off)
        else:  # past the ladder: the circuit band, never beyond it
            raw = Decimal(str(pos.member.ctx.band_low if long else pos.member.ctx.band_high))
        price = _round(raw, tick, up=not long)
        return price if price > 0 else tick

    async def _start_exit(self, pos: _Open, reason: str) -> None:
        pos.exit_reason = reason
        pos.exit_step = 0
        pos.last_step_at = self.now()
        self.stats.exits[reason] += 1
        price = self._exit_price(pos)
        if price is None:
            await self.oms.cancel_entry(pos.position_id)
            return
        await self.oms.exit_position(pos.position_id, price, reason)
        self._drop_closed()

    async def _timed(self) -> None:
        now = self.now()
        step = timedelta(seconds=self.cfg.exit_pricing.step_seconds)
        ladder = len(self.cfg.exit_pricing.ladder_offsets_pct)
        for pos in list(self.open.values()):
            if pos.exit_reason is None or pos.last_step_at is None:
                continue
            if now - pos.last_step_at >= step and pos.exit_step < ladder:
                pos.exit_step += 1
                pos.last_step_at = now
                price = self._exit_price(pos)
                if price is not None:
                    await self.oms.exit_position(pos.position_id, price, pos.exit_reason)
        if now >= self.plan.flatten_at and not self._flattened:
            self._flattened = True
            for pos in list(self.open.values()):
                if pos.exit_reason is None:
                    await self._start_exit(pos, "flatten")
        if now >= self.plan.escalate_at and not self._escalated:
            self._escalated = True
            await self.oms.sync()
            self._drop_closed()
            if self.open:
                self._escalate()
        self._drop_closed()

    def _escalate(self) -> None:
        payload = {
            "day": self.plan.day.isoformat(),
            "mode": self.run_mode,
            "positions": [str(pid) for pid in self.open],
        }
        with self.db.begin() as conn:
            event_id = record_event(conn, "DAY_END_OPEN_POSITION", payload, self.now())
            record_event(conn, BLOCK_EVENT, payload, self.now())
            conn.execute(
                insert(table_of(AlertOutbox)).values(
                    event_id=event_id,
                    severity="CRITICAL",
                    body=(
                        f"{len(self.open)} position(s) still open at "
                        f"{self.plan.escalate_at:%H:%M}; next session blocked until cleared"
                    ),
                )
            )
        log.critical("positions open at day end", extra=payload)

    def _drop_closed(self) -> None:
        if not self.open:
            return
        closed: list[uuid.UUID] = []
        with self.db.begin() as conn:
            for pid in self.open:
                if store.load_position(conn, pid).state in store.OPEN_POSITION_STATES:
                    closed.append(pid)
            for pid in closed:
                del self.open[pid]
            if closed:
                self._ledger(conn)
                self._check_venture(conn)

    # ================================================================ risk inputs

    def _exposure(self) -> Exposure:
        day_start = datetime.combine(self.plan.day, time(0), tzinfo=IST)
        with self.db.begin() as conn:
            m = store.measure_exposure(conn, run_id=self.oms.run_id, day_start=day_start)
            marks = store.open_position_marks(conn, self.oms.run_id)
        unrealised = Decimal(0)
        for token, net, avg in marks:
            ltp = self.last_price.get(token)
            if ltp is not None:
                unrealised += (ltp - avg) * net
        return Exposure(unrealised=unrealised, **m)

    def _flags(self) -> EngineFlags:
        stale = self.last_tick_at is None or (
            self.now() - self.last_tick_at > timedelta(seconds=self.cfg.risk.data_stale_seconds)
        )
        with self.db.begin() as conn:
            latched = store.venture_latched(conn, self.run_mode)
        breakers = frozenset({self._blocked_reason}) if self._blocked_reason else frozenset()
        return EngineFlags(venture_latched=latched, data_stale=stale, breakers=breakers)

    def _ledger(self, conn: Any) -> None:
        if self.run_mode not in ("paper", "live"):
            return  # replays are backtest-mode runs: no ledger
        day_start = datetime.combine(self.plan.day, time(0), tzinfo=IST)
        store.upsert_daily_ledger(
            conn,
            trade_date=self.plan.day,
            run_mode=self.run_mode,
            day_start=day_start,
            day_end=day_start + timedelta(days=1),
            now=self.now(),
        )

    def _check_venture(self, conn: Any) -> None:
        if self.run_mode not in ("paper", "live"):
            return  # replays never latch the paper or live venture stop
        if store.venture_latched(conn, self.run_mode):
            return
        loss = venture_loss(
            net_pnl_total=store.total_net_pnl(conn, [self.run_mode]),
            running_costs=store.total_running_costs(conn),
        )
        if venture_stop_breached(loss, self.limits):
            event_id = store.latch_venture(conn, scope=self.run_mode, loss=loss, now=self.now())
            conn.execute(
                insert(table_of(AlertOutbox)).values(
                    event_id=event_id,
                    severity="CRITICAL",
                    body=f"Venture stop reached ({self.run_mode}): loss Rs {loss}; entries stop",
                )
            )


def _previous_day_blocked(conn: Any, day: date, mode: str) -> bool:
    """A NEXT_SESSION_BLOCKED event of this mode from an earlier day, with no later
    NEXT_SESSION_UNBLOCKED event of this mode (written by the operator's clear command, M4c)."""
    events = table_of(Event)
    last_block = conn.execute(
        select(func.max(events.c.id)).where(
            and_(
                events.c.type == BLOCK_EVENT,
                events.c.payload["mode"].astext == mode,
                events.c.payload["day"].astext < day.isoformat(),
            )
        )
    ).scalar_one()
    if last_block is None:
        return False
    cleared = conn.execute(
        select(func.count())
        .select_from(events)
        .where(
            and_(
                events.c.type == UNBLOCK_EVENT,
                events.c.payload["mode"].astext == mode,
                events.c.id > last_block,
            )
        )
    ).scalar_one()
    return int(cleared) == 0


def _jsonable(v: object) -> bool:
    return isinstance(v, str | int | float | bool) or v is None


__all__ = [
    "BLOCK_EVENT",
    "UNBLOCK_EVENT",
    "SessionPlan",
    "SessionRefused",
    "SessionStats",
    "TradingSession",
    "plan_session",
]
