"""The M3 research pipeline for one family: walk-forward, scenarios, robustness, gate, report.

The holdout is a separate, one-shot step (``run_holdout``); this pipeline never reads it.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from algot.backtest.acceptance import GateInputs, GateResult, evaluate, verified
from algot.backtest.dataset import Dataset
from algot.backtest.families import Family, Params
from algot.backtest.metrics import summarise
from algot.backtest.report import ReportInputs, build_report
from algot.backtest.runner import RunSpec, Trade, run_many
from algot.backtest.universe import UniverseKind
from algot.backtest.walkforward import (
    Plan,
    WalkForward,
    plan_windows,
    rerun_selected,
    walk_forward,
)
from algot.domain.types import Side
from algot.risk.costs import BASE, DOUBLE, SHORT_SQUEEZE, STRESS


@dataclass
class ResearchOutput:
    wf: WalkForward
    gate: GateResult
    report_md: str
    report: dict[str, Any]
    oos: list[Trade]


def robustness(dataset: Dataset, wf: WalkForward, spec: RunSpec) -> dict[str, float]:
    """PF on the pre-holdout period for each +-20% variant of the holdout parameters."""
    out: dict[str, float] = {}
    for side, sr in wf.sides.items():
        if not sr.enabled or sr.final.params is None:
            continue
        variants = wf.family.robustness_variants(sr.final.params)
        factories = {label: wf.family.factory(side, p) for label, p in variants}
        runs = run_many(dataset, factories, spec)
        for label, _ in variants:
            out[f"{side.value} {label}"] = summarise(verified(runs[label].trades)).profit_factor
    return out


def run_research(
    dataset: Dataset,
    family: Family,
    *,
    first: date,
    d_end: date,
    run_meta: dict[str, Any],
    sides: Sequence[Side] = (Side.LONG, Side.SHORT),
    seed: int = 20261207,
    resamples: int = 10_000,
    vps_monthly: float | None = None,
    completeness_md: str | None = None,
    benchmark: bool = True,
    combos: Sequence[Params] | None = None,
) -> ResearchOutput:
    plan: Plan = plan_windows(first, d_end)
    spec = RunSpec(
        start=plan.first,
        end=plan.pre_holdout_end,
        scenario=BASE,
        holdout_start=plan.holdout_start,
    )
    wf = walk_forward(dataset, family, plan, sides=sides, base_spec=spec, combos=combos)
    scenarios = {
        "stress (gate)": rerun_selected(dataset, wf, STRESS),
        "short squeeze": rerun_selected(dataset, wf, SHORT_SQUEEZE),
        "double costs": rerun_selected(dataset, wf, DOUBLE),
    }
    no_index = rerun_selected(dataset, wf, BASE, index_filter=False)
    bench = None
    if benchmark:
        bench = rerun_selected(
            dataset,
            wf,
            BASE,
            universe_spec=RunSpec(
                start=plan.first, end=plan.pre_holdout_end, universe=UniverseKind.BENCHMARK
            ),
        )
    robust = robustness(dataset, wf, spec)
    wf.searches += len(robust) + 1  # robustness variants + the side decision (spec 8.4)
    gate = evaluate(
        GateInputs(
            wf=wf,
            stress_oos=scenarios["stress (gate)"],
            robustness=robust,
            holdout=None,
            vps_monthly=vps_monthly,
            a10_applies=family.a10_applies,
            seed=seed,
            resamples=resamples,
            compliance_gaps=dataset.compliance_gaps(plan.first, plan.pre_holdout_end),
        )
    )
    skips: Counter[str] = Counter()
    excluded: Counter[str] = Counter()
    for sr in wf.sides.values():
        if sr.final.params is not None:
            r = sr.grid_runs[sr.final.params.key()]
            skips.update(r.skips)
            excluded.update(r.excluded)
    md, data = build_report(
        ReportInputs(
            wf=wf,
            gate=gate,
            run_meta=run_meta,
            scenarios=scenarios,
            benchmark=bench,
            no_index_filter=no_index,
            robustness=robust,
            skips=skips,
            excluded=excluded,
            sessions=list(dataset.sessions()),
            completeness_md=completeness_md,
        )
    )
    return ResearchOutput(wf, gate, md, data, gate.verified_oos)


def run_holdout(
    dataset: Dataset,
    family: Family,
    params: dict[Side, Params],
    plan: Plan,
) -> list[Trade]:
    """The one holdout run: frozen parameters per enabled side, holdout sessions only.

    The caller must record the run (``runs.holdout_used``) before calling this, so a second
    attempt is refused by the database even if this one fails part-way.
    """
    spec = RunSpec(
        start=plan.holdout_start,
        end=plan.d_end,
        holdout_start=plan.holdout_start,
        allow_holdout=True,
    )
    factories = {side.value: family.factory(side, p) for side, p in sorted(params.items())}
    runs = run_many(dataset, factories, spec)
    return [t for r in runs.values() for t in r.trades]


__all__ = ["ResearchOutput", "robustness", "run_holdout", "run_research"]
