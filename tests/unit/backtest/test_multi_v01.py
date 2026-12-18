"""Gap-and-go and previous-day breakout (multi-strategy spec v0.1, section 9)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from algot.domain.types import Bar, EntryProposal, Side
from algot.strategy.base import InstrumentDay
from algot.strategy.multi_v01 import GapAndGoStrategy, PreviousDayBreakoutStrategy

from .helpers import DAY, bar, ctx, ts

BASE20 = [1_000.0 * (i + 1) for i in range(375)]


def inst(**kw: object) -> InstrumentDay:
    base = ctx(1, prev_close=1000.0)
    return replace(base, prev_high=1010.0, prev_low=990.0, vol_baseline_20=BASE20, **kw)


def drive(
    strat: GapAndGoStrategy | PreviousDayBreakoutStrategy,
    instruments: Mapping[int, InstrumentDay],
    bars: list[Bar],
    until: int = 200,
) -> list[EntryProposal]:
    strat.start_day(DAY, instruments)
    by_idx = {int((b.ts - ts(DAY, 0)).total_seconds() // 60): b for b in bars}
    out: list[EntryProposal] = []
    for i in range(until):
        got = {1: by_idx[i]} if i in by_idx else {}
        out += strat.on_bar_close(ts(DAY, i), got, None)
    return out


def gap_day(open_: float, break_at: int, v: int = 2_000, brk: float = 3.0) -> list[Bar]:
    bars = [bar(i, open_, open_ + 1, open_ - 1, open_, v) for i in range(15)]
    hi, lo = open_ + 1, open_ - 1
    for i in range(15, 200):
        c = (hi + brk) if i == break_at else (lo + 1 if brk > 0 else hi - 1)
        bars.append(bar(i, open_, c=c, v=1_000))
    return bars


def test_gap_and_go_long() -> None:
    p = drive(GapAndGoStrategy(Side.LONG), {1: inst()}, gap_day(1020.0, 20))
    assert len(p) == 1
    e = p[0]
    assert e.family == "gap_go_v01"
    assert e.side is Side.LONG
    assert e.stop_trigger < 1019.0  # one tick under the range low (1019)
    assert e.time_exit.hour == 15
    assert e.target is None


def test_gap_too_big_or_small_or_wrong_direction() -> None:
    s = GapAndGoStrategy(Side.LONG)
    assert drive(s, {1: inst()}, gap_day(1045.0, 20)) == []  # 4.5% gap
    assert drive(s, {1: inst()}, gap_day(1005.0, 20)) == []  # 0.5% gap
    assert drive(s, {1: inst()}, gap_day(980.0, 20)) == []  # gap down is a short


def test_gap_and_go_needs_volume_and_window() -> None:
    assert drive(GapAndGoStrategy(Side.LONG), {1: inst()}, gap_day(1020.0, 20, v=1_000)) == []
    assert (
        drive(GapAndGoStrategy(Side.LONG), {1: inst()}, gap_day(1020.0, 150)) == []
    )  # after 10:30


def test_gap_and_go_short() -> None:
    bars = [bar(i, 980.0, 981.0, 979.0, 980.0, 2_000) for i in range(15)]
    bars += [bar(i, 980.0, c=978.0 if i == 20 else 980.0, v=1_000) for i in range(15, 200)]
    p = drive(GapAndGoStrategy(Side.SHORT), {1: inst()}, bars)
    assert len(p) == 1
    assert p[0].stop_trigger > 981.0


def day_inside(break_at: int, level_up: bool = True, v: int = 1_500) -> list[Bar]:
    px = 1000.0
    out = []
    for i in range(200):
        c = 1012.0 if (i == break_at and level_up) else (988.0 if i == break_at else px)
        out.append(bar(i, px, c=c, v=v))
    return out


def test_pdb_long_stop_is_further_of_one_percent_or_back_inside() -> None:
    p = drive(PreviousDayBreakoutStrategy(Side.LONG), {1: inst()}, day_inside(30))
    assert len(p) == 1
    e = p[0]
    assert abs(e.stop_trigger - 1012.0 * 0.99) < 0.1  # 1.0% below entry beats 0.25% inside


def test_pdb_short_and_filters() -> None:
    p = drive(PreviousDayBreakoutStrategy(Side.SHORT), {1: inst()}, day_inside(30, False))
    assert len(p) == 1
    assert p[0].stop_trigger > 988.0
    assert drive(PreviousDayBreakoutStrategy(Side.LONG), {1: inst()}, day_inside(30, v=100)) == []
    assert (
        drive(PreviousDayBreakoutStrategy(Side.LONG), {1: inst()}, day_inside(5)) == []
    )  # before 09:30
    assert (
        drive(PreviousDayBreakoutStrategy(Side.LONG), {1: inst()}, day_inside(190)) == []
    )  # after 11:30


def test_pdb_first_break_only() -> None:
    bars = day_inside(30)
    bars[31] = bar(31, 1000.0, c=1013.0, v=1_500)
    assert len(drive(PreviousDayBreakoutStrategy(Side.LONG), {1: inst()}, bars)) == 1
