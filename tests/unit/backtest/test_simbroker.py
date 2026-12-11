"""Pessimistic fill rules (spec 8.2)."""

from __future__ import annotations

import pytest

from algot.backtest.simbroker import (
    entry_fill,
    locked,
    marketable_exit_fill,
    stop_fill,
    volume_cap,
)
from algot.domain.types import Side
from algot.risk.costs import Bucket, CostModel

from .helpers import bar

M = CostModel()
A = Bucket.A  # half-spread 0.02%, slippage 0.02%, stop slippage 0.05%


def _entry(side: Side, limit: float, b, since: int = 1, cap: int = 100):  # type: ignore[no-untyped-def]
    return entry_fill(
        side=side,
        limit=limit,
        remaining=50,
        bar=b,
        bars_since_signal=since,
        bucket=A,
        tick=0.05,
        model=M,
        cap=cap,
    )


def test_entry_fills_at_open_plus_costs_inside_limit() -> None:
    f = _entry(Side.LONG, 1001.0, bar(31, 1000.0, 1002.0, 999.0, 1001.0))
    assert f is not None
    assert f.price == pytest.approx(1000.0 + 0.4)  # open + 0.02% + 0.02%
    assert f.qty == 50
    s = _entry(Side.SHORT, 999.0, bar(31, 1000.0, 1001.0, 998.0, 999.0))
    assert s is not None
    assert s.price == pytest.approx(999.6)


def test_entry_outside_limit_needs_a_later_bar_trading_through() -> None:
    # Open 1001, +0.4 costs -> 1001.4 > limit 1001: no open fill.
    b = bar(31, 1001.0, 1002.0, 1000.90, 1001.5)
    assert _entry(Side.LONG, 1001.0, b, since=1) is None  # execution bar: no trade-through
    assert _entry(Side.LONG, 1001.0, b, since=2) is not None  # 1000.90 <= 1001 - tick
    f = _entry(Side.LONG, 1001.0, b, since=2)
    assert f is not None
    assert f.price == 1001.0
    touch = bar(32, 1001.0, 1002.0, 1000.95, 1001.5)  # touches limit - tick exactly
    assert _entry(Side.LONG, 1001.0, touch, since=2) is not None
    no = bar(32, 1001.0, 1002.0, 1001.0, 1001.5)  # only touches the limit
    assert _entry(Side.LONG, 1001.0, no, since=2) is None
    s = bar(32, 998.0, 999.10, 997.0, 998.0)
    assert _entry(Side.SHORT, 999.0, s, since=2) is not None
    assert _entry(Side.SHORT, 999.0, s, since=1) is None


def test_volume_cap() -> None:
    b = bar(31, 1000.0, v=123)
    assert volume_cap(b) == 12
    f = _entry(Side.LONG, 1001.0, b, cap=volume_cap(b))
    assert f is not None
    assert f.qty == 12
    assert _entry(Side.LONG, 1001.0, b, cap=0) is None


def _stop(side: Side, b, trig: float, lim: float, already: bool = False, cap: int = 100):  # type: ignore[no-untyped-def]
    return stop_fill(
        side=side,
        trigger=trig,
        limit=lim,
        already_triggered=already,
        qty=40,
        bar=b,
        bucket=A,
        tick=0.05,
        model=M,
        cap=cap,
    )


def test_stop_long_fills_at_worse_of_trigger_and_open() -> None:
    r = _stop(Side.LONG, bar(40, 1000.0, 1001.0, 989.0, 990.0), 995.0, 990.0)
    assert r.triggered
    assert r.fill is not None
    assert r.fill.price == pytest.approx(995.0 - 995.0 * 0.0007)
    gap = _stop(Side.LONG, bar(40, 993.0, 994.0, 991.0, 992.0), 995.0, 990.0)
    assert gap.fill is not None
    assert gap.fill.price == pytest.approx(993.0 * (1 - 0.0007))
    none = _stop(Side.LONG, bar(40, 1000.0, 1001.0, 995.05, 999.0), 995.0, 990.0)
    assert not none.triggered
    assert none.fill is None


def test_stop_gapping_beyond_its_limit() -> None:
    # Opens below the limit and never trades back up to it: unfilled -> converted.
    r = _stop(Side.LONG, bar(40, 985.0, 989.0, 980.0, 982.0), 995.0, 990.0)
    assert r.triggered
    assert r.gapped
    assert r.fill is None
    # Opens below the limit but trades back to it: fills at the limit.
    back = _stop(Side.LONG, bar(40, 985.0, 991.0, 980.0, 982.0), 995.0, 990.0)
    assert back.fill is not None
    assert back.fill.price == 990.0
    # Trigger fills below the limit after costs, bar reaches the limit: clamp to limit.
    clamp = _stop(Side.LONG, bar(40, 990.2, 990.5, 985.0, 986.0), 995.0, 990.0)
    assert clamp.fill is not None
    assert clamp.fill.price == 990.0
    short = _stop(Side.SHORT, bar(40, 1015.0, 1020.0, 1011.0, 1018.0), 1005.0, 1010.0)
    assert short.gapped
    s_ok = _stop(Side.SHORT, bar(40, 1000.0, 1006.0, 999.0, 1004.0), 1005.0, 1010.0)
    assert s_ok.fill is not None
    assert s_ok.fill.price == pytest.approx(1005.0 * 1.0007)


def test_stop_triggered_but_no_volume_and_already_triggered() -> None:
    r = _stop(Side.LONG, bar(40, 1000.0, 1001.0, 989.0, 990.0), 995.0, 990.0, cap=0)
    assert r.triggered
    assert r.fill is None
    assert not r.gapped
    again = _stop(Side.LONG, bar(41, 992.0, 993.0, 991.0, 992.0), 995.0, 990.0, already=True)
    assert again.fill is not None
    assert again.fill.price == pytest.approx(992.0 * (1 - 0.0007))


def test_marketable_exit_and_locked() -> None:
    b = bar(50, 1000.0, 1001.0, 999.0, 1000.0)
    f = marketable_exit_fill(
        side=Side.LONG, qty=10, bar=b, bucket=A, tick=0.05, model=M, cap=100, stop_costs=False
    )
    assert f is not None
    assert f.price == pytest.approx(999.6)
    g = marketable_exit_fill(
        side=Side.SHORT, qty=10, bar=b, bucket=A, tick=0.05, model=M, cap=5, stop_costs=True
    )
    assert g is not None
    assert g.qty == 5
    assert g.price == pytest.approx(1000.7)
    assert (
        marketable_exit_fill(
            side=Side.LONG, qty=10, bar=b, bucket=A, tick=0.05, model=M, cap=0, stop_costs=False
        )
        is None
    )
    assert locked(bar(50, 900.0, 900.0, 900.0, 900.0), 900.0, 1100.0, 0.05)
    assert locked(bar(50, 1100.0, 1100.0, 1100.0, 1100.0), 900.0, 1100.0, 0.05)
    assert not locked(bar(50, 1000.0, 1000.0, 1000.0, 1000.0), 900.0, 1100.0, 0.05)
    assert not locked(bar(50, 900.0, 901.0, 900.0, 900.0), 900.0, 1100.0, 0.05)
