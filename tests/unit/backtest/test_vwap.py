"""VWAP pullback state machine (spec section 5)."""

from __future__ import annotations

from datetime import time

import pytest

from algot.domain.ticks import round_to_tick
from algot.domain.types import Bar, EntryProposal, Side
from algot.strategy.vwap_pullback import VwapParams, VwapPullbackStrategy

from .helpers import DAY, bar, ctx, ts


class Day:
    """Builds bars one at a time and tracks session VWAP like the strategy does."""

    def __init__(self) -> None:
        self.bars: list[Bar] = []
        self.pv = self.v = 0.0

    def add(self, o: float, h: float, lo: float, c: float, v: int = 3_000) -> Bar:
        b = bar(len(self.bars), o, h, lo, c, v)
        self.bars.append(b)
        self.pv += (h + lo + c) / 3 * v
        self.v += v
        return b

    @property
    def vwap(self) -> float:
        return self.pv / self.v

    def vwap_after(self, h: float, lo: float, c: float, v: int = 3_000) -> float:
        return (self.pv + (h + lo + c) / 3 * v) / (self.v + v)


def trend(d: Day, n: int, sign: int = 1) -> None:
    p = 1000.0
    for _ in range(n):
        c = p + 0.5 * sign
        d.add(p, max(p, c) + 0.2, min(p, c) - 0.2, c)
        p = c


def run(  # type: ignore[type-arg]
    d: Day,
    side: Side = Side.LONG,
    params: VwapParams | None = None,
    *,
    index_up: bool = True,
    c_kwargs: dict | None = None,
) -> tuple[list[EntryProposal], VwapPullbackStrategy]:
    s = VwapPullbackStrategy(side, params or VwapParams())
    s.start_day(DAY, {1: ctx(1, **(c_kwargs or {}))})
    out: list[EntryProposal] = []
    for b in d.bars:
        i = int((b.ts - ts(DAY, 0)).total_seconds() // 60)
        lvl = 24_000 + (i + 1) * (1 if index_up else -1)
        ib = bar(i, 24_000 if i == 0 else lvl, c=lvl, v=0)
        out += s.on_bar_close(b.ts, {1: b}, ib)
    return out, s


def pullback_day(touch_at: int = 60, trigger_after: int = 1) -> tuple[Day, float]:
    d = Day()
    trend(d, touch_at)
    v = d.vwap
    top = d.bars[-1].close
    # Touch: low within the band above VWAP, close above VWAP - b (b = 0.1 x 30 = 3).
    d.add(top, top, v + 1, v + 2)
    for _ in range(trigger_after - 1):
        d.add(v + 2, v + 2.5, v + 1.5, v + 2)  # waits: no close above the previous high
    prev_high = d.bars[-1].high
    d.add(v + 2, prev_high + 4, v + 1.8, prev_high + 3)
    return d, v


def test_long_pullback_signal() -> None:
    d, _ = pullback_day()
    p, _ = run(d)
    assert len(p) == 1
    e = p[0]
    assert e.signal_ts == ts(DAY, 61)
    assert e.time_exit == time(15, 0)
    v_signal = d.vwap
    lows = min(b.low for b in d.bars[60:62])
    expect = round_to_tick(min(lows, v_signal - 3.0) - 0.05, 5, up=False)
    assert e.stop_trigger == pytest.approx(expect)
    r = e.ref_price - e.stop_trigger
    assert e.target == pytest.approx(e.ref_price + 2 * r)
    assert e.features["touch_bar"] == 60


def test_targets() -> None:
    d, _ = pullback_day()
    p15, _ = run(d, params=VwapParams(target="1.5R"))
    r = p15[0].ref_price - p15[0].stop_trigger
    assert p15[0].target == pytest.approx(p15[0].ref_price + 1.5 * r)
    ext, s = run(d, params=VwapParams(target="extreme"))
    # Session high (1030.2) is less than 1R above the trigger close: no trade.
    assert ext == []
    assert s.skips["extreme_under_1r"] == 1


def test_trigger_window_and_time_window() -> None:
    late, _ = run(pullback_day(trigger_after=6)[0])
    assert late == []  # trigger 6 bars after the touch
    ok, _ = run(pullback_day(trigger_after=5)[0])
    assert len(ok) == 1
    early, s = run(pullback_day(touch_at=40)[0])
    assert early == []
    assert s.skips["outside_window"] == 1


def test_invalidation_needs_rearm() -> None:
    d = Day()
    trend(d, 60)
    v = d.vwap
    d.add(1030, 1030, v - 6, v - 5)  # close below VWAP - b: back to IDLE
    prev_high = d.bars[-1].high
    d.add(v, prev_high + 1, v - 1, prev_high + 0.5)
    p, _ = run(d)
    assert p == []


def test_filters() -> None:
    d, _ = pullback_day()
    p, s = run(d, index_up=False)
    assert p == []
    assert s.skips["index_direction"] == 1
    p, _ = run(d, params=VwapParams(k_v=3.5))
    assert p == []  # RVOL_cum is 3.0
    p, s = run(d, c_kwargs={"band": (900.0, 1040.0)})
    assert p == []
    assert s.skips["band_distance"] == 1
    p, _ = run(d, params=VwapParams(index_filter=False), index_up=False)
    assert len(p) == 1


def test_short_mirror() -> None:
    d = Day()
    trend(d, 60, sign=-1)
    v = d.vwap
    bottom = d.bars[-1].close
    d.add(bottom, v - 1, bottom, v - 2)
    prev_low = d.bars[-1].low
    d.add(v - 2, v - 1.8, prev_low - 4, prev_low - 3)
    p, _ = run(d, Side.SHORT, index_up=False)
    assert len(p) == 1
    e = p[0]
    assert e.side is Side.SHORT
    assert e.time_exit == time(14, 50)
    assert e.stop_trigger > e.ref_price
    assert e.target is not None
    assert e.target < e.ref_price
    p, s = run(d, Side.SHORT, index_up=False, c_kwargs={"short_eligible": False})
    assert p == []
    assert s.skips["short_ineligible"] == 1


def test_incomplete_data_stops_the_day() -> None:
    d, _ = pullback_day()
    d.bars = [b for i, b in enumerate(d.bars) if i not in (5, 6, 7)]
    p, s = run(d)
    assert p == []
    assert s.skips["data_incomplete"] == 1


def test_bad_m() -> None:
    with pytest.raises(ValueError, match="m must"):
        VwapPullbackStrategy(Side.LONG, VwapParams(m=31))


def test_describe_explains_each_instrument() -> None:
    d, _ = pullback_day()
    _, s = run(d)
    assert s.describe(1) == "proposed"
    assert s.describe(2) == "not_in_universe"
    _, blocked = run(d, index_up=False)
    assert blocked.describe(1) == "index_direction"
    flat = Day()
    for _ in range(80):
        flat.add(1000, 1000.2, 999.8, 1000)
    _, idle = run(flat)
    assert idle.describe(1) == "never_armed"
    up = Day()
    trend(up, 80)
    _, armed = run(up)
    assert armed.describe(1) == "no_touch"
    waited = pullback_day(trigger_after=6)[0]
    _, touched = run(waited)
    assert touched.describe(1) == "no_trigger"
