"""Gate A1-A10 (spec section 10) and the research report."""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta

import pytest

from algot.backtest.acceptance import GateInputs, Verdict, evaluate
from algot.backtest.families import ORB
from algot.backtest.report import (
    ReportInputs,
    build_report,
    dumps,
    monthly_expiry,
    trades_csv,
    trades_hash,
)
from algot.backtest.runner import Trade
from algot.backtest.walkforward import (
    Selection,
    SideResult,
    WalkForward,
    WindowResult,
    plan_windows,
)
from algot.domain.types import Side

from .helpers import trade

PLAN = plan_windows(date(2023, 1, 1), date(2026, 7, 31))


def window_trades(
    w_index: int,
    pnl_win: float = 100.0,
    pnl_loss: float = -60.0,
    n: int = 40,
    verified: bool = True,
) -> list[Trade]:
    w = PLAN.windows[w_index]
    out = []
    for i in range(n):
        d = w.test_start + timedelta(days=i % 60)
        pnl = pnl_loss if i % 3 == 0 else pnl_win
        out.append(trade(d, 100 + i % 25, pnl, verified=verified))
    return out


def wf_with(per_window: list[list[Trade]], short: list[list[Trade]] | None = None) -> WalkForward:
    wf = WalkForward(ORB, PLAN)
    sel = Selection(ORB.defaults, 1.0, 1.0, 60, 54)
    wf.sides[Side.LONG] = SideResult(
        Side.LONG,
        [WindowResult(w, sel, t) for w, t in zip(PLAN.windows, per_window, strict=True)],
        {},
        sel,
    )
    if short is not None:
        ss = SideResult(
            Side.SHORT,
            [
                WindowResult(w, Selection(None, 0, 0, 0, 0), t)
                for w, t in zip(PLAN.windows, short, strict=True)
            ],
            {},
            Selection(None, 0, 0, 0, 0),
            enabled=False,
        )
        wf.sides[Side.SHORT] = ss
    wf.searches = 108
    return wf


def verdicts(res) -> dict[str, Verdict]:  # type: ignore[no-untyped-def]
    return {c.id: c.verdict for c in res.criteria}


GOOD = [window_trades(i) for i in range(8)]


@pytest.mark.req("A-STATISTICS", "A-FILTER-EVIDENCE")
def test_gate_pending_then_pass() -> None:
    wf = wf_with(GOOD, short=[window_trades(i, -100, -100, 5) for i in range(8)])
    res = evaluate(GateInputs(wf, stress_oos=GOOD[0], robustness={"x": 1.3}, resamples=2_000))
    v = verdicts(res)
    assert v["A1"] is Verdict.PASS  # 320 walk-forward trades
    assert v["A2"] is v["A3"] is v["A4"] is v["A6"] is v["A7"] is v["A8"] is Verdict.PASS
    assert v["A5"] is v["A10"] is Verdict.PENDING
    assert v["A0"] is Verdict.PENDING  # compliance coverage not checked
    assert v["A9"] is Verdict.REPORT
    assert res.status == "PENDING"
    assert not res.passed
    assert len(res.verified_oos) == 320  # the disabled short side is not counted
    hold = window_trades(7, n=20)
    full: dict[str, list[date]] = {"FO_BAN": [], "SURVEILLANCE": [], "PRICE_BAND": []}
    gappy = {**full, "SURVEILLANCE": [date(2026, 3, 2)]}
    held = evaluate(
        GateInputs(
            wf,
            GOOD[0],
            {"x": 1.3},
            holdout=hold,
            vps_monthly=50.0,
            resamples=2_000,
            compliance_gaps=gappy,
        )
    )
    assert held.status == "PENDING"  # everything else passes; one session lacks ASM/GSM
    a0 = next(c for c in held.criteria if c.id == "A0")
    assert "SURVEILLANCE missing 1 sessions (first 2026-03-02)" in a0.value
    done = evaluate(
        GateInputs(
            wf,
            GOOD[0],
            {"x": 1.3},
            holdout=hold,
            vps_monthly=50.0,
            resamples=2_000,
            compliance_gaps=full,
        )
    )
    assert done.status == "PASS"
    assert done.passed
    assert done.bootstrap is not None
    assert done.bootstrap.lower > 0


def test_gate_failures() -> None:
    bad_stress = [trade(date(2024, 1, 2), 1, -10)]
    res = evaluate(
        GateInputs(
            wf_with(GOOD),
            bad_stress,
            {"n -20%": 0.9},
            resamples=1_000,
            holdout=[trade(date(2026, 3, 2), 1, -5)],
            vps_monthly=1e9,
        )
    )
    v = verdicts(res)
    assert v["A2"] is v["A6"] is v["A5"] is v["A10"] is Verdict.FAIL
    assert res.status == "FAIL"
    # Mostly losing windows: walk-forward and bootstrap fail.
    losing = [window_trades(i, 10, -60) for i in range(8)]
    v2 = verdicts(evaluate(GateInputs(wf_with(losing), losing[0], None, resamples=1_000)))
    assert v2["A3"] is v2["A4"] is Verdict.FAIL
    assert v2["A6"] is Verdict.PENDING
    # One instrument makes all the money: concentration fails.
    conc = [
        [trade(PLAN.windows[i].test_start, 1, 1000), *window_trades(i, 1, -1)] for i in range(8)
    ]
    assert verdicts(evaluate(GateInputs(wf_with(conc), conc[0], resamples=1_000)))["A7"] is (
        Verdict.FAIL
    )
    # A deep drawdown.
    dd = [window_trades(i) for i in range(8)]
    dd[3] = [trade(PLAN.windows[3].test_start, 1, -11_000)] + dd[3]
    assert verdicts(evaluate(GateInputs(wf_with(dd), dd[0], resamples=1_000)))["A8"] is (
        Verdict.FAIL
    )
    # Unverified trades are not counted.
    unv = [window_trades(i, verified=False) for i in range(8)]
    r = evaluate(GateInputs(wf_with(unv), unv[0], resamples=1_000))
    assert r.unverified_oos == 320
    assert verdicts(r)["A3"] is Verdict.FAIL
    assert verdicts(r)["A1"] is Verdict.PENDING


def test_report_contents() -> None:
    wf = wf_with(GOOD)
    gate = evaluate(GateInputs(wf, GOOD[0], {"LONG k -20%": 1.4}, resamples=1_000))
    sessions = [PLAN.first + timedelta(days=i) for i in range(1300)]
    sessions = [d for d in sessions if d.weekday() < 5]
    md, data = build_report(
        ReportInputs(
            wf=wf,
            gate=gate,
            run_meta={"synthetic": True, "data_hash": "ab" * 32},
            scenarios={"stress (gate)": GOOD[0]},
            benchmark=GOOD[1],
            no_index_filter=GOOD[2],
            robustness={"LONG k -20%": 1.4},
            skips=Counter({"orb:LONG:gap": 3}),
            excluded=Counter({"price": 2}),
            sessions=sessions,
        )
    )
    assert "# M3 research report: ORB  (PENDING)" in md
    assert "Synthetic data" in md
    assert "| A3 | Joint bootstrap | PASS" in md
    assert "Expiry day vs other days" in md
    assert "Nifty 500 benchmark" in md
    assert data["meta"]["spec_version"] == "1.0"
    assert data["sides"]["LONG"]["enabled"] is True
    assert data["final_params"]["LONG"] == ORB.defaults.key()
    assert data["trades_sha256"] == trades_hash(gate.verified_oos)
    assert data["block_bootstrap"] is not None
    assert '"status": "PENDING"' in dumps(data)
    assert "Not attached" in md


def test_trades_csv_and_hash_are_order_independent() -> None:
    ts = GOOD[0][:5]
    assert trades_csv(ts) == trades_csv(list(reversed(ts)))
    assert trades_csv(ts).splitlines()[0].startswith("family,side,symbol")
    assert trades_hash(ts) != trades_hash(ts[:4])


def test_monthly_expiry() -> None:
    assert monthly_expiry(2025, 1, set()) == date(2025, 1, 30)  # last Thursday
    assert monthly_expiry(2025, 9, set()) == date(2025, 9, 30)  # last Tuesday from Sep 2025
    assert monthly_expiry(2026, 12, set()) == date(2026, 12, 29)
    holiday = {date(2025, 1, 29)}  # 30 Jan missing from the sessions -> 29 Jan
    assert monthly_expiry(2025, 1, holiday) == date(2025, 1, 29)
