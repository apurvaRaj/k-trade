"""Day-by-day replay: universe -> strategies -> sizing and risk -> SimBroker -> trades.

Each session is independent: no position is carried overnight and the daily limits reset, so
a run over a period equals the union of its days. Walk-forward relies on that to slice one
full-period run per parameter set into training and test windows.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from enum import StrEnum

from algot.backtest.dataset import Dataset
from algot.backtest.simbroker import (
    Fill,
    entry_fill,
    locked,
    marketable_exit_fill,
    stop_fill,
    volume_cap,
)
from algot.backtest.universe import (
    CompliancePolicy,
    DayUniverse,
    Member,
    UniverseBuilder,
    UniverseKind,
)
from algot.clock import IST
from algot.domain.types import Bar, EntryProposal, Side
from algot.risk.costs import BASE, CostModel, Scenario
from algot.risk.limits import DailyLimits, DayRiskState
from algot.risk.sizing import SizingLimits, size_entry
from algot.strategy.base import SESSION_BARS, Strategy, bar_index, index_time

ENTRY_TTL_BARS = 2
ORDER_DELAY = timedelta(seconds=3)  # 2 s bar-close delay + 1 s latency
ENTRY_WINDOW = (time(9, 20), time(14, 45))
FLATTEN_AT = time(15, 10)
AUTO_SQUARE_OFF_IDX = 370  # bar starting 15:25, Zerodha's MIS auto square-off (normal session)


class ExitReason(StrEnum):
    STOP = "stop"
    STOP_GAP = "stop_gap"
    TARGET = "target"
    FAIL = "fail"  # spec v1.4 quick-failure exit
    TRAIL = "trail"  # spec v1.4 trailing exit
    TIME = "time"
    FLATTEN = "flatten"
    AUTO_SQUARE_OFF = "auto_square_off"
    UNCLOSED = "unclosed"


@dataclass(frozen=True, slots=True)
class Trade:
    """One completed trade. A trade with partial fills counts once (spec section 10)."""

    family: str
    side: Side
    token: int
    symbol: str
    day: date
    signal_ts: datetime
    entry_ts: datetime
    exit_ts: datetime
    qty: int
    entry_price: float  # average
    exit_price: float  # average
    ref_price: float
    stop: float
    risk_per_share: float
    gross_pnl: float
    charges: float
    net_pnl: float
    exit_reason: ExitReason
    bucket: str
    verified: bool
    labels: str  # "filter=label;..." for the report
    priority: float
    params: str
    gap: float | None = None

    @property
    def r_multiple(self) -> float:
        risk = self.risk_per_share * self.qty
        return self.net_pnl / risk if risk > 0 else 0.0

    @property
    def notional(self) -> float:
        return self.entry_price * self.qty


@dataclass(frozen=True, slots=True)
class RunSpec:
    start: date
    end: date
    scenario: Scenario = BASE
    universe: UniverseKind = UniverseKind.ACCEPTANCE
    # Missing compliance evidence excludes the instrument-day (ADR-0019); ESTIMATE only for
    # exploratory ``backtest run --exploratory``, whose trades never reach the gate.
    compliance: CompliancePolicy = CompliancePolicy.FAIL_CLOSED
    limits: DailyLimits = field(default_factory=DailyLimits)
    sizing: SizingLimits = field(default_factory=SizingLimits)
    holdout_start: date | None = None  # sessions on or after it are refused...
    allow_holdout: bool = False  # ...unless this is the one holdout run


@dataclass
class RunResult:
    trades: list[Trade] = field(default_factory=list)
    skips: Counter[str] = field(default_factory=Counter)
    excluded: Counter[str] = field(default_factory=Counter)
    sessions: list[date] = field(default_factory=list)
    instrument_days: int = 0
    signals: int = 0
    unfilled_entries: int = 0

    def merge(self, other: RunResult) -> None:
        self.trades.extend(other.trades)
        self.skips.update(other.skips)
        self.excluded.update(other.excluded)
        self.sessions.extend(other.sessions)
        self.instrument_days += other.instrument_days
        self.signals += other.signals
        self.unfilled_entries += other.unfilled_entries


class HoldoutError(Exception):
    """A run would read holdout sessions without being the holdout run."""


@dataclass(slots=True)
class _Entry:
    seq: int
    proposal: EntryProposal
    member: Member
    qty: int
    signal_idx: int
    filled: int = 0
    value: float = 0.0
    done: bool = False


@dataclass(slots=True)
class _Pos:
    seq: int
    entry: _Entry
    open_qty: int = 0
    entry_ts: datetime | None = None
    exit_value: float = 0.0
    exit_qty: int = 0
    exit_ts: datetime | None = None
    stop_triggered: bool = False
    pending_exit_from: int | None = None  # bar index from which a marketable exit acts
    pending_stop_costs: bool = False
    reason: ExitReason | None = None
    extra_charges: float = 0.0
    entry_charges_booked: float = 0.0
    closed: bool = False
    entry_idx: int | None = None  # bar index of the first entry fill (spec v1.4 exits)
    best_close: float | None = None  # most favourable close since entry (spec v1.4 exits)


def _labels(member: Member) -> str:
    return ";".join(f"{k}={v.value}" for k, v in sorted(member.labels.items()))


@dataclass(frozen=True, slots=True)
class DayBars:
    """One session's bars indexed by minute, shared by every parameter set run that day."""

    by_idx: list[dict[int, Bar]]
    index_bars: dict[int, Bar]
    day_open: dict[int, float]

    @classmethod
    def load(cls, dataset: Dataset, day: date, tokens: Iterable[int]) -> DayBars:
        by_idx: list[dict[int, Bar]] = [{} for _ in range(SESSION_BARS)]
        day_open: dict[int, float] = {}
        for token in sorted(tokens):
            for b in dataset.minute_bars(token, day):
                i = bar_index(b.ts)
                if 0 <= i < SESSION_BARS:
                    by_idx[i][token] = b
                    if i == 0:
                        day_open[token] = b.open
        index_bars: dict[int, Bar] = {}
        for b in dataset.minute_bars(dataset.index_token, day):
            i = bar_index(b.ts)
            if 0 <= i < SESSION_BARS:
                index_bars[i] = b
        return cls(by_idx, index_bars, day_open)


class DayRunner:
    """Simulates one session for a set of strategies sharing one risk state."""

    def __init__(
        self,
        day_bars: DayBars,
        universe: DayUniverse,
        strategies: Sequence[Strategy],
        spec: RunSpec,
        model: CostModel,
        decision_model: CostModel,
    ) -> None:
        self.day_bars = day_bars
        self.uni = universe
        self.strategies = strategies
        self.spec = spec
        self.model = model
        self.decision_model = decision_model
        self.risk = DayRiskState(spec.limits)
        self.result = RunResult(sessions=[universe.day])
        self.entries: list[_Entry] = []
        self.positions: list[_Pos] = []
        self.taken: set[tuple[str, int]] = set()
        self._seq = 0

    # ---------------------------------------------------------------- main loop

    def run(self) -> RunResult:
        day = self.uni.day
        self.result.instrument_days = len(self.uni.members)
        self.result.excluded.update(self.uni.excluded)
        ctx = {t: m.ctx for t, m in self.uni.members.items()}
        for s in self.strategies:
            s.start_day(day, ctx)
        by_idx, index_bars = self.day_bars.by_idx, self.day_bars.index_bars
        last_bar: dict[int, Bar] = {}
        for idx in range(SESSION_BARS):
            bars = by_idx[idx]
            last_bar.update(bars)
            if idx >= AUTO_SQUARE_OFF_IDX:
                self._auto_square_off(idx, bars)
            self._fills(idx, bars)
            self._mark(last_bar)
            self._exits_on_close(idx, bars)
            proposals: list[EntryProposal] = []
            for s in self.strategies:
                proposals.extend(s.on_bar_close(_bar_ts(day, idx), bars, index_bars.get(idx)))
            if proposals:
                self._entries(idx, proposals)
        self._end_of_day(last_bar)
        for s in self.strategies:
            for k, v in s.skips.items():
                self.result.skips[f"{s.family}:{s.side.value}:{k}"] += v
            s.skips.clear()
        return self.result

    # ---------------------------------------------------------------- entries

    def _entries(self, idx: int, proposals: list[EntryProposal]) -> None:
        proposals.sort(key=lambda p: (-p.priority, p.token, p.side.value))
        close_t = index_time(idx + 1)
        send = (datetime.combine(self.uni.day, close_t) + ORDER_DELAY).time()
        for p in proposals:
            self.result.signals += 1
            key = (p.family, p.token)
            if key in self.taken:
                self.result.skips["one_per_day"] += 1
                continue
            self.taken.add(key)
            if not ENTRY_WINDOW[0] <= send <= ENTRY_WINDOW[1]:
                self.result.skips["entry_window"] += 1
                continue
            member = self.uni.members[p.token]
            sizing = size_entry(
                ref_price=p.ref_price,
                stop=p.stop_trigger,
                atr=member.ctx.atr,
                bucket=member.bucket,
                tick=member.ctx.tick,
                limits=self.spec.sizing,
                model=self.decision_model,
            )
            if not sizing.approved:
                self.result.skips[f"sizing:{sizing.reason}"] += 1
                continue
            notional = sizing.qty * p.limit_price
            block = self.risk.entry_block_reason(notional)
            if block is not None:
                self.result.skips[f"risk:{block}"] += 1
                continue
            self._seq += 1
            self.entries.append(_Entry(self._seq, p, member, sizing.qty, idx))
            self.risk.slots_used += 1
            self.risk.gross_exposure += notional
            self.risk.orders_placed += 1

    # ---------------------------------------------------------------- fills

    def _fills(self, idx: int, bars: dict[int, Bar]) -> None:
        caps: dict[int, int] = {}

        def take(token: int, bar: Bar, want: int) -> int:
            left = caps.setdefault(token, volume_cap(bar))
            return min(left, want)

        def used(token: int, n: int) -> None:
            caps[token] -= n

        for e in sorted(self.entries, key=lambda x: x.seq):
            if e.done:
                continue
            since = idx - e.signal_idx
            if since < 1:
                continue
            token = e.proposal.token
            bar = bars.get(token)
            ctx = e.member.ctx
            if bar is not None and not locked(bar, ctx.band_low, ctx.band_high, ctx.tick):
                fill = entry_fill(
                    side=e.proposal.side,
                    limit=e.proposal.limit_price,
                    remaining=e.qty - e.filled,
                    bar=bar,
                    bars_since_signal=since,
                    bucket=e.member.bucket,
                    tick=ctx.tick,
                    model=self.model,
                    cap=take(token, bar, e.qty - e.filled),
                )
                if fill is not None:
                    used(token, fill.qty)
                    self._on_entry_fill(e, fill, bar)
            if e.filled >= e.qty or since >= ENTRY_TTL_BARS:
                self._finish_entry(e)

        for pos in sorted(self.positions, key=lambda x: x.seq):
            if pos.open_qty <= 0:
                continue
            token = pos.entry.proposal.token
            bar = bars.get(token)
            if bar is None:
                continue
            ctx = pos.entry.member.ctx
            if locked(bar, ctx.band_low, ctx.band_high, ctx.tick):
                continue
            side = pos.entry.proposal.side
            if pos.pending_exit_from is not None:
                if idx < pos.pending_exit_from:
                    continue
                fill = marketable_exit_fill(
                    side=side,
                    qty=pos.open_qty,
                    bar=bar,
                    bucket=pos.entry.member.bucket,
                    tick=ctx.tick,
                    model=self.model,
                    cap=take(token, bar, pos.open_qty),
                    stop_costs=pos.pending_stop_costs,
                )
                if fill is not None:
                    used(token, fill.qty)
                    self._on_exit_fill(pos, fill, bar)
                continue
            res = stop_fill(
                side=side,
                trigger=pos.entry.proposal.stop_trigger,
                limit=pos.entry.proposal.stop_limit,
                already_triggered=pos.stop_triggered,
                qty=pos.open_qty,
                bar=bar,
                bucket=pos.entry.member.bucket,
                tick=ctx.tick,
                model=self.model,
                cap=take(token, bar, pos.open_qty),
            )
            if not res.triggered:
                continue
            pos.stop_triggered = True
            pos.reason = pos.reason or ExitReason.STOP
            self._cancel_entry(pos.entry)
            if res.gapped:
                pos.reason = ExitReason.STOP_GAP
                pos.pending_exit_from = idx + 1
                pos.pending_stop_costs = True
            elif res.fill is not None:
                used(token, res.fill.qty)
                self._on_exit_fill(pos, res.fill, bar)

    def _on_entry_fill(self, e: _Entry, fill: Fill, bar: Bar) -> None:
        e.filled += fill.qty
        e.value += fill.qty * fill.price
        pos = self._position_for(e)
        pos.open_qty += fill.qty
        if pos.entry_ts is None:
            pos.entry_ts = bar.ts
            pos.entry_idx = bar_index(bar.ts)
        if e.filled == fill.qty:  # first fill: the protective stop is placed
            self.risk.orders_placed += 1

    def _position_for(self, e: _Entry) -> _Pos:
        for p in self.positions:
            if p.entry is e:
                return p
        pos = _Pos(seq=e.seq, entry=e)
        self.positions.append(pos)
        return pos

    def _cancel_entry(self, e: _Entry) -> None:
        if not e.done:
            self._finish_entry(e)

    def _finish_entry(self, e: _Entry) -> None:
        if e.done:
            return
        e.done = True
        unfilled = e.qty - e.filled
        self.risk.gross_exposure -= unfilled * e.proposal.limit_price
        if e.filled == 0:
            self.result.unfilled_entries += 1
            self.risk.slots_used -= 1
            self.risk.gross_exposure = max(self.risk.gross_exposure, 0.0)
            return
        charges = self.model.charges(e.value, buy=e.proposal.side is Side.LONG)
        pos = self._position_for(e)
        pos.entry_charges_booked = charges
        self.risk.realised -= charges
        self._maybe_close(pos)

    def _on_exit_fill(self, pos: _Pos, fill: Fill, bar: Bar) -> None:
        pos.open_qty -= fill.qty
        pos.exit_qty += fill.qty
        pos.exit_value += fill.qty * fill.price
        pos.exit_ts = bar.ts
        self._maybe_close(pos)

    def _maybe_close(self, pos: _Pos) -> None:
        e = pos.entry
        if pos.closed or pos.open_qty > 0 or not e.done or pos.exit_qty == 0:
            return
        pos.closed = True
        p = e.proposal
        long = p.side is Side.LONG
        entry_avg = e.value / e.filled
        exit_avg = pos.exit_value / pos.exit_qty
        gross = (pos.exit_value - e.value) if long else (e.value - pos.exit_value)
        exit_charges = self.model.charges(pos.exit_value, buy=not long)
        charges = pos.entry_charges_booked + exit_charges + pos.extra_charges
        net = gross - charges
        if pos.entry_ts is None or pos.exit_ts is None:  # pragma: no cover - invariant
            raise RuntimeError("closed position without fill times")
        trade = Trade(
            family=p.family,
            side=p.side,
            token=p.token,
            symbol=e.member.ctx.symbol,
            day=self.uni.day,
            signal_ts=p.signal_ts,
            entry_ts=pos.entry_ts,
            exit_ts=pos.exit_ts,
            qty=e.filled,
            entry_price=round(entry_avg, 4),
            exit_price=round(exit_avg, 4),
            ref_price=p.ref_price,
            stop=p.stop_trigger,
            risk_per_share=p.risk_per_share,
            gross_pnl=round(gross, 2),
            charges=round(charges, 2),
            net_pnl=round(net, 2),
            exit_reason=pos.reason or ExitReason.STOP,
            bucket=e.member.bucket.value,
            verified=e.member.verified,
            labels=_labels(e.member),
            priority=round(p.priority, 4),
            params=str(p.features.get("params", "")),
            gap=self._gap(p.token, e.member),
        )
        self.result.trades.append(trade)
        # Risk bookkeeping: entry charges were booked when the entry finished.
        self.risk.realised += gross - exit_charges - pos.extra_charges
        self.risk.slots_used -= 1
        self.risk.gross_exposure = max(self.risk.gross_exposure - e.value, 0.0)
        self.risk.on_trade_closed(net)

    def _gap(self, token: int, member: Member) -> float | None:
        o = self.day_bars.day_open.get(token)
        return None if o is None else round(o / member.ctx.prev_close - 1, 6)

    # ---------------------------------------------------------------- bar close

    def _mark(self, last_bar: dict[int, Bar]) -> None:
        mtm, est = 0.0, 0.0
        for pos in self.positions:
            if pos.open_qty <= 0:
                continue
            e = pos.entry
            bar = last_bar.get(e.proposal.token)
            if bar is None:
                continue
            avg = e.value / e.filled
            sign = e.proposal.side.sign
            mtm += sign * (bar.close - avg) * pos.open_qty
            cost = self.decision_model.marketable_cost(
                e.member.bucket, bar.close, e.member.ctx.tick
            )
            notional = bar.close * pos.open_qty
            est += cost * pos.open_qty + self.decision_model.charges(
                notional, buy=e.proposal.side is Side.SHORT
            )
        self.risk.open_mtm = mtm
        self.risk.est_exit_costs = est
        self.risk.refresh_breakers()

    def _exits_on_close(self, idx: int, bars: dict[int, Bar]) -> None:
        close_t = index_time(idx + 1)
        for pos in sorted(self.positions, key=lambda x: x.seq):
            if pos.open_qty <= 0 or pos.pending_exit_from is not None:
                continue
            p = pos.entry.proposal
            if pos.stop_triggered:  # resting stop-limit left unfilled: convert (ladder)
                pos.pending_exit_from = idx + 1
                pos.pending_stop_costs = True
                pos.reason = ExitReason.STOP_GAP if pos.exit_qty == 0 else pos.reason
                continue
            reason: ExitReason | None = None
            bar = bars.get(p.token)
            if close_t >= FLATTEN_AT:
                reason = ExitReason.FLATTEN
            elif close_t >= p.time_exit:
                reason = ExitReason.TIME
            elif p.target is not None and bar is not None:
                hit = bar.close >= p.target if p.side is Side.LONG else bar.close <= p.target
                if hit:
                    reason = ExitReason.TARGET
            if reason is None and p.exit_plan is not None and bar is not None:
                reason = _plan_exit(pos, idx, bar)
            if reason is not None:
                pos.reason = reason
                pos.pending_exit_from = idx + 1
                pos.pending_stop_costs = False
                self._cancel_entry(pos.entry)

    def _auto_square_off(self, idx: int, bars: dict[int, Bar]) -> None:
        for pos in sorted(self.positions, key=lambda x: x.seq):
            if pos.open_qty <= 0 or pos.reason is ExitReason.AUTO_SQUARE_OFF:
                continue
            if pos.entry.member.session_bars <= idx:
                continue  # session already closed (spec v1.1): squared off at day end
            pos.reason = ExitReason.AUTO_SQUARE_OFF
            pos.pending_exit_from = idx
            pos.pending_stop_costs = True
            pos.extra_charges += self.model.schedule.auto_square_off_charge()
            self._cancel_entry(pos.entry)

    def _end_of_day(self, last_bar: dict[int, Bar]) -> None:
        for e in self.entries:
            self._finish_entry(e)
        for pos in sorted(self.positions, key=lambda x: x.seq):
            if pos.open_qty <= 0:
                continue
            bar = last_bar.get(pos.entry.proposal.token)
            if bar is None:  # pragma: no cover - a position always has its entry bar
                continue
            ctx = pos.entry.member.ctx
            side = pos.entry.proposal.side
            cost = self.model.stop_cost(
                pos.entry.member.bucket, bar.close, ctx.tick, short=side is Side.SHORT
            )
            price = bar.close - cost if side is Side.LONG else bar.close + cost
            if pos.entry.member.session_bars <= AUTO_SQUARE_OFF_IDX:
                # Spec v1.1 section 8.2: the session closed before Zerodha's 15:25 square-off
                # (F&O stocks, 3 Aug to 4 Dec 2026), so the broker squares off at the last bar.
                pos.reason = ExitReason.AUTO_SQUARE_OFF
                pos.extra_charges += self.model.schedule.auto_square_off_charge()
            else:
                pos.reason = ExitReason.UNCLOSED
            self._on_exit_fill(pos, Fill(pos.open_qty, price), bar)


def _plan_exit(pos: _Pos, idx: int, bar: Bar) -> ExitReason | None:
    """Spec v1.4 exits on a closed bar; the order goes out on the next bar (marketable)."""
    p = pos.entry.proposal
    plan = p.exit_plan
    if plan is None or pos.entry_idx is None or idx < pos.entry_idx:
        return None
    sign = p.side.sign
    r = p.risk_per_share
    if r <= 0:
        return None
    if pos.best_close is None or sign * (bar.close - pos.best_close) > 0:
        pos.best_close = bar.close
    best_r = sign * (pos.best_close - p.ref_price) / r
    failed = (
        plan.fail_bars is not None
        and idx - pos.entry_idx >= plan.fail_bars
        and best_r < plan.fail_r
    )
    if failed:
        return ExitReason.FAIL
    trailed = (
        plan.trail_start_r is not None
        and best_r >= plan.trail_start_r
        and sign * (pos.best_close - bar.close) >= plan.trail_r * r
    )
    return ExitReason.TRAIL if trailed else None


def _bar_ts(day: date, idx: int) -> datetime:
    return datetime.combine(day, index_time(idx), tzinfo=IST)


StrategyFactory = Callable[[], Sequence[Strategy]]


def _check_holdout(sessions: Sequence[date], spec: RunSpec) -> None:
    if spec.holdout_start is None:
        return
    if not spec.allow_holdout:
        bad = [d for d in sessions if d >= spec.holdout_start]
        if bad:
            raise HoldoutError(
                f"run reads {len(bad)} holdout sessions from {bad[0]}; the holdout is spent "
                "only by the one holdout run"
            )
    elif any(d < spec.holdout_start for d in sessions):
        raise HoldoutError("the holdout run reads only holdout sessions")


def run_many(
    dataset: Dataset,
    factories: Mapping[str, StrategyFactory],
    spec: RunSpec,
    model: CostModel | None = None,
) -> dict[str, RunResult]:
    """Run several strategy sets over the same sessions in one pass over the data.

    Universe and bars are built once per day and shared; each set has its own risk state.
    """
    sessions = [d for d in dataset.sessions() if spec.start <= d <= spec.end]
    _check_holdout(sessions, spec)
    model = model or CostModel(scenario=spec.scenario)
    decision_model = CostModel(schedule=model.schedule, version=model.version)
    builder = UniverseBuilder(dataset, spec.universe, spec.compliance)
    sets = {k: f() for k, f in sorted(factories.items())}
    totals = {k: RunResult() for k in sets}
    for day in sessions:
        uni = builder.build(day)
        bars = DayBars.load(dataset, day, uni.members)
        for k, strategies in sets.items():
            runner = DayRunner(bars, uni, strategies, spec, model, decision_model)
            totals[k].merge(runner.run())
    return totals


def run_backtest(
    dataset: Dataset,
    make_strategies: StrategyFactory,
    spec: RunSpec,
    model: CostModel | None = None,
) -> RunResult:
    """Run one strategy set over the sessions of ``dataset`` within [spec.start, spec.end]."""
    return run_many(dataset, {"run": make_strategies}, spec, model)["run"]


__all__ = [
    "ENTRY_TTL_BARS",
    "DayBars",
    "DayRunner",
    "ExitReason",
    "HoldoutError",
    "RunResult",
    "RunSpec",
    "Trade",
    "run_backtest",
    "run_many",
]
