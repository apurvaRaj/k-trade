"""Charge model, buckets, scenarios, sizing and daily limits (spec sections 6 and 7)."""

from __future__ import annotations

import pytest

from algot.domain.ticks import round_to_tick, to_paise
from algot.risk.costs import (
    BASE,
    DOUBLE,
    SHORT_SQUEEZE,
    STRESS,
    ZERODHA_EQ_INTRADAY_2026_12,
    Bucket,
    CostModel,
    bucket_for,
    round_trip_estimate_pct,
)
from algot.risk.limits import DailyLimits, DayRiskState
from algot.risk.sizing import SizingLimits, size_entry

S = ZERODHA_EQ_INTRADAY_2026_12


def test_worked_example_matches_spec() -> None:
    # Spec 6.1: Rs 33,000 bought and sold at the same price costs Rs 35.07 (0.106%).
    total = S.order_charges(33_000, buy=True) + S.order_charges(33_000, buy=False)
    assert total == pytest.approx(35.07, abs=0.01)
    assert S.order_charges(33_000, buy=False) - S.order_charges(33_000, buy=True) == (
        pytest.approx(8.25 - 0.99, abs=0.001)
    )


def test_brokerage_cap_above_66667() -> None:
    small = S.order_charges(60_000, buy=True)
    big = S.order_charges(100_000, buy=True)
    # Brokerage stops growing at Rs 20; the rest is linear.
    assert big - small < 0.0003 * 40_000
    assert S.order_charges(0, buy=True) == 0
    assert S.auto_square_off_charge() == pytest.approx(59.0)


@pytest.mark.parametrize(
    ("bucket", "marketable", "stop"),
    [(Bucket.A, 0.19, 0.22), (Bucket.B, 0.27, 0.33), (Bucket.C, 0.39, 0.52)],
)
def test_typical_round_trips(bucket: Bucket, marketable: float, stop: float) -> None:
    m = CostModel()
    charges = (S.order_charges(33_000, buy=True) + S.order_charges(33_000, buy=False)) / 33_000
    p = 1_000.0
    mk = charges + 2 * m.marketable_cost(bucket, p, 0.05) / p
    st = (
        charges
        + (m.marketable_cost(bucket, p, 0.05) + m.stop_cost(bucket, p, 0.05, short=False)) / p
    )
    assert mk * 100 == pytest.approx(marketable, abs=0.006)
    assert st * 100 == pytest.approx(stop, abs=0.006)
    assert round_trip_estimate_pct(bucket, p, 0.05, 33_000) == pytest.approx(st)


def test_half_spread_never_below_half_tick() -> None:
    m = CostModel()
    assert m.half_spread(Bucket.A, 100.0, 0.10) == pytest.approx(0.05)
    assert m.half_spread(Bucket.A, 5_000.0, 0.05) == pytest.approx(1.0)


def test_scenarios() -> None:
    p, t = 1_000.0, 0.05
    base = CostModel(scenario=BASE)
    stress = CostModel(scenario=STRESS)
    assert stress.half_spread(Bucket.B, p, t) == pytest.approx(2 * base.half_spread(Bucket.B, p, t))
    assert stress.marketable_cost(Bucket.B, p, t) == pytest.approx(0.8 + 0.6)
    assert stress.stop_cost(Bucket.B, p, t, short=False) == pytest.approx(0.8 + 1.5)
    sq = CostModel(scenario=SHORT_SQUEEZE)
    assert sq.stop_cost(Bucket.B, p, t, short=True) == pytest.approx(0.4 + 2.0)
    assert sq.stop_cost(Bucket.B, p, t, short=False) == pytest.approx(0.4 + 1.0)
    assert CostModel(scenario=DOUBLE).charges(10_000, buy=True) == pytest.approx(
        2 * base.charges(10_000, buy=True)
    )


def test_buckets() -> None:
    cr = 10_000_000
    assert bucket_for(500 * cr) is Bucket.A
    assert bucket_for(499 * cr) is Bucket.B
    assert bucket_for(100 * cr) is Bucket.B
    assert bucket_for(25 * cr) is Bucket.C
    assert bucket_for(24.9 * cr) is None


def test_ticks() -> None:
    assert to_paise(101.35) == 10135
    assert round_to_tick(101.36, 5, up=True) == pytest.approx(101.40)
    assert round_to_tick(101.36, 5, up=False) == pytest.approx(101.35)
    assert round_to_tick(101.35, 5, up=True) == pytest.approx(101.35)  # already on tick
    assert round_to_tick(0.1 + 0.2, 10, up=False) == pytest.approx(0.30)  # float noise
    with pytest.raises(ValueError, match="tick"):
        round_to_tick(1.0, 0, up=True)


def test_sizing_formula_and_filters() -> None:
    lim = SizingLimits()
    # R = 10 on a Rs 1,000 stock, bucket A: rt ~0.216% -> cost/share ~2.16.
    s = size_entry(ref_price=1000, stop=990, atr=30, bucket=Bucket.A, tick=0.05, limits=lim)
    assert s.approved
    assert s.qty == int(min(500 / (10 + s.rt_cost_pct * 1000), 33_000 / 1000))
    assert s.qty == 33  # notional cap binds
    wide = size_entry(ref_price=1000, stop=983, atr=30, bucket=Bucket.A, tick=0.05, limits=lim)
    assert wide.qty == int(500 / (17 + wide.rt_cost_pct * 1000))  # risk binds
    floor = size_entry(ref_price=1000, stop=995, atr=30, bucket=Bucket.A, tick=0.05, limits=lim)
    assert floor.reason == "cost_floor"  # 5 < 3 x 2.16
    cap = size_entry(ref_price=1000, stop=980, atr=30, bucket=Bucket.A, tick=0.05, limits=lim)
    assert cap.reason == "width_cap"  # 20 > 0.6 x 30
    zero = size_entry(ref_price=1000, stop=1000, atr=30, bucket=Bucket.A, tick=0.05, limits=lim)
    assert zero.reason == "zero_risk"
    tiny = size_entry(
        ref_price=1000,
        stop=990,
        atr=30,
        bucket=Bucket.A,
        tick=0.05,
        limits=SizingLimits(risk_per_trade=5.0),
    )
    assert tiny.reason == "qty_zero"


def test_daily_limits() -> None:
    st = DayRiskState(DailyLimits())
    assert st.entry_block_reason(30_000) is None
    st.slots_used = 3
    assert st.entry_block_reason(30_000) == "max_positions"
    st.slots_used = 0
    st.orders_placed = 40
    assert st.entry_block_reason(30_000) == "max_orders"
    st.orders_placed = 0
    st.gross_exposure = 80_000
    assert st.entry_block_reason(30_000) == "gross_exposure"
    st.gross_exposure = 0
    st.realised, st.open_mtm, st.est_exit_costs = -1_000, -450, 60
    assert st.entry_block_reason(1) == "daily_loss_cap"  # -1,510 incl. exit costs
    st2 = DayRiskState(DailyLimits())
    for pnl in (-1, 5, -1, -1):
        st2.on_trade_closed(pnl)
    assert st2.entry_block_reason(1) is None  # a win reset the streak
    st2.on_trade_closed(-1)
    assert st2.entry_block_reason(1) == "consecutive_losses"
