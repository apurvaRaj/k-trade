"""Spec v1.4 ORB-T: trend, relative strength, cost-floor pre-filter, quick-failure and trail."""

from __future__ import annotations

from dataclasses import replace

import pytest

from algot.backtest.families import FAMILIES, ORB, ORB_T, parse_params
from algot.backtest.runner import ExitReason
from algot.backtest.universe import trend_averages
from algot.domain.types import DailyBar, ExitPlan, Side
from algot.strategy.base import InstrumentDay
from algot.strategy.orb import OrbParams, OrbStrategy
from algot.strategy.v14 import (
    EXIT_PLANS,
    FAIL_BARS,
    OrbTParams,
    OrbTStrategy,
    tradable_atr,
    trend_ok,
)

from .helpers import DAY, bar, ctx, flat_day, ts
from .test_orb import _or_bars, drive, long_day
from .test_runner import prop, run_day


def tctx(
    token: int = 1,
    *,
    sma: float | None = 950.0,
    lag: float | None = 900.0,
    floor: float | None = 0.0066,
    atr: float = 30.0,
) -> InstrumentDay:
    return replace(ctx(token, atr=atr), sma50=sma, sma50_lag10=lag, cost_floor_pct=floor)


def test_trend_averages_need_60_sessions() -> None:
    daily = [DailyBar(DAY, c, c, c, c, 1) for c in range(1, 61)]
    now, before = trend_averages(daily)
    assert now == pytest.approx(sum(range(11, 61)) / 50)
    assert before == pytest.approx(sum(range(1, 51)) / 50)
    assert trend_averages(daily[1:]) == (None, None)


def test_trend_rule_both_sides_and_fail_closed() -> None:
    up = tctx()  # prev close 1000 > sma 950 > lag 900
    assert trend_ok(up, Side.LONG) is True
    assert trend_ok(up, Side.SHORT) is False
    down = tctx(sma=1050.0, lag=1100.0)
    assert trend_ok(down, Side.SHORT) is True
    assert trend_ok(down, Side.LONG) is False
    flat_slope = tctx(sma=950.0, lag=960.0)  # above the average but the average is falling
    assert trend_ok(flat_slope, Side.LONG) is False
    assert trend_ok(tctx(sma=None), Side.LONG) is None


def test_cost_floor_prefilter() -> None:
    # 0.6 x ATR% must reach the cost-floor stop distance.
    assert tradable_atr(tctx(atr=11.1, floor=0.0066)) is True  # 0.6 x 1.11% = 0.666%
    assert tradable_atr(tctx(atr=10.0, floor=0.0066)) is False
    assert tradable_atr(tctx(floor=None)) is None
    s = OrbTStrategy(Side.LONG, OrbTParams())
    assert drive(s, {1: tctx(atr=10.0)}, {1: long_day()}) == []
    assert s.skips["atr_below_cost_floor"] == 1
    # ORB itself is unchanged by the hook.
    assert len(drive(OrbStrategy(Side.LONG, OrbParams()), {1: tctx(atr=10.0)}, {1: long_day()}))


def test_long_signal_has_no_target_and_carries_the_exit_plan() -> None:
    for exit_rule in ("time", "fail", "trail"):
        p = drive(OrbTStrategy(Side.LONG, OrbTParams(exit=exit_rule)), {1: tctx()}, {1: long_day()})
        assert len(p) == 1
        assert p[0].family == "orb_t"
        assert p[0].target is None
        assert p[0].exit_plan == EXIT_PLANS[exit_rule]
        assert p[0].features["params"].endswith(f"exit={exit_rule}")
        assert p[0].features["rel_strength"] > 0


def test_trend_and_relative_strength_block_signals() -> None:
    s = OrbTStrategy(Side.LONG, OrbTParams())
    assert drive(s, {1: tctx(sma=1050.0, lag=1100.0)}, {1: long_day()}) == []
    assert s.skips["trend"] == 1
    m = OrbTStrategy(Side.LONG, OrbTParams())
    assert drive(m, {1: tctx(sma=None)}, {1: long_day()}) == []
    assert m.skips["trend_missing"] == 1
    # A stock that opens far above its range low and breaks out by less than the index rises
    # fails relative strength: open 1000, breakout close ~1000.6, index +0.09% by then.
    weak = [bar(i, 1000.0, 1000.5, 999.0, 1000.0) for i in range(14)]
    weak.append(bar(14, 1000.0, 1000.5, 999.0, 1000.05))  # range 999 to 1000.5, closes up
    for i in range(15, 200):
        weak.append(bar(i, 1000.0, c=1000.6 if i == 20 else 1000.0))
    r = OrbTStrategy(Side.LONG, OrbTParams())
    out = drive(r, {1: tctx()}, {1: weak}, until=60)
    assert out == []
    assert r.skips["relative_strength"] == 1


def test_short_mirror() -> None:
    bars = _or_bars(1000.0, -0.5, 15)
    lo = min(b.low for b in bars)
    for i in range(15, 200):
        bars.append(bar(i, lo + 1, c=lo - 2 if i == 18 else lo + 1))
    down = tctx(sma=1050.0, lag=1100.0)
    p = drive(OrbTStrategy(Side.SHORT, OrbTParams()), {1: down}, {1: bars}, index_up=False)
    assert len(p) == 1
    assert p[0].side is Side.SHORT
    assert p[0].features["rel_strength"] < 0


def test_quick_failure_exit() -> None:
    plan = ExitPlan(fail_bars=FAIL_BARS, fail_r=0.5)
    bars = flat_day(1000.0)  # never moves: no close reaches +0.5R (1005)
    r = run_day({1: bars}, {30: [replace(prop(), exit_plan=plan)]})
    t = r.trades[0]
    assert t.exit_reason is ExitReason.FAIL
    # entry fills on bar 31; the check fires on the close of bar 61, the exit is bar 62
    assert t.exit_ts == ts(DAY, 31 + FAIL_BARS + 1)
    moved = flat_day(1000.0)
    moved[40] = bar(40, 1000.0, 1006.0, 1000.0, 1005.5)  # reached +0.55R in time
    for i in range(41, len(moved)):
        moved[i] = bar(i, 1002.0)
    r2 = run_day({1: moved}, {30: [replace(prop(), exit_plan=plan)]})
    assert r2.trades[0].exit_reason is ExitReason.TIME


def test_trailing_exit_only_after_start_and_by_close() -> None:
    plan = ExitPlan(trail_start_r=1.0, trail_r=1.0)
    bars = flat_day(1000.0)
    for i, c in ((40, 1012.0), (41, 1025.0), (42, 1018.0), (43, 1014.0)):
        bars[i] = bar(i, c)
    for i in range(44, len(bars)):
        bars[i] = bar(i, 1014.0)
    r = run_day({1: bars}, {30: [replace(prop(), exit_plan=plan)]})
    t = r.trades[0]
    assert t.exit_reason is ExitReason.TRAIL
    assert t.exit_ts == ts(DAY, 44)  # best close 1025, close 1014 is 1.1R back -> next bar
    never = flat_day(1000.0)
    never[40] = bar(40, 1009.0)  # +0.9R: the trail never starts
    for i in range(41, len(never)):
        never[i] = bar(i, 1000.0)
    r2 = run_day({1: never}, {30: [replace(prop(), exit_plan=plan)]})
    assert r2.trades[0].exit_reason is ExitReason.TIME


def test_short_trailing_exit() -> None:
    plan = ExitPlan(trail_start_r=1.0, trail_r=1.0)
    bars = flat_day(1000.0)
    for i, c in ((40, 985.0), (41, 975.0), (42, 986.0)):
        bars[i] = bar(i, c)
    for i in range(43, len(bars)):
        bars[i] = bar(i, 986.0)
    short = replace(prop(side=Side.SHORT, stop=1010.0), exit_plan=plan)
    r = run_day({1: bars}, {30: [short]}, side=Side.SHORT)
    assert r.trades[0].exit_reason is ExitReason.TRAIL
    assert r.trades[0].exit_ts == ts(DAY, 43)


def test_family_grid_holdout_and_params() -> None:
    assert FAMILIES["orb_t"] is ORB_T
    assert len(ORB_T.combos()) == 27  # k fixed at 2.0 (spec v1.4 s3.6)
    assert ORB_T.holdout_name == "orb"
    assert ORB.holdout_name == "orb"
    assert ORB_T.a10_applies is False
    p = parse_params(ORB_T, "n=30,k=2,stop=or_opposite,exit=trail")
    assert p == OrbTParams(n=30, k=2.0, stop="or_opposite", exit="trail")
    assert ORB_T.neighbours(OrbTParams()) == [OrbTParams(n=5), OrbTParams(n=30)]
    # A6 still moves k 20% either way although k is fixed in the grid
    tags = {t for t, _ in ORB_T.robustness_variants(OrbTParams())}
    variants = dict(ORB_T.robustness_variants(OrbTParams()))
    assert len(tags) == 4
    assert {v.k for v in variants.values()} >= {1.6, 2.4}


def test_fail_exit_boundary_on_the_30th_bar() -> None:
    """Reaching +0.5R on the close of the 30th bar after the fill counts: no quick-failure."""
    plan = ExitPlan(fail_bars=FAIL_BARS, fail_r=0.5)
    bars = flat_day(1000.0)
    bars[31 + FAIL_BARS] = bar(31 + FAIL_BARS, 1000.0, 1005.5, 1000.0, 1005.0)
    for i in range(32 + FAIL_BARS, len(bars)):
        bars[i] = bar(i, 1002.0)
    r = run_day({1: bars}, {30: [replace(prop(), exit_plan=plan)]})
    assert r.trades[0].exit_reason is ExitReason.TIME


def test_f0t_holdout_scale_and_reference() -> None:
    """F0-T: the walk-forward count is scaled for the holdout; plain ORB is never judged."""
    from datetime import date

    from algot.backtest.precheck import CONFIGS, Cell, holdout_scale, summarise_precheck
    from algot.backtest.walkforward import plan_windows

    plan = plan_windows(date(2024, 2, 12), date(2026, 12, 11))
    f = holdout_scale(plan)
    assert 1.3 < f < 1.45  # 16 months of tests plus a 6-month holdout
    assert len(CONFIGS["orb_t"]) == 9
    assert isinstance(CONFIGS["orb_t"]["n=5,atr"](Side.LONG), OrbTStrategy)
    cells = {
        ("orb_t", Side.LONG.value, "n=5,atr", "A"): Cell(50, 40, 120),
        ("orb_t", Side.SHORT.value, "n=5,atr", "A"): Cell(50, 40, 100),
        ("orb", Side.LONG.value, "n=5,atr", "A"): Cell(10, 5, 1),
    }
    s = summarise_precheck(cells, {"orb_t": 1.375, "orb": 1.375})
    assert s["orb_t"]["walk_forward_count"] == 220  # type: ignore[index]
    assert s["orb_t"]["projected_oos_trades"] == 302  # type: ignore[index]
    # plain ORB counted 1 (< 236 real), so the ratio caps at 1 and the verdict stands
    assert s["orb_t"]["realisation_ratio"] == 1.0  # type: ignore[index]
    assert not s["orb_t"]["dropped"]  # type: ignore[index]
    cells[("orb", Side.LONG.value, "n=5,atr", "A")] = Cell(800, 600, 472)
    s2 = summarise_precheck(cells, {"orb_t": 1.375, "orb": 1.375})
    assert s2["orb_t"]["realisation_ratio"] == 0.5  # type: ignore[index]
    assert s2["orb_t"]["calibrated_projection"] == 151  # type: ignore[index]
    assert s2["orb_t"]["dropped"]  # type: ignore[index]
    assert s["orb"]["reference_only"]  # type: ignore[index]
    assert not s["orb_t"]["reference_only"]  # type: ignore[index]
