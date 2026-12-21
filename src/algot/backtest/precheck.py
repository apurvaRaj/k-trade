"""F0, the counts-only cost-rule feasibility pre-check (M0 spec v1.3 section 6; v1.4 F0-T).

For each new family (G1, G2), side, stop type and liquidity bucket it counts the
instrument-days where the entry trigger fires and R passes the cost floor and the width cap.
No fill is simulated and no P&L is computed, so it uses up no test.

Pre-registered choices (fixed in this file before any count was read):
- Triggers use the most permissive grid values (G1: g = 1%, k = 2.0; G2: k = 1.0), so the
  count is an upper bound. A family that cannot reach the threshold even then cannot reach A1.
- Projected trades = passing signals whose session falls inside the walk-forward test
  windows, summed over both sides using each side's best stop type. Slot limits, daily loss
  caps and unfilled entries are ignored, which again makes it an upper bound.
- Threshold: ``MIN_PROJECTED_TRADES`` = 300 (spec v1.3 section 6). Below it the family is
  dropped. A side with no passing instrument-day in any bucket is dropped.

F0-T (spec v1.4 section 6, ORB-T): same counting, with ORB-T's own filters (daily trend,
relative strength, cost-floor pre-filter) applied by the strategy, at the frozen grid's
k = 2.0 and every n and stop type, each its own row (best per side counts). Because A1 counts
holdout trades too, ``holdout_scale`` scales the walk-forward count by
(test-window days + holdout days) / test-window days. Holdout sessions are never read.
Plain ORB (``orb``) is counted the same way as a reference only. ``ORB_ACTUAL_WF_TRADES`` (236,
run 2bbde754) divided by plain ORB's count gives the realisation ratio; the ORB-T projection
times that ratio is the figure judged against 300 (spec v1.4 s4A).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from algot.backtest.dataset import Dataset
from algot.backtest.runner import DayBars, _bar_ts
from algot.backtest.universe import CompliancePolicy, UniverseBuilder, UniverseKind
from algot.backtest.walkforward import Plan
from algot.domain.types import Side
from algot.risk.costs import BASE, CostModel
from algot.risk.sizing import SizingLimits, size_entry
from algot.strategy.base import SESSION_BARS, Strategy
from algot.strategy.orb import OrbParams, OrbStrategy
from algot.strategy.v13 import (
    G1GapAndGoStrategy,
    G1Params,
    G2Params,
    G2PreviousDayBreakoutStrategy,
)
from algot.strategy.v14 import OrbTParams, OrbTStrategy

MIN_PROJECTED_TRADES = 300
ORB_ACTUAL_WF_TRADES = 236  # completed OOS trades, both sides, ORB run 2bbde754 (16 Dec 2026)
BUCKETS = ("A", "B", "C")

# family -> stop label -> factory(side). Permissive trigger values, one entry per stop choice.
CONFIGS: dict[str, dict[str, Callable[[Side], Strategy]]] = {
    "g1": {
        stop: (lambda side, stop=stop: G1GapAndGoStrategy(side, G1Params(g=0.01, k=2.0, stop=stop)))  # type: ignore[misc]
        for stop in ("range_opposite", "range_mid", "atr")
    },
    "g2": {
        f"s={s:g}": (lambda side, s=s: G2PreviousDayBreakoutStrategy(side, G2Params(k=1.0, s=s)))  # type: ignore[misc]
        for s in (0.25, 0.35, 0.5)
    },
    "orb_t": {
        f"n={n},{stop}": (
            lambda side, n=n, stop=stop: OrbTStrategy(side, OrbTParams(n=n, k=2.0, stop=stop))  # type: ignore[misc]
        )
        for n in (5, 15, 30)
        for stop in ("or_opposite", "or_mid", "atr")
    },
    "orb": {
        f"n={n},{stop}": (
            lambda side, n=n, stop=stop: OrbStrategy(  # type: ignore[misc]
                side, OrbParams(n=n, k=2.0, stop=stop, target="none")
            )
        )
        for n in (5, 15, 30)
        for stop in ("or_opposite", "or_mid", "atr")
    },
}
# Families judged by spec v1.4's F0-T rule; ``orb`` is reported, never judged.
SCALED_FAMILIES = ("orb_t", "orb")
REFERENCE_FAMILIES = ("orb",)


def holdout_scale(plan: Plan) -> float:
    """(test-window days + holdout days) / test-window days, from calendar dates only."""
    oos = sum((w.test_end - w.test_start).days + 1 for w in plan.windows)
    hold = (plan.d_end - plan.holdout_start).days + 1
    return (oos + hold) / oos if oos else 1.0


@dataclass
class Cell:
    triggers: int = 0
    passed: int = 0
    passed_oos: int = 0
    reasons: Counter[str] = field(default_factory=Counter)


Key = tuple[str, str, str, str]  # family, side, stop, bucket


def run_precheck(
    dataset: Dataset, plan: Plan, families: tuple[str, ...] = ("g1", "g2")
) -> dict[Key, Cell]:
    oos = [(w.test_start, w.test_end) for w in plan.windows]
    sessions = [d for d in dataset.sessions() if plan.first <= d <= plan.pre_holdout_end]
    builder = UniverseBuilder(dataset, UniverseKind.ACCEPTANCE, CompliancePolicy.FAIL_CLOSED)
    model = CostModel(scenario=BASE)
    limits = SizingLimits()
    cells: dict[Key, Cell] = defaultdict(Cell)
    for day in sessions:
        uni = builder.build(day)
        bars = DayBars.load(dataset, day, uni.members)
        ctx = {t: m.ctx for t, m in uni.members.items()}
        in_oos = any(a <= day <= b for a, b in oos)
        for fam in families:
            for stop, make in CONFIGS[fam].items():
                for side in (Side.LONG, Side.SHORT):
                    strat = make(side)
                    strat.start_day(day, ctx)
                    for idx in range(SESSION_BARS):
                        props = strat.on_bar_close(
                            _bar_ts(day, idx), bars.by_idx[idx], bars.index_bars.get(idx)
                        )
                        for p in props:
                            m = uni.members[p.token]
                            sz = size_entry(
                                ref_price=p.ref_price,
                                stop=p.stop_trigger,
                                atr=m.ctx.atr,
                                bucket=m.bucket,
                                tick=m.ctx.tick,
                                limits=limits,
                                model=model,
                            )
                            c = cells[(fam, side.value, stop, m.bucket)]
                            c.triggers += 1
                            if sz.approved:
                                c.passed += 1
                                c.passed_oos += in_oos
                            else:
                                c.reasons[sz.reason or "other"] += 1
    return dict(cells)


def summarise_precheck(
    cells: dict[Key, Cell], scale: Mapping[str, float] | None = None
) -> dict[str, object]:
    """Per-family verdict by the pre-registered rule; ``scale`` maps family -> factor."""
    scale = scale or {}
    out: dict[str, object] = {}
    for fam in sorted({k[0] for k in cells}):
        sides: dict[str, dict[str, object]] = {}
        total = 0
        for side in (Side.LONG.value, Side.SHORT.value):  # the keys run_precheck stores
            by_stop: dict[str, int] = defaultdict(int)
            any_pass = False
            for (f, s, stop, _b), c in cells.items():
                if f == fam and s == side:
                    by_stop[stop] += c.passed_oos
                    any_pass = any_pass or c.passed > 0
            best = max(by_stop.items(), key=lambda kv: kv[1], default=("", 0))
            sides[side] = {
                "dropped": not any_pass,
                "best_stop": best[0],
                "projected_oos": best[1] if any_pass else 0,
            }
            total += int(sides[side]["projected_oos"])  # type: ignore[call-overload]
        factor = scale.get(fam, 1.0)
        projected = round(total * factor)
        out[fam] = {
            "sides": sides,
            "projected_oos_trades": projected,
            "walk_forward_count": total,
            "scale": round(factor, 4),
            "threshold": MIN_PROJECTED_TRADES,
            "reference_only": fam in REFERENCE_FAMILIES,
            "dropped": projected < MIN_PROJECTED_TRADES,
        }
    ref = out.get("orb")
    if isinstance(ref, dict) and "orb_t" in out:
        ref_count = int(ref["walk_forward_count"])
        ratio = min(1.0, ORB_ACTUAL_WF_TRADES / ref_count) if ref_count else 0.0
        info: Any = out["orb_t"]
        calibrated = round(int(info["walk_forward_count"]) * ratio * float(info["scale"]))
        info["realisation_ratio"] = round(ratio, 4)
        info["calibrated_projection"] = calibrated
        info["raw_projection"] = info["projected_oos_trades"]
        info["dropped"] = calibrated < MIN_PROJECTED_TRADES
    return out


def precheck_markdown(
    cells: dict[Key, Cell], summary: dict[str, object], plan: Plan, meta: Mapping[str, object]
) -> str:
    lines = [
        "# F0 cost-rule pre-check (spec v1.3 section 6; ORB-T: spec v1.4 section 6)",
        "",
        f"Threshold written before the count: **{MIN_PROJECTED_TRADES}** projected trades "
        "inside the walk-forward test windows (both sides, each side's best stop type). "
        "Triggers use the most permissive grid values, so every figure is an upper bound. "
        "Counts only: no fills, no P&L.",
        "",
        f"Pre-holdout period {plan.first} to {plan.pre_holdout_end}; "
        f"{len(plan.windows)} test windows. Data hash `{meta.get('data_hash')}`, "
        f"git `{meta.get('git_sha')}`.",
        "",
        "| Family | Side | Stop | Bucket | Triggers | Pass the cost rule | Pass in OOS windows | "
        "Main reject reasons |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for (fam, side, stop, bucket), c in sorted(cells.items()):
        why = ", ".join(f"{k} {v}" for k, v in c.reasons.most_common(3))
        lines.append(
            f"| {fam} | {side} | {stop} | {bucket} | {c.triggers} | {c.passed} | "
            f"{c.passed_oos} | {why} |"
        )
    lines += ["", "## Verdict by the pre-registered rule", ""]
    for fam, info in summary.items():
        d: Any = info
        verdict = "DROPPED (cannot reach A1)" if d["dropped"] else "goes to walk-forward"
        if d.get("reference_only"):
            verdict = "reference only, not judged"
        scaled = (
            f" ({d['walk_forward_count']} in test windows x {d['scale']} for the holdout)"
            if d.get("scale", 1.0) != 1.0
            else ""
        )
        lines.append(
            f"- **{fam}**: projected {d['projected_oos_trades']} OOS trades{scaled} "
            f"vs {MIN_PROJECTED_TRADES}: {verdict}"
        )
        if "calibrated_projection" in d:
            lines.append(
                f"  - ORB-calibrated: {d['calibrated_projection']} (raw {d['raw_projection']} "
                f"x realisation ratio {d['realisation_ratio']} = {ORB_ACTUAL_WF_TRADES} real ORB "
                f"trades / plain ORB's count). Judged on this figure. A1 needs "
                f"{MIN_PROJECTED_TRADES} real completed trades."
            )
        for side, s in d["sides"].items():
            note = (
                "side dropped, no instrument-day passes"
                if s["dropped"]
                else (f"best stop {s['best_stop']}, {s['projected_oos']} in OOS windows")
            )
            lines.append(f"  - {side}: {note}")
    return "\n".join(lines) + "\n"


__all__ = [
    "BUCKETS",
    "CONFIGS",
    "MIN_PROJECTED_TRADES",
    "ORB_ACTUAL_WF_TRADES",
    "REFERENCE_FAMILIES",
    "SCALED_FAMILIES",
    "Cell",
    "holdout_scale",
    "precheck_markdown",
    "run_precheck",
    "summarise_precheck",
]
