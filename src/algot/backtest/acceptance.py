"""The M3 gate: acceptance criteria A1 to A10 per family (M0 spec section 10).

Metrics use acceptance-universe trades whose filters are all verified except the two always
estimated (spread, MIS), as section 3.1 requires. A0 (ADR-0019) is a precondition: every
session the gate reads must have a complete F&O-ban, ASM/GSM and price-band list, or the
gate stays PENDING whatever the other criteria say.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum

from algot.backtest.bootstrap import BootstrapResult, pigeonhole_bootstrap
from algot.backtest.metrics import concentration, max_drawdown, ordered, summarise
from algot.backtest.runner import Trade
from algot.backtest.walkforward import MIN_WINDOWS, WalkForward

MIN_OOS_TRADES = 300
PF_BASE = 1.2
PF_STRESS = 1.0
PF_ROBUST = 1.0
MAX_CONCENTRATION = 0.15
MAX_DRAWDOWN = 10_000.0
WF_POSITIVE_SHARE = 2 / 3
KITE_MONTHLY = 500.0


class Verdict(StrEnum):
    PASS = "pass"  # noqa: S105 - a verdict, not a password
    FAIL = "fail"
    PENDING = "pending"  # needs an input that does not exist yet (holdout, VPS bill)
    REPORT = "report"  # reported, not a pass mark


@dataclass(frozen=True, slots=True)
class Criterion:
    id: str
    name: str
    verdict: Verdict
    value: str
    rule: str


@dataclass
class GateInputs:
    wf: WalkForward
    stress_oos: Sequence[Trade]
    robustness: dict[str, float] | None = None  # variant label -> profit factor
    holdout: Sequence[Trade] | None = None
    vps_monthly: float | None = None
    a10_applies: bool = True  # False under spec v1.3 section 10 (G1, G2)
    seed: int = 20261207
    resamples: int = 10_000
    # Sessions without a complete list, per compliance dataset, over every session the gate
    # reads (walk-forward OOS and, when run, the holdout). None: not checked -> PENDING.
    compliance_gaps: Mapping[str, Sequence[date]] | None = None


@dataclass
class GateResult:
    family: str
    criteria: list[Criterion] = field(default_factory=list)
    bootstrap: BootstrapResult | None = None
    verified_oos: list[Trade] = field(default_factory=list)
    unverified_oos: int = 0

    @property
    def passed(self) -> bool:
        return all(c.verdict in (Verdict.PASS, Verdict.REPORT) for c in self.criteria)

    @property
    def status(self) -> str:
        if any(c.verdict is Verdict.FAIL for c in self.criteria):
            return "FAIL"
        if any(c.verdict is Verdict.PENDING for c in self.criteria):
            return "PENDING"
        return "PASS"


def verified(trades: Sequence[Trade]) -> list[Trade]:
    return [t for t in trades if t.verified]


def _pf(x: float) -> str:
    return "inf" if x == float("inf") else f"{x:.3f}"


def compliance_criterion(gaps: Mapping[str, Sequence[date]] | None) -> Criterion:
    rule = "complete F&O ban, ASM/GSM and price-band lists for every session the gate reads"
    if gaps is None:
        return Criterion("A0", "Compliance evidence", Verdict.PENDING, "not checked", rule)
    missing = {k: v for k, v in gaps.items() if v}
    if not missing:
        return Criterion("A0", "Compliance evidence", Verdict.PASS, "all sessions covered", rule)
    value = "; ".join(
        f"{k} missing {len(v)} sessions (first {min(v)})" for k, v in sorted(missing.items())
    )
    return Criterion("A0", "Compliance evidence", Verdict.PENDING, value, rule)


def evaluate(inp: GateInputs) -> GateResult:
    wf = inp.wf
    res = GateResult(wf.family.name)
    res.criteria.append(compliance_criterion(inp.compliance_gaps))
    all_oos = wf.oos()
    oos = verified(all_oos)
    res.verified_oos = oos
    res.unverified_oos = len(all_oos) - len(oos)
    stress = verified(inp.stress_oos)
    hold = verified(inp.holdout) if inp.holdout is not None else None
    s = summarise(oos)
    c = res.criteria

    n_total = len(oos) + (len(hold) if hold is not None else 0)
    c.append(
        Criterion(
            "A1",
            "Sample",
            Verdict.PASS
            if n_total >= MIN_OOS_TRADES
            else Verdict.FAIL
            if hold is not None
            else Verdict.PENDING,
            f"{len(oos)} walk-forward + {len(hold) if hold is not None else 'pending'} holdout",
            f">= {MIN_OOS_TRADES} completed OOS trades, walk-forward + holdout",
        )
    )
    ss = summarise(stress)
    ok2 = s.profit_factor >= PF_BASE and ss.profit_factor > PF_STRESS and s.trades > 0
    c.append(
        Criterion(
            "A2",
            "Profit factor",
            Verdict.PASS if ok2 else Verdict.FAIL,
            f"base {_pf(s.profit_factor)}, stress {_pf(ss.profit_factor)}",
            f">= {PF_BASE} base and > {PF_STRESS} stress, walk-forward OOS",
        )
    )
    if oos:
        bs = pigeonhole_bootstrap(
            [(t.day, t.token, t.net_pnl) for t in oos], resamples=inp.resamples, seed=inp.seed
        )
        res.bootstrap = bs
        c.append(
            Criterion(
                "A3",
                "Joint bootstrap",
                Verdict.PASS if bs.lower > 0 else Verdict.FAIL,
                f"lower 95% {bs.lower:.2f} (estimate {bs.estimate:.2f}, seed {bs.seed}, "
                f"{bs.resamples} resamples)",
                "two-way pigeonhole bootstrap 95% lower bound of expectancy > 0",
            )
        )
    else:
        c.append(Criterion("A3", "Joint bootstrap", Verdict.FAIL, "no trades", "> 0"))
    windows = wf.plan.windows
    positive = 0
    for i in range(len(windows)):
        trades = [t for sr in wf.sides.values() if sr.enabled for t in verified(sr.windows[i].oos)]
        if trades and summarise(trades).expectancy > 0:
            positive += 1
    ok4 = len(windows) >= MIN_WINDOWS and positive >= WF_POSITIVE_SHARE * len(windows)
    c.append(
        Criterion(
            "A4",
            "Walk-forward",
            Verdict.PASS if ok4 else Verdict.FAIL,
            f"{positive} of {len(windows)} windows positive"
            + ("" if wf.plan.can_gate else f"; {wf.plan.note}"),
            f">= {MIN_WINDOWS} windows, >= 2/3 positive",
        )
    )
    if hold is None:
        c.append(Criterion("A5", "Holdout", Verdict.PENDING, "not run", "one run, expectancy > 0"))
    else:
        he = summarise(hold).expectancy
        c.append(
            Criterion(
                "A5",
                "Holdout",
                Verdict.PASS if hold and he > 0 else Verdict.FAIL,
                f"{len(hold)} trades, expectancy {he:.2f}",
                "one run per family, net expectancy > 0 at base costs",
            )
        )
    if inp.robustness is None:
        c.append(Criterion("A6", "Robustness", Verdict.PENDING, "not run", "PF > 1.0 each"))
    else:
        worst = min(inp.robustness.values()) if inp.robustness else 0.0
        c.append(
            Criterion(
                "A6",
                "Robustness",
                Verdict.PASS if inp.robustness and worst > PF_ROBUST else Verdict.FAIL,
                f"worst PF {_pf(worst)} over {len(inp.robustness)} variants",
                "PF > 1.0 for every +-20% move of a numeric tunable, pre-holdout",
            )
        )
    sym, share = concentration(oos)
    c.append(
        Criterion(
            "A7",
            "Concentration",
            Verdict.PASS if s.net > 0 and share <= MAX_CONCENTRATION else Verdict.FAIL,
            f"{sym}: {share:.1%}" if share != float("inf") else f"{sym}: net profit <= 0",
            f"no instrument > {MAX_CONCENTRATION:.0%} of net OOS profit",
        )
    )
    dd = max_drawdown([t.net_pnl for t in ordered(oos)])
    c.append(
        Criterion(
            "A8",
            "Drawdown",
            Verdict.PASS if dd < MAX_DRAWDOWN else Verdict.FAIL,
            f"Rs {dd:,.0f}",
            f"max drawdown of stitched OOS equity < Rs {MAX_DRAWDOWN:,.0f}",
        )
    )
    c.append(
        Criterion(
            "A9",
            "Tradability",
            Verdict.REPORT,
            f"{len(oos)} verified-label trades used, {res.unverified_oos} excluded; "
            "spread and MIS eligibility always estimated",
            "results on verified-label trades; estimated filters named",
        )
    )
    months = len(windows) * wf.plan.test_months
    monthly = s.net / months if months else 0.0
    if not inp.a10_applies:
        c.append(
            Criterion(
                "A10",
                "Running costs",
                Verdict.REPORT,
                f"Rs {monthly:,.0f} a month; gate removed",
                "removed by spec v1.3 section 10 (AWS and Kite bills outside the gates)",
            )
        )
    elif inp.vps_monthly is None:
        c.append(
            Criterion(
                "A10",
                "Running costs",
                Verdict.PENDING,
                f"Rs {monthly:,.0f} a month; VPS bill not recorded",
                "mean monthly OOS net > Kite Rs 500 + VPS bill",
            )
        )
    else:
        need = KITE_MONTHLY + inp.vps_monthly
        c.append(
            Criterion(
                "A10",
                "Running costs",
                Verdict.PASS if monthly > need else Verdict.FAIL,
                f"Rs {monthly:,.0f} a month vs Rs {need:,.0f}",
                "mean monthly OOS net > Kite Rs 500 + VPS bill",
            )
        )
    return res


__all__ = [
    "Criterion",
    "GateInputs",
    "GateResult",
    "Verdict",
    "compliance_criterion",
    "evaluate",
    "verified",
]
