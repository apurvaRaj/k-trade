"""ORB rules (spec section 4)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import time

import pytest

from algot.domain.types import Bar, EntryProposal, Side
from algot.strategy.base import InstrumentDay
from algot.strategy.orb import OrbParams, OrbStrategy

from .helpers import DAY, bar, ctx, ts


def _or_bars(token_start: float, step: float, n: int, v: int = 3_000) -> list[Bar]:
    out, p = [], token_start
    for i in range(n):
        out.append(bar(i, p, p + 1, p - 1, p + step, v))
        p += step
    return out


def drive(
    strat: OrbStrategy,
    instruments: Mapping[int, InstrumentDay],
    day_bars: Mapping[int, list[Bar]],
    index_up: bool = True,
    until: int = 120,
) -> list[EntryProposal]:
    strat.start_day(DAY, instruments)
    by_idx: dict[int, dict[int, Bar]] = {}
    for tok, bars in day_bars.items():
        for b in bars:
            by_idx.setdefault(int((b.ts - ts(DAY, 0)).total_seconds() // 60), {})[tok] = b
    out: list[EntryProposal] = []
    for i in range(until):
        lvl = 24_000 + (i + 1) * (1 if index_up else -1)
        ib = bar(i, 24_000 if i == 0 else lvl, c=lvl, v=0)
        out += strat.on_bar_close(ts(DAY, i), by_idx.get(i, {}), ib)
    return out


def long_day(n: int = 15, break_at: int = 20, v: int = 3_000) -> list[Bar]:
    bars = _or_bars(1000.0, 0.5, n, v)  # OR: high 1007.5? computed below
    hi = max(b.high for b in bars)
    for i in range(n, 200):
        c = hi + 2 if i == break_at else hi - 1
        bars.append(bar(i, hi - 1, c=c, v=v))
    return bars


def test_long_breakout_or_mid() -> None:
    c = ctx(1)
    p = drive(OrbStrategy(Side.LONG, OrbParams()), {1: c}, {1: long_day()})
    assert len(p) == 1
    e = p[0]
    or_bars = long_day()[:15]
    hi, lo = max(b.high for b in or_bars), min(b.low for b in or_bars)
    assert e.signal_ts == ts(DAY, 20)
    assert e.ref_price == hi + 2
    assert e.limit_price == pytest.approx(round((hi + 2) * 1.001 / 0.05 + 0.4999) * 0.05)
    mid = (hi + lo) / 2  # 1003.0 is on tick
    assert e.stop_trigger == pytest.approx(mid - 0.05)
    assert e.stop_limit < e.stop_trigger
    assert e.stop_limit == pytest.approx(e.stop_trigger * (1 - 0.005), abs=0.05)
    assert e.target is None
    assert e.time_exit == time(15, 0)
    assert e.priority == pytest.approx(3.0)  # 15 x 3,000 / 15,000


def test_index_filter_rvol_and_first_break_only() -> None:
    c = ctx(1)
    s = OrbStrategy(Side.LONG, OrbParams())
    assert drive(s, {1: c}, {1: long_day()}, index_up=False) == []
    assert s.skips["index_direction"] == 1
    diag = OrbStrategy(Side.LONG, OrbParams(index_filter=False))
    assert len(drive(diag, {1: c}, {1: long_day()}, index_up=False)) == 1
    low_rvol = OrbStrategy(Side.LONG, OrbParams(k=3.5))
    assert drive(low_rvol, {1: c}, {1: long_day()}) == []
    no_base = OrbStrategy(Side.LONG, OrbParams())
    assert drive(no_base, {1: ctx(1, baseline=[0.0] * 375)}, {1: long_day()}) == []
    assert no_base.skips["no_rvol"] == 1


def test_stop_types_and_target() -> None:
    c = ctx(1, atr=40.0)
    bars = long_day()
    or_bars = bars[:15]
    hi, lo = max(b.high for b in or_bars), min(b.low for b in or_bars)
    opp = drive(
        OrbStrategy(Side.LONG, OrbParams(stop="or_opposite", target="2R")), {1: c}, {1: bars}
    )[0]
    assert opp.stop_trigger == pytest.approx(lo - 0.05)
    assert opp.target == pytest.approx(opp.ref_price + 2 * (opp.ref_price - opp.stop_trigger))
    atr = drive(OrbStrategy(Side.LONG, OrbParams(stop="atr")), {1: c}, {1: bars})[0]
    assert atr.stop_trigger == pytest.approx(hi + 2 - 10.0)


def test_short_mirror_and_eligibility() -> None:
    bars = _or_bars(1000.0, -0.5, 15)
    lo = min(b.low for b in bars)
    for i in range(15, 200):
        bars.append(bar(i, lo + 1, c=lo - 2 if i == 18 else lo + 1))
    p = drive(OrbStrategy(Side.SHORT, OrbParams()), {1: ctx(1)}, {1: bars}, index_up=False)
    assert len(p) == 1
    e = p[0]
    assert e.side is Side.SHORT
    assert e.time_exit == time(14, 50)
    assert e.stop_trigger > e.ref_price
    assert e.stop_limit > e.stop_trigger
    assert e.limit_price < e.ref_price
    s = OrbStrategy(Side.SHORT, OrbParams())
    assert drive(s, {1: ctx(1, short_eligible=False)}, {1: bars}, index_up=False) == []
    assert s.skips["short_ineligible"] == 1
    # The long strategy ignores a falling opening range.
    assert drive(OrbStrategy(Side.LONG, OrbParams()), {1: ctx(1)}, {1: bars}) == []


def test_latest_signal_1100_and_n5() -> None:
    late = drive(
        OrbStrategy(Side.LONG, OrbParams()), {1: ctx(1)}, {1: long_day(break_at=105)}, until=200
    )
    assert late == []  # bar 10:59 closes at 11:00 -> idx 104 is the last
    ok = drive(
        OrbStrategy(Side.LONG, OrbParams()), {1: ctx(1)}, {1: long_day(break_at=104)}, until=200
    )
    assert len(ok) == 1
    five = drive(
        OrbStrategy(Side.LONG, OrbParams(n=5)), {1: ctx(1)}, {1: long_day(n=5, break_at=5)}
    )
    assert len(five) == 1
    assert five[0].signal_ts == ts(DAY, 5)


def test_skips_gap_flat_incomplete_band() -> None:
    s = OrbStrategy(Side.LONG, OrbParams())
    gap_ctx = ctx(1, prev_close=900.0)  # open 1000 is an 11% gap
    flat = [bar(i, 1000.0, 1001.0, 999.0, 1000.0, 3_000) for i in range(200)]
    missing = long_day()
    del missing[3]
    flagged = long_day()
    flagged[2] = bar(2, 1001.0, v=3_000, flags=1)
    drive(
        s,
        {1: gap_ctx, 2: ctx(2), 3: ctx(3), 4: ctx(4)},
        {1: long_day(), 2: flat, 3: missing, 4: flagged},
    )
    assert s.skips["gap"] == 1
    assert s.skips["or_flat"] == 1
    assert s.skips["or_incomplete"] == 2
    band = OrbStrategy(Side.LONG, OrbParams())
    assert drive(band, {1: ctx(1, band=(800.0, 1020.0))}, {1: long_day()}) == []
    assert band.skips["band_distance"] == 1


def test_top_20_by_rvol_across_sides() -> None:
    inst, bars = {}, {}
    for t in range(1, 26):
        inst[t] = ctx(t)
        bars[t] = long_day(v=2_000 + 100 * t)  # rvol grows with token
    p = drive(OrbStrategy(Side.LONG, OrbParams(k=1.5)), inst, bars)
    assert sorted(x.token for x in p) == list(range(6, 26))
    assert [x.token for x in p] == list(range(25, 5, -1))  # higher RVOL first


def test_describe_explains_each_instrument() -> None:
    s = OrbStrategy(Side.LONG, OrbParams())
    assert len(drive(s, {1: ctx(1)}, {1: long_day()})) == 1
    assert s.describe(1) == "proposed"
    assert s.describe(99) == "not_in_universe"
    quiet = OrbStrategy(Side.LONG, OrbParams(k=3.5))
    drive(quiet, {1: ctx(1)}, {1: long_day()})
    assert quiet.describe(1) == "rvol_below_k"
    no_break = OrbStrategy(Side.LONG, OrbParams())
    drive(no_break, {1: ctx(1)}, {1: long_day(break_at=150)}, until=200)
    assert no_break.describe(1) == "no_breakout"
    blocked = OrbStrategy(Side.LONG, OrbParams())
    drive(blocked, {1: ctx(1)}, {1: long_day()}, index_up=False)
    assert blocked.describe(1) == "index_direction"
    falling = _or_bars(1000.0, -0.5, 15)
    other = OrbStrategy(Side.LONG, OrbParams())
    drive(other, {1: ctx(1)}, {1: falling})
    assert other.describe(1) == "other_direction"
    late = OrbStrategy(Side.LONG, OrbParams())
    late.start_day(DAY, {1: ctx(1)})
    assert late.describe(1) == "no_opening_range"


def test_describe_outside_top_n() -> None:
    instruments = {t: ctx(t) for t in range(1, 23)}
    day_bars = {t: long_day(v=3_000 + 100 * t) for t in instruments}
    s = OrbStrategy(Side.LONG, OrbParams())
    drive(s, instruments, day_bars)
    reasons = {s.describe(t) for t in instruments}
    assert "outside_top_n" in reasons
    assert s.describe(1) == "outside_top_n"  # lowest RVOL of 22
