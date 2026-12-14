"""One paper trading session: ticks -> bars -> strategies -> risk -> OMS (M4b).

The session owns the bar service and drives the OMS. It is the same code for live ticks, a
replayed recording and synthetic ticks: only the feed and the clock differ (ADR-0008).

Per closed minute (all instruments' bars for that minute, evaluated once, only after the bar
builder has closed the whole minute: a bar that one instrument's next-minute tick closes early
waits in a buffer for the rest of its minute):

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

from algot.alerts.outbox import Severity, event_with_alert
from algot.backtest.universe import DayUniverse, Member
from algot.broker.marketdata import FeedEvent, FeedTick, FeedTicks
from algot.broker.paper import PaperBroker
from algot.domain.ticks import inward_band
from algot.domain.types import Bar, EntryProposal, Side
from algot.engine.bands import band_limit
from algot.marketdata.bars import Bar as LiveBar
from algot.marketdata.live import LiveBarService
from algot.oms import store
from algot.oms.audit import audit
from algot.oms.exit_pricing import ExitPrice, ExitQuote, exit_price
from algot.oms.manager import OrderManager
from algot.persistence.events import record_event
from algot.persistence.models import AlertOutbox, Event, table_of
from algot.risk.breakers import LATCHING, BreakerInputs, BreakerLimits, next_active, tripped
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
KILL_EVENT = "KILL_SWITCH"
PAUSE_EVENT = "ENTRIES_PAUSED"
RESUME_EVENT = "ENTRIES_RESUMED"
TRIP_EVENT = "BREAKER_TRIPPED"
CLEAR_EVENT = "BREAKER_CLEARED"
CONTROL_EVENTS = (KILL_EVENT, PAUSE_EVENT, RESUME_EVENT, TRIP_EVENT)
CRITICAL_BREAKERS = frozenset(
    {"daily_loss", "mismatch", "unknown_order", "foreign_positions", "queue_overflow"}
)
BREAKER_CHECK_EVERY = timedelta(seconds=1)
THIN_MINUTE_EVENT = "THIN_MINUTE"
# A minute evaluated with fewer bars than this share of the universe (plus the index) raises
# one WARNING alert a day; every minute's count is in SESSION_END either way.
THIN_MINUTE_SHARE = 0.9


class CommandRejected(Exception):
    """An operator command that cannot be applied now (the reason is the message)."""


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
    exit_started_at: datetime | None = None
    step_sent: bool = False  # the current ladder step's price has gone to the OMS


@dataclass(slots=True)
class MinuteAudit:
    """How many instruments each evaluated minute had (day-end audit, SESSION_END)."""

    expected: int
    counts: dict[datetime, int] = field(default_factory=dict)
    index_missing: int = 0
    late_bars: int = 0  # bars for a minute already evaluated: not seen by strategies
    thin_alerted: bool = False

    def summary(self) -> dict[str, Any]:
        values = sorted(self.counts.values())
        thin = [v for v in values if v < self.expected * THIN_MINUTE_SHARE]
        return {
            "expected": self.expected,
            "minutes": len(values),
            "min": values[0] if values else 0,
            "median": values[len(values) // 2] if values else 0,
            "max": values[-1] if values else 0,
            "full_minutes": sum(1 for v in values if v >= self.expected),
            "thin_minutes": len(thin),
            "index_missing": self.index_missing,
            "late_bars": self.late_bars,
            "per_minute": {
                ts.astimezone(IST).strftime("%H:%M"): n for ts, n in sorted(self.counts.items())
            },
        }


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
        breaker_check_every: timedelta = BREAKER_CHECK_EVERY,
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
        self._watch_at: datetime | None = None
        self.oms.emergency_limit = self._emergency_limit
        self.taken: set[tuple[str, int]] = set()
        self.last_price: dict[int, Decimal] = {}
        self.quotes: dict[int, ExitQuote] = {}
        self.last_tick_at: datetime | None = None
        self.stats = SessionStats()
        self._done_minutes: set[datetime] = set()
        self._pending: dict[datetime, dict[int, Bar]] = defaultdict(dict)
        self.audit = MinuteAudit(len(universe.members) + (1 if index_token else 0))
        self._flattened = False
        self._escalated = False
        self._blocked_reason: str | None = None
        # Operator controls and breakers (M4c). The engine sets ``reconciled`` False until the
        # start-up reconciliation has run; replays have no broker account to reconcile.
        self.breakers: dict[str, str] = {}
        self.paused = False
        self.killed = False
        self.reconciled = True
        self.mismatch = False
        self.foreign = False
        self._operator_cleared: frozenset[str] = frozenset()
        self._breaker_checked_at: datetime | None = None
        self.breaker_check_every = breaker_check_every
        self.breaker_limits = BreakerLimits(
            daily_loss_cap=cfg.risk.daily_loss_cap_inr,
            max_consecutive_losses=cfg.risk.max_consecutive_losses,
            max_orders_per_day=cfg.risk.max_orders_per_day,
            data_stale_seconds=cfg.risk.data_stale_seconds,
            unknown_order_seconds=cfg.risk.unknown_order_breaker_seconds,
        )

    # ================================================================ lifecycle

    def start(self) -> None:
        ctx = {t: m.ctx for t, m in self.universe.members.items()}
        for s in self.strategies:
            s.start_day(self.plan.day, ctx)
        with self.db.begin() as conn:
            if _previous_day_blocked(conn, self.plan.day, self.run_mode):
                self._blocked_reason = "previous_day_unresolved"
            self._restore_controls(conn)
            record_event(
                conn,
                "SESSION_START",
                {
                    "day": self.plan.day.isoformat(),
                    "mode": self.run_mode,
                    "instruments": len(self.universe.members),
                    "strategies": [f"{s.family}:{s.side.value}" for s in self.strategies],
                    "blocked": self._blocked_reason,
                    "killed": self.killed,
                    "paused": self.paused,
                    "breakers": sorted(self.breakers),
                    "close_at": self.plan.close_at.isoformat(),
                },
                self.now(),
            )

    async def finish(self) -> dict[str, Any]:
        await self.on_clock()
        await self._on_bars([], flush=True)  # any minute still buffered is evaluated now
        await self.oms.sync()
        summary = {
            "day": self.plan.day.isoformat(),
            "signals": self.stats.signals,
            "approved": self.stats.approved,
            "rejected": dict(self.stats.rejected),
            "exits": dict(self.stats.exits),
            "open_positions": len(self.open),
            "evaluation": self.audit.summary(),
            "skips": {f"{s.family}:{s.side.value}": dict(s.skips) for s in self.strategies},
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
                self._note_quote(t, event.received_at)
            self.last_tick_at = event.received_at
            if self.paper.on_ticks(event):
                await self.oms.sync()
                self._drop_closed()
        await self._on_bars(self.bars.handle(event))
        await self._timed()

    @staticmethod
    def _band_estimate(member: Member) -> tuple[Decimal, Decimal]:
        """The universe's band, rounded inward to the tick. For a DYNAMIC (No Band) stock it is
        an estimate, not an exchange limit: it prices the last step but never rejects."""
        ctx = member.ctx
        low, high = inward_band(ctx.band_low, ctx.band_high, ctx.tick_paise)
        return Decimal(str(round(low, 2))), Decimal(str(round(high, 2)))

    def _emergency_limit(self, token: int, buy: bool) -> Decimal | None:
        """Marketable limit for an excess flatten: the band edge, rounded inward (A-DUAL-EXIT)."""
        member = self.universe.members.get(token)
        if member is None:
            return None
        low, high = band_limit(member) or self._band_estimate(member)
        return high if buy else low

    def _note_quote(self, t: FeedTick, at: datetime) -> None:
        """Keep the last price and best bid/ask with their times (A-EXIT-PRICING)."""
        q = self.quotes.get(t.instrument_token, ExitQuote())
        has_depth = t.best_bid is not None and t.best_ask is not None
        self.quotes[t.instrument_token] = ExitQuote(
            ltp=t.last_price,
            ltp_at=at,
            bid=t.best_bid if has_depth else q.bid,
            ask=t.best_ask if has_depth else q.ask,
            depth_at=at if has_depth else q.depth_at,
        )

    async def on_clock(self) -> None:
        await self._on_bars(self.bars.on_clock())
        await self._timed()

    # ================================================================ bar close

    async def _on_bars(self, bars: Sequence[LiveBar], *, flush: bool = False) -> None:
        """Buffer bars by minute; evaluate each minute once, in order, when it is closed.

        The bar builder hands out a bar as soon as that instrument's first tick of the next
        minute arrives, so the bars of one minute come out over the close delay, mixed with
        the next minute's. A minute is evaluated only when the builder has closed it for every
        instrument (``closed_through``), with all of its bars together. ``flush`` evaluates
        every buffered minute (day end)."""
        for b in bars:
            if b.ts in self._done_minutes:
                self.audit.late_bars += 1
                continue
            self._pending[b.ts][b.instrument_token] = _to_domain(b)
        closed = self.bars.builder.closed_through
        for ts in sorted(self._pending):
            if not flush and (closed is None or ts > closed):
                break
            await self._evaluate(ts, self._pending.pop(ts))

    async def _evaluate(self, ts: datetime, minute: dict[int, Bar]) -> None:
        self._done_minutes.add(ts)
        self.audit.counts[ts] = len(minute)
        index_bar = minute.pop(self.index_token, None) if self.index_token else None
        if self.index_token and index_bar is None:
            self.audit.index_missing += 1
        ist = ts.astimezone(IST)
        self._check_thin(ist, self.audit.counts[ts])
        await self._exits_on_close(ist, minute)
        proposals: list[EntryProposal] = []
        for s in self.strategies:
            proposals.extend(s.on_bar_close(ist, minute, index_bar))
        if proposals:
            await self._entries(proposals)

    def _check_thin(self, ts: datetime, n: int) -> None:
        audit = self.audit
        if audit.thin_alerted or n >= audit.expected * THIN_MINUTE_SHARE:
            return
        audit.thin_alerted = True
        with self.db.begin() as conn:
            self._control_event(
                conn,
                THIN_MINUTE_EVENT,
                {"minute": ts.isoformat(), "bars": n, "expected": audit.expected},
                severity="WARNING",
                body=(
                    f"Minute {ts:%H:%M} was evaluated with {n} of {audit.expected} instruments; "
                    "strategies may be skipping stocks (alerted once a day)"
                ),
            )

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

    def _exit_price(self, pos: _Open) -> ExitPrice | None:
        """The ladder price for this position's current step, or None to wait for a fresh quote.

        Every decision is audited (``EXIT_PRICE``); a failed audit write never stops the exit.
        """
        p = pos.proposal
        ctx = pos.member.ctx
        now = self.now()
        priced = exit_price(
            long=p.side is Side.LONG,
            step=pos.exit_step,
            quote=self.quotes.get(p.token, ExitQuote()),
            now=now,
            exit_started_at=pos.exit_started_at or now,
            band=band_limit(pos.member),  # FIXED bands only: a hard limit
            estimate=self._band_estimate(pos.member),
            tick=Decimal(ctx.tick_paise) / 100,
            cfg=self.cfg.exit_pricing,
        )
        if priced is not None:
            audit(
                self.db,
                "EXIT_PRICE",
                {
                    "position_id": str(pos.position_id),
                    "mode": self.run_mode,
                    "reason": pos.exit_reason,
                    "step": priced.step,
                    "price": str(priced.price),
                    "basis": priced.basis,
                    "reference": None if priced.reference is None else str(priced.reference),
                    "clamped_to_band": priced.clamped,
                },
                self.now,
            )
        return priced

    async def _start_exit(self, pos: _Open, reason: str) -> None:
        pos.exit_reason = reason
        pos.exit_step = 0
        pos.last_step_at = self.now()
        pos.exit_started_at = pos.last_step_at
        self.stats.exits[reason] += 1
        pos.step_sent = False
        price = self._exit_price(pos)
        if price is None:  # stale quotes: the clock retries until escalate_seconds, then the band
            await self.oms.cancel_entry(pos.position_id)
            return
        pos.step_sent = True
        await self.oms.exit_position(pos.position_id, price.price, reason)
        self._drop_closed()

    async def _timed(self) -> None:
        now = self.now()
        step = timedelta(seconds=self.cfg.exit_pricing.step_seconds)
        ladder = len(self.cfg.exit_pricing.ladder_offsets_pct)
        for pos in list(self.open.values()):
            if pos.exit_reason is None or pos.last_step_at is None:
                continue
            if pos.step_sent and now - pos.last_step_at >= step and pos.exit_step < ladder:
                pos.exit_step += 1
                pos.last_step_at = now
                pos.step_sent = False
            if not pos.step_sent:
                price = self._exit_price(pos)
                if price is not None:
                    pos.step_sent = True
                    pos.last_step_at = now
                    await self.oms.exit_position(pos.position_id, price.price, pos.exit_reason)
        if now >= self.plan.flatten_at and not self._flattened:
            self._flattened = True
            for pos in list(self.open.values()):
                if pos.exit_reason is None:
                    await self._start_exit(pos, "flatten")
        await self._watch_exits(now)
        await self.check_breakers()
        if now >= self.plan.escalate_at and not self._escalated:
            self._escalated = True
            await self.oms.sync()
            self._drop_closed()
            if self.open:
                self._escalate()
        self._drop_closed()

    async def _watch_exits(self, now: datetime) -> None:
        """While an exit or an incident is open, sync with the broker every second so a
        double exit (REVERSED) is seen within 5 s and its excess order goes out in that pass."""
        watching = self.oms.incidents.has_open() or any(
            p.exit_reason is not None for p in self.open.values()
        )
        if not watching:
            return
        if self._watch_at is not None and now - self._watch_at < timedelta(seconds=1):
            return
        self._watch_at = now
        await self.oms.sync()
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

    # ================================================================ breakers (FR-13)

    def _control_event(
        self,
        conn: Any,
        type_: str,
        payload: dict[str, Any],
        *,
        severity: Severity | None = None,
        body: str | None = None,
    ) -> int:
        full = {"day": self.plan.day.isoformat(), "mode": self.run_mode, **payload}
        # Replays (backtest-mode runs) record the event but never alert the operator.
        if severity is None or body is None or self.run_mode not in ("paper", "live"):
            return record_event(conn, type_, full, self.now())
        return event_with_alert(conn, type_, full, self.now(), severity=severity, body=body)

    async def check_breakers(self, *, force: bool = False) -> None:
        """Trip or clear breakers from the measured state (at most once a second live; once a
        simulated minute in replays, which run a day in seconds)."""
        now = self.now()
        if (
            not force
            and self._breaker_checked_at is not None
            and now - self._breaker_checked_at < self.breaker_check_every
        ):
            return
        self._breaker_checked_at = now
        exp = self._exposure()
        with self.db.begin() as conn:
            unknown_at = store.oldest_unknown_at(conn, self.oms.run_id)
        inputs = BreakerInputs(
            day_pnl=exp.realised_today + exp.unrealised,
            consecutive_losses=exp.consecutive_losses,
            orders_today=exp.orders_today,
            seconds_since_tick=None
            if self.last_tick_at is None
            else (now - self.last_tick_at).total_seconds(),
            market_open=self.plan.open_at <= now < self.plan.close_at,
            oldest_unknown_seconds=None
            if unknown_at is None
            else max(0.0, (now - unknown_at).total_seconds()),
            mismatch=self.mismatch,
            foreign_positions=self.foreign,
        )
        self._apply_breakers(tripped(inputs, self.breaker_limits))

    def trip(self, name: str, reason: str) -> None:
        """Trip a latching breaker that has no measured input (the event queue overflow)."""
        if name in self.breakers:
            return
        self._record_breakers({name: reason}, [])
        self.breakers[name] = reason

    def _apply_breakers(self, now_tripped: dict[str, str]) -> None:
        active, trips, cleared = next_active(
            self.breakers, now_tripped, operator_cleared=self._operator_cleared
        )
        self._operator_cleared = frozenset()
        if not trips and not cleared:
            return
        self.breakers = active
        self._record_breakers(trips, cleared)

    def _record_breakers(self, trips: dict[str, str], cleared: list[str]) -> None:
        with self.db.begin() as conn:
            for name, reason in sorted(trips.items()):
                sev: Severity = "CRITICAL" if name in CRITICAL_BREAKERS else "WARNING"
                self._control_event(
                    conn,
                    TRIP_EVENT,
                    {"breaker": name, "reason": reason, "latching": name in LATCHING},
                    severity=sev,
                    body=f"Breaker {name} tripped ({self.run_mode}): {reason}; entries blocked",
                )
                log.warning("breaker tripped", extra={"breaker": name, "reason": reason})
            for name in cleared:
                self._control_event(conn, CLEAR_EVENT, {"breaker": name})
                log.info("breaker cleared", extra={"breaker": name})

    def on_reconciliation(self, *, mismatch: bool, foreign: bool) -> None:
        """The engine reports each reconciliation; the next breaker check acts on it."""
        self.reconciled = True
        self.mismatch = mismatch
        self.foreign = foreign
        self._breaker_checked_at = None

    # ================================================================ operator commands (FR-12)

    async def command(self, name: str, params: Mapping[str, Any]) -> dict[str, Any]:
        """Apply an operator command. Raises CommandRejected when it cannot apply."""
        reason = str(params.get("reason", ""))[:200]
        if name == "kill":
            return await self._kill(reason)
        if name == "flatten":
            self.paused = True
            n = await self._exit_all("flatten_command")
            with self.db.begin() as conn:
                self._control_event(
                    conn,
                    PAUSE_EVENT,
                    {"reason": reason, "by": "flatten"},
                    severity="WARNING",
                    body=f"Flatten requested: exiting {n} position(s); entries paused",
                )
            return {"exiting": n, "paused": True}
        if name == "pause":
            self.paused = True
            with self.db.begin() as conn:
                self._control_event(
                    conn,
                    PAUSE_EVENT,
                    {"reason": reason},
                    severity="WARNING",
                    body="Entries paused by the operator; open positions keep their stops",
                )
            return {"paused": True}
        if name == "resume":
            if self.killed:
                raise CommandRejected("killed for today; the next session needs 'unblock'")
            self.paused = False
            # A mismatch breaker clears only if the latest reconciliation was clean.
            self._operator_cleared = frozenset({"mismatch"})
            with self.db.begin() as conn:
                self._control_event(
                    conn,
                    RESUME_EVENT,
                    {"reason": reason},
                    severity="INFO",
                    body="Entries resumed by the operator",
                )
            self._breaker_checked_at = None
            await self.check_breakers()
            return {"paused": False, "breakers": sorted(self.breakers)}
        if name == "unblock":
            cleared = self._blocked_reason
            self._blocked_reason = None
            return {"cleared_today": cleared}
        raise CommandRejected(f"unknown command {name!r}")

    async def _kill(self, reason: str) -> dict[str, Any]:
        first = not self.killed
        self.killed = True
        self.paused = True
        if first:
            with self.db.begin() as conn:
                payload = {"reason": reason, "positions": [str(p) for p in self.open]}
                self._control_event(
                    conn,
                    KILL_EVENT,
                    payload,
                    severity="CRITICAL",
                    body=f"KILL switch: exiting {len(self.open)} position(s), no entries today; "
                    "next session blocked until 'algot ops unblock'",
                )
                self._control_event(conn, BLOCK_EVENT, {"by": "kill", **payload})
        n = await self._exit_all("kill")
        return {"exiting": n, "killed": True}

    async def _exit_all(self, reason: str) -> int:
        n = 0
        for pos in list(self.open.values()):
            if pos.exit_reason is None:
                await self._start_exit(pos, reason)
                n += 1
        self._drop_closed()
        return n

    def _restore_controls(self, conn: Any) -> None:
        """Today's kill, pause and latching breakers survive a restart of the session."""
        events = table_of(Event)
        rows = conn.execute(
            select(events.c.type, events.c.payload)
            .where(
                and_(
                    events.c.type.in_(CONTROL_EVENTS),
                    events.c.payload["mode"].astext == self.run_mode,
                    events.c.payload["day"].astext == self.plan.day.isoformat(),
                )
            )
            .order_by(events.c.id)
        ).all()
        for type_, payload in rows:
            if type_ == KILL_EVENT:
                self.killed = self.paused = True
            elif type_ == PAUSE_EVENT:
                self.paused = True
            elif type_ == RESUME_EVENT and not self.killed:
                self.paused = False
            elif type_ == TRIP_EVENT and payload.get("breaker") in LATCHING:
                self.breakers[str(payload["breaker"])] = str(payload.get("reason", ""))

    # ================================================================ restart (NFR-04)

    def resume(self, bars_today: Sequence[LiveBar]) -> int:
        """Rebuild the session's memory after a restart: open positions, the one-try-a-day
        keys, and the strategies' state from today's stored live bars. Returns positions."""
        with self.db.begin() as conn:
            self.taken |= store.approved_signal_keys(conn, self.oms.run_id)
            rows = store.open_position_signals(conn, self.oms.run_id)
        for r in rows:
            f = r.features if isinstance(r.features, dict) else {}
            member = self.universe.members.get(int(r.instrument_token))
            if member is None:
                log.error("open position on an instrument outside today's universe")
                continue
            p = EntryProposal(
                family=str(f.get("family", "")),
                token=int(r.instrument_token),
                side=Side(r.intended_side),
                signal_ts=r.bar_ts,
                ref_price=float(r.entry),
                limit_price=float(f.get("limit", r.entry)),
                stop_trigger=float(r.stop),
                stop_limit=float(f.get("stop_limit", r.stop)),
                target=None if r.target is None else float(r.target),
                time_exit=time.fromisoformat(str(f.get("time_exit", "15:10:00"))),
                priority=float(f.get("priority", 0)),
            )
            pos = _Open(r.id, p, member)
            if r.state in ("EXITING", "FLATTENING"):
                pos.exit_reason = "resumed"
                pos.last_step_at = self.now()
            self.open[r.id] = pos
        by_minute: dict[datetime, dict[int, Bar]] = defaultdict(dict)
        for b in bars_today:
            by_minute[b.ts][b.instrument_token] = _to_domain(b)
        for ts in sorted(by_minute):
            self._done_minutes.add(ts)
            minute = by_minute[ts]
            index_bar = minute.pop(self.index_token, None) if self.index_token else None
            for strat in self.strategies:
                strat.on_bar_close(ts.astimezone(IST), minute, index_bar)  # past: not traded
        with self.db.begin() as conn:
            self._control_event(
                conn,
                "SESSION_RESUMED",
                {"positions": [str(p) for p in self.open], "bars": len(bars_today)},
                severity="WARNING",
                body=f"Engine restarted mid-session: {len(self.open)} open position(s) resumed",
            )
        return len(self.open)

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
        return EngineFlags(
            venture_latched=latched,
            data_stale=stale,
            breakers=frozenset(self.blocks()),
            foreign_positions=self.foreign,
            unreconciled=not self.reconciled,
            incident_open=self.oms.incidents.has_open(),
        )

    def blocks(self) -> set[str]:
        """Everything that refuses new entries right now, besides the per-entry checks."""
        out = set(self.breakers)
        if self._blocked_reason:
            out.add(self._blocked_reason)
        if self.paused:
            out.add("paused")
        if self.killed:
            out.add("killed")
        return out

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
    "KILL_EVENT",
    "UNBLOCK_EVENT",
    "CommandRejected",
    "SessionPlan",
    "SessionRefused",
    "SessionStats",
    "TradingSession",
    "plan_session",
]
