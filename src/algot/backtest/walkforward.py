"""Walk-forward selection, side decision and holdout parameters (M0 spec 8.3 to 8.5).

Sessions are independent (no overnight positions, daily limits reset), so each parameter set
is run once over the whole pre-holdout period and its trade list is sliced into windows.
"""

from __future__ import annotations

import calendar
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta

from algot.backtest.dataset import Dataset
from algot.backtest.families import Family, Params
from algot.backtest.metrics import summarise
from algot.backtest.runner import RunResult, RunSpec, Trade, run_many
from algot.domain.types import Side
from algot.risk.costs import CostModel, Scenario

TRAIN_MONTHS = 12
TEST_MONTHS = (3, 2)  # preferred, then the shortest allowed
MIN_WINDOWS = 8
MIN_TRAIN_TRADES = 60
HOLDOUT_MONTHS = 6


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


@dataclass(frozen=True, slots=True)
class Window:
    train_start: date
    train_end: date  # inclusive
    test_start: date
    test_end: date  # inclusive


@dataclass(frozen=True, slots=True)
class Plan:
    first: date
    d_end: date
    holdout_start: date
    pre_holdout_end: date
    test_months: int
    windows: tuple[Window, ...]
    can_gate: bool
    note: str


def holdout_start_for(d_end: date) -> date:
    return add_months(d_end, -HOLDOUT_MONTHS) + timedelta(days=1)


def plan_windows(first: date, d_end: date) -> Plan:
    """12-month rolling training, 3-month tests (2 if needed for 8 windows), step = test."""
    hs = holdout_start_for(d_end)
    pre_end = hs - timedelta(days=1)

    def build(test: int) -> list[Window]:
        out: list[Window] = []
        k = 0
        while True:
            ts = add_months(first, TRAIN_MONTHS + k * test)
            te = add_months(first, TRAIN_MONTHS + (k + 1) * test) - timedelta(days=1)
            if te > pre_end:
                return out
            out.append(Window(add_months(ts, -TRAIN_MONTHS), ts - timedelta(days=1), ts, te))
            k += 1

    for test in TEST_MONTHS:
        ws = build(test)
        if len(ws) >= MIN_WINDOWS:
            return Plan(first, d_end, hs, pre_end, test, tuple(ws), True, "")
    shortest = TEST_MONTHS[-1]
    ws = build(shortest)
    note = (
        f"only {len(ws)} test windows fit before the holdout (needs {MIN_WINDOWS}: at least "
        f"{TRAIN_MONTHS + MIN_WINDOWS * shortest} months of pre-holdout data); M3 cannot gate"
    )
    return Plan(first, d_end, hs, pre_end, shortest, tuple(ws), False, note)


def _between(trades: Sequence[Trade], start: date, end: date) -> list[Trade]:
    return [t for t in trades if start <= t.day <= end]


@dataclass(frozen=True, slots=True)
class Selection:
    params: Params | None
    smoothed: float
    own: float
    trades: int
    eligible: int  # combinations with >= 60 training trades


def select(
    family: Family, trades_by_combo: Mapping[str, Sequence[Trade]], combos: Sequence[Params]
) -> Selection:
    """Highest neighbourhood-smoothed net expectancy among combos with >= 60 trades.

    The smoothing mean takes the combination's own expectancy and that of its immediate
    neighbours that also have >= 60 training trades.

    Ties go to the combination closest to the defaults, then to grid order.
    """
    stats = {}
    for p in combos:
        ts = trades_by_combo[p.key()]
        stats[p.key()] = (summarise(ts).expectancy, len(ts))
    best: tuple[float, int, int] | None = None
    chosen: Selection = Selection(None, 0.0, 0.0, 0, 0)
    eligible = 0
    for order, p in enumerate(combos):
        own, n = stats[p.key()]
        if n < MIN_TRAIN_TRADES:
            continue
        eligible += 1
        vals = [own]
        for q in family.neighbours(p):
            e, m = stats.get(q.key(), (0.0, 0))
            if m >= MIN_TRAIN_TRADES:
                vals.append(e)
        smoothed = sum(vals) / len(vals)
        rank = (smoothed, -family.distance_from_default(p), -order)
        if best is None or rank > best:
            best = rank
            chosen = Selection(p, smoothed, own, n, 0)
    return Selection(chosen.params, chosen.smoothed, chosen.own, chosen.trades, eligible)


@dataclass
class WindowResult:
    window: Window
    selection: Selection
    oos: list[Trade]

    @property
    def expectancy(self) -> float:
        return summarise(self.oos).expectancy


@dataclass
class SideResult:
    side: Side
    windows: list[WindowResult]
    grid_runs: Mapping[str, RunResult]
    final: Selection  # selected on the last 12 months before the holdout
    enabled: bool = True
    combos_run: int = 0

    @property
    def oos(self) -> list[Trade]:
        return [t for w in self.windows for t in w.oos]


@dataclass
class WalkForward:
    family: Family
    plan: Plan
    sides: dict[Side, SideResult] = field(default_factory=dict)
    searches: int = 0

    def oos(self, *, enabled_only: bool = True) -> list[Trade]:
        return [t for s in self.sides.values() if s.enabled or not enabled_only for t in s.oos]


def grid_runs(
    dataset: Dataset,
    family: Family,
    side: Side,
    combos: Sequence[Params],
    spec: RunSpec,
    model: CostModel | None = None,
) -> dict[str, RunResult]:
    factories = {p.key(): family.factory(side, p) for p in combos}
    return run_many(dataset, factories, spec, model)


def walk_forward(
    dataset: Dataset,
    family: Family,
    plan: Plan,
    *,
    sides: Sequence[Side] = (Side.LONG, Side.SHORT),
    base_spec: RunSpec | None = None,
    combos: Sequence[Params] | None = None,
) -> WalkForward:
    """Run the grid per side over the pre-holdout period, select per window, stitch OOS.

    ``combos`` restricts the grid (tests only); a research run always uses the full grid.
    """
    combos = list(combos) if combos is not None else family.combos()
    spec = base_spec or RunSpec(start=plan.first, end=plan.pre_holdout_end)
    spec = RunSpec(
        start=plan.first,
        end=plan.pre_holdout_end,
        scenario=spec.scenario,
        universe=spec.universe,
        limits=spec.limits,
        sizing=spec.sizing,
        holdout_start=plan.holdout_start,
    )
    wf = WalkForward(family, plan)
    for side in sides:
        runs = grid_runs(dataset, family, side, combos, spec)
        windows: list[WindowResult] = []
        for w in plan.windows:
            train = {k: _between(r.trades, w.train_start, w.train_end) for k, r in runs.items()}
            sel = select(family, train, combos)
            oos: list[Trade] = []
            if sel.params is not None:
                oos = _between(runs[sel.params.key()].trades, w.test_start, w.test_end)
            windows.append(WindowResult(w, sel, oos))
        last_train_start = add_months(plan.holdout_start, -TRAIN_MONTHS)
        final_train = {
            k: _between(r.trades, last_train_start, plan.pre_holdout_end) for k, r in runs.items()
        }
        final = select(family, final_train, combos)
        sr = SideResult(side, windows, runs, final, combos_run=len(combos))
        sr.enabled = summarise(sr.oos).expectancy > 0  # spec 8.4 side decision
        wf.sides[side] = sr
        wf.searches += len(combos)
    return wf


def rerun_selected(
    dataset: Dataset,
    wf: WalkForward,
    scenario: Scenario,
    *,
    universe_spec: RunSpec | None = None,
    index_filter: bool = True,
) -> list[Trade]:
    """Stitched OOS trades of the selected combos under another scenario or universe.

    Used for stress (A2), the reported scenarios, the Nifty 500 benchmark and the
    without-index-filter diagnostic. Enabled sides only.
    """
    plan = wf.plan
    base = universe_spec or RunSpec(start=plan.first, end=plan.pre_holdout_end)
    spec = RunSpec(
        start=plan.first,
        end=plan.pre_holdout_end,
        scenario=scenario,
        universe=base.universe,
        limits=base.limits,
        sizing=base.sizing,
        holdout_start=plan.holdout_start,
    )
    out: list[Trade] = []
    for side, sr in wf.sides.items():
        if not sr.enabled:
            continue
        chosen = {
            w.selection.params.key(): replace(w.selection.params, index_filter=index_filter)
            for w in sr.windows
            if w.selection.params is not None
        }
        if not chosen:
            continue
        factories = {k: wf.family.factory(side, p) for k, p in chosen.items()}
        runs = run_many(dataset, factories, spec)
        for w in sr.windows:
            if w.selection.params is None:
                continue
            out.extend(
                _between(
                    runs[w.selection.params.key()].trades, w.window.test_start, w.window.test_end
                )
            )
    return out


__all__ = [
    "HOLDOUT_MONTHS",
    "MIN_TRAIN_TRADES",
    "MIN_WINDOWS",
    "Plan",
    "Selection",
    "SideResult",
    "WalkForward",
    "Window",
    "WindowResult",
    "add_months",
    "grid_runs",
    "holdout_start_for",
    "plan_windows",
    "rerun_selected",
    "select",
    "walk_forward",
]
