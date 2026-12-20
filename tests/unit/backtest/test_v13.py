"""G1 gap-and-go and G2 previous-day breakout (spec v1.3), plus the F0 pre-check."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

import pytest

from algot.backtest.families import FAMILIES
from algot.backtest.precheck import MIN_PROJECTED_TRADES, Cell, summarise_precheck
from algot.domain.types import Bar, EntryProposal, Side
from algot.strategy.base import SPEC_VERSION, InstrumentDay
from algot.strategy.v13 import (
    G1GapAndGoStrategy,
    G1Params,
    G2Params,
    G2PreviousDayBreakoutStrategy,
)

from .helpers import DAY, bar, ctx, ts


def inst() -> InstrumentDay:
    return replace(ctx(1, prev_close=1000.0), prev_high=1010.0, prev_low=990.0)


def drive(
    strat: object, bars: list[Bar], until: int = 140, index_up: bool = True
) -> list[EntryProposal]:
    strat.start_day(DAY, {1: inst()})  # type: ignore[attr-defined]
    by_idx = {int((b.ts - ts(DAY, 0)).total_seconds() // 60): b for b in bars}
    out: list[EntryProposal] = []
    for i in range(until):
        got: Mapping[int, Bar] = {1: by_idx[i]} if i in by_idx else {}
        close = 101.0 if index_up else 99.0
        ib = bar(i, 100.0, c=100.5 if i == 0 and index_up else close)
        if i == 0 and not index_up:
            ib = bar(0, 100.0, c=99.5)
        out += strat.on_bar_close(ts(DAY, i), got, ib)  # type: ignore[attr-defined]
    return out


def gap_up(open_: float = 1025.0, brk_at: int = 6, v: int = 4_000) -> list[Bar]:
    bars = [bar(i, open_ + i * 0.5, c=open_ + i * 0.5 + 0.4, v=v) for i in range(5)]
    hi = max(b.high for b in bars)
    for i in range(5, 140):
        bars.append(bar(i, hi, c=hi + 3 if i == brk_at else hi - 1, v=500))
    return bars


def test_spec_version_is_1_3() -> None:
    assert SPEC_VERSION == "1.3"


def test_g1_long_signal_and_stops() -> None:
    p = drive(G1GapAndGoStrategy(Side.LONG, G1Params(stop="range_opposite")), gap_up())
    assert len(p) == 1
    assert p[0].family == "g1"
    low = 1025.0
    assert p[0].stop_trigger < low  # one tick under the first-5 low
    mid = drive(G1GapAndGoStrategy(Side.LONG, G1Params(stop="range_mid")), gap_up())[0]
    assert mid.stop_trigger > p[0].stop_trigger
    atr = drive(G1GapAndGoStrategy(Side.LONG, G1Params(stop="atr")), gap_up())[0]
    assert atr.ref_price - atr.stop_trigger == pytest.approx(0.25 * 30.0, abs=0.06)
    t2 = drive(G1GapAndGoStrategy(Side.LONG, G1Params(target="2R")), gap_up())[0]
    assert t2.target is not None
    assert t2.target > t2.ref_price


def test_g1_filters() -> None:
    s = lambda **kw: G1GapAndGoStrategy(Side.LONG, G1Params(**kw))  # noqa: E731
    assert drive(s(g=0.03), gap_up(1025.0)) == []  # 2.5% gap below g=3%
    assert drive(s(), gap_up(1025.0, v=1_000)) == []  # RVOL_5 below k
    assert drive(s(), gap_up(1100.0)) == []  # 10% gap over the 8% cap
    assert drive(G1GapAndGoStrategy(Side.SHORT, G1Params()), gap_up()) == []  # wrong side
    assert drive(s(), gap_up(brk_at=100)) == []  # after 10:15


def test_g1_gap_must_hold() -> None:
    bars = gap_up()
    bars[2] = bar(2, 1025.0, c=998.0, v=4_000)  # closes below the previous close
    assert drive(G1GapAndGoStrategy(Side.LONG, G1Params()), bars) == []


def day_inside(break_at: int, v: int = 1_500, c_break: float = 1012.0) -> list[Bar]:
    return [bar(i, 1000.0, c=c_break if i == break_at else 1000.0, v=v) for i in range(140)]


def test_g2_long_stop_behind_level() -> None:
    p = drive(G2PreviousDayBreakoutStrategy(Side.LONG, G2Params(s=0.35)), day_inside(30))
    assert len(p) == 1
    assert p[0].family == "g2"
    assert p[0].stop_trigger == pytest.approx(1010.0 - 0.35 * 30.0 - 0.05, abs=0.06)


def test_g2_short_and_window_and_open_inside() -> None:
    bars = day_inside(30, c_break=988.0)
    p = drive(G2PreviousDayBreakoutStrategy(Side.SHORT, G2Params()), bars, index_up=False)
    assert len(p) == 1
    assert p[0].stop_trigger > 990.0
    assert drive(G2PreviousDayBreakoutStrategy(Side.LONG, G2Params()), day_inside(10)) == []
    assert drive(G2PreviousDayBreakoutStrategy(Side.LONG, G2Params()), day_inside(139)) == []
    outside = [bar(i, 1015.0, c=1020.0 if i == 30 else 1015.0, v=1_500) for i in range(140)]
    assert drive(G2PreviousDayBreakoutStrategy(Side.LONG, G2Params()), outside) == []


def test_g2_low_volume_break_does_not_spend_the_day() -> None:
    s = G2PreviousDayBreakoutStrategy(Side.LONG, G2Params(k=1.5))
    bars = day_inside(30, v=100)  # break on thin volume
    bars[60] = bar(60, 1000.0, c=1012.0, v=500_000)  # later break with volume
    p = drive(s, bars)
    assert len(p) == 1
    assert p[0].signal_ts == bars[60].ts


def test_g2_index_filter_blocks() -> None:
    s = G2PreviousDayBreakoutStrategy(Side.SHORT, G2Params())
    assert drive(s, day_inside(30, c_break=988.0), index_up=True) == []
    assert s.skips["index_direction"] == 1


def test_families_registered_and_a10_removed() -> None:
    assert FAMILIES["g1"].a10_applies is False
    assert FAMILIES["g2"].a10_applies is False
    assert FAMILIES["orb"].a10_applies is True
    assert len(FAMILIES["g1"].combos()) == 36
    assert len(FAMILIES["g2"].combos()) == 18


def test_precheck_threshold_rule() -> None:
    cells = {
        ("g1", Side.LONG.value, "range_mid", "A"): Cell(10, 8, 200),
        ("g1", Side.SHORT.value, "range_mid", "A"): Cell(10, 8, 150),
        ("g2", Side.LONG.value, "s=0.5", "A"): Cell(5, 0, 0),
        ("g2", Side.SHORT.value, "s=0.5", "A"): Cell(5, 0, 0),
    }
    s = summarise_precheck(cells)
    assert s["g1"]["projected_oos_trades"] == 350  # type: ignore[index]
    assert not s["g1"]["dropped"]  # type: ignore[index]
    assert s["g2"]["dropped"]  # type: ignore[index]
    assert s["g2"]["sides"][Side.LONG.value]["dropped"]  # type: ignore[index]
    assert MIN_PROJECTED_TRADES == 300


def test_precheck_summary_reads_keys_run_precheck_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: F0 on 21 Dec printed 'dropped, 0 trades' because the summary looked up
    lower-case side names while run_precheck stores Side values."""
    from algot.backtest import precheck, walkforward
    from algot.backtest.synthetic import SyntheticConfig, make_dataset

    monkeypatch.setattr(walkforward, "TRAIN_MONTHS", 2)
    monkeypatch.setattr(walkforward, "HOLDOUT_MONTHS", 1)
    ds = make_dataset(SyntheticConfig(days=120, instruments=3))
    plan = walkforward.plan_windows(ds.sessions()[0], ds.sessions()[-1])
    cells = precheck.run_precheck(ds, plan)
    sides = {k[1] for k in cells}
    assert sides <= {Side.LONG.value, Side.SHORT.value}
    # force a known pass count under the real key and check the summary sees it
    cells[("g2", Side.LONG.value, "s=0.5", "A")] = Cell(400, 400, 400)
    assert summarise_precheck(cells)["g2"]["sides"][Side.LONG.value]["projected_oos"] >= 400  # type: ignore[index]
