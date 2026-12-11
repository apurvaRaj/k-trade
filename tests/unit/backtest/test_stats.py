"""Bootstrap, metrics and walk-forward selection (spec 8.3, 10)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest

from algot.backtest.bootstrap import (
    moving_block_bootstrap,
    percentile,
    pigeonhole_bootstrap,
    pigeonhole_expectancy,
)
from algot.backtest.families import ORB, VWAP, parse_params
from algot.backtest.metrics import (
    concentration,
    gap_bucket,
    group_by,
    longest_losing_streak,
    max_drawdown,
    mean_monthly_net,
    monthly_net,
    profit_factor,
    summarise,
    worst_days,
)
from algot.backtest.walkforward import add_months, plan_windows, select

from .helpers import trade

D0 = date(2025, 1, 6)


@pytest.mark.req("A-STATISTICS")
def test_pigeonhole_weights_by_hand() -> None:
    cells = {(0, 0): (10.0, 1), (0, 1): (-4.0, 1), (1, 0): (6.0, 2)}
    # Day 0 drawn twice, day 1 never; both instruments once: (2*10 + 2*-4) / (2 + 2) = 3.
    assert pigeonhole_expectancy(cells, [2, 0], [1, 1]) == pytest.approx(3.0)
    # Each day once, instrument 0 twice: (2*10 + 2*6) / (2*1 + 2*2) = 32/6.
    assert pigeonhole_expectancy(cells, [1, 1], [2, 0]) == pytest.approx(32 / 6)
    assert pigeonhole_expectancy(cells, [0, 2], [0, 2]) is None


@pytest.mark.req("A-STATISTICS")
def test_pigeonhole_bootstrap_is_seeded_and_sane() -> None:
    trades = [(D0 + timedelta(days=i % 7), i % 5, 100.0) for i in range(40)]
    flat = pigeonhole_bootstrap(trades, resamples=1_000, seed=1)
    assert flat.lower == flat.upper == flat.estimate == 100.0
    mixed = [(D0 + timedelta(days=i % 9), i % 6, float(i % 4 - 1) * 50) for i in range(60)]
    a = pigeonhole_bootstrap(mixed, resamples=2_000, seed=7)
    b = pigeonhole_bootstrap(mixed, resamples=2_000, seed=7)
    assert a == b
    assert a.lower < a.estimate < a.upper
    assert a.as_dict()["method"] == "pigeonhole_day_x_instrument"
    with pytest.raises(ValueError, match="at least one"):
        pigeonhole_bootstrap([])


def test_block_bootstrap_and_percentile() -> None:
    days = [(D0 + timedelta(days=i), 10.0) for i in range(20)]
    r = moving_block_bootstrap(days, trades=10, resamples=200, seed=3)
    assert r.lower == pytest.approx(20.0)
    assert r.upper == pytest.approx(20.0)
    assert percentile([1.0, 2.0, 3.0, 4.0], 0.5) == pytest.approx(2.5)
    with pytest.raises(ValueError, match="no values"):
        percentile([], 0.5)
    with pytest.raises(ValueError, match="days and trades"):
        moving_block_bootstrap([], trades=0)


def test_metrics() -> None:
    ts = [
        trade(D0, 1, 100),
        trade(D0, 2, -50),
        trade(D0 + timedelta(1), 1, -30),
        trade(D0 + timedelta(1), 3, 80),
        trade(D0 + timedelta(40), 2, -10),
    ]
    s = summarise(ts)
    assert s.trades == 5
    assert s.net == pytest.approx(90)
    assert s.profit_factor == pytest.approx(180 / 90)
    assert s.max_drawdown == pytest.approx(80)  # 100, 50, 20, 100, 90
    assert profit_factor([5]) == float("inf")
    assert profit_factor([]) == 0.0
    assert max_drawdown([10, -5, -10, 20, -30]) == pytest.approx(30)
    assert concentration(ts) == ("T3", pytest.approx(80 / 90))
    assert concentration([trade(D0, 1, -5)]) == ("T1", 0.0)
    assert concentration([trade(D0, 1, 5), trade(D0, 2, -10)])[1] == float("inf")
    assert concentration([]) == (None, 0.0)
    assert longest_losing_streak(ts) == 2
    assert worst_days(ts, 1) == [(D0 + timedelta(40), -10.0)]
    assert monthly_net(ts) == {"2025-01": 100.0, "2025-02": -10.0}
    assert mean_monthly_net(ts, 2) == pytest.approx(45)
    assert mean_monthly_net(ts, 0) == 0
    assert set(group_by(ts, lambda t: t.token)) == {"1", "2", "3"}
    assert [gap_bucket(g) for g in (0.001, -0.02, 0.05)] == ["<1%", "1-3%", ">=3%"]
    assert summarise([]).expectancy == 0.0


def test_plan_windows() -> None:
    p = plan_windows(date(2023, 1, 1), date(2026, 7, 31))
    assert p.test_months == 3
    assert len(p.windows) == 8
    assert p.can_gate
    w = p.windows[0]
    assert (w.train_start, w.train_end) == (date(2023, 1, 1), date(2023, 12, 31))
    assert (w.test_start, w.test_end) == (date(2024, 1, 1), date(2024, 3, 31))
    assert p.windows[-1].test_end <= p.pre_holdout_end < p.holdout_start
    assert p.holdout_start == date(2026, 2, 1)
    two = plan_windows(date(2023, 1, 1), date(2025, 12, 31))
    assert two.test_months == 2
    assert len(two.windows) >= 8
    assert two.can_gate
    short = plan_windows(date(2023, 1, 1), date(2025, 9, 30))
    assert not short.can_gate
    assert "cannot gate" in short.note
    assert add_months(date(2024, 1, 31), 1) == date(2024, 2, 29)


def test_selection_prefers_plateaus_and_defaults() -> None:
    d = ORB.defaults
    k3 = replace(d, k=3.0)
    far = replace(d, n=30, k=3.0)
    thin = replace(d, n=5)

    def many(pnl: float, n: int = 60) -> list:  # type: ignore[type-arg]
        return [trade(D0, i, pnl) for i in range(n)]

    combos = [d, k3, far, thin]
    by = {d.key(): many(10), k3.key(): many(30), far.key(): many(-50), thin.key(): many(99, 59)}
    sel = select(ORB, by, combos)
    # k3 smoothed = mean(30, 10 (k=2), -50 (n=30)) < default's mean(10, 30)
    assert sel.params == d
    assert sel.eligible == 3
    assert sel.smoothed == pytest.approx(20)
    tie = {c.key(): many(10) for c in combos}
    assert select(ORB, tie, combos).params == d
    none = select(ORB, {c.key(): many(10, 10) for c in combos}, combos)
    assert none.params is None
    assert none.eligible == 0


def test_families() -> None:
    assert len(ORB.combos()) == 54
    assert len(VWAP.combos()) == 54
    assert len({c.key() for c in ORB.combos()}) == 54
    assert ORB.grid_position(ORB.defaults) == (1, 1, 1, 0)
    assert ORB.grid_position(replace(ORB.defaults, n=12)) is None
    labels = [lbl for lbl, _ in ORB.robustness_variants(ORB.defaults)]
    assert labels == [
        "n -20% (15->12)",
        "n +20% (15->18)",
        "k -20% (2.0->1.6)",
        "k +20% (2.0->2.4)",
    ]
    vv = dict(VWAP.robustness_variants(VWAP.defaults))
    assert vv["m +20% (25->30)"].m == 30
    p = parse_params(ORB, "n=5,k=1.5,stop=atr,target=2R,index_filter=false")
    assert (p.n, p.k, p.stop, p.target, p.index_filter) == (5, 1.5, "atr", "2R", False)
    assert parse_params(VWAP, "") == VWAP.defaults
    assert len(ORB.neighbours(ORB.defaults)) == 4  # n and k, both directions
