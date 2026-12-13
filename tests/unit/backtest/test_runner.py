"""Day runner: order timing, exits, limits, partial fills, auto square-off (spec 7, 8.2)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import replace
from datetime import date, datetime, time

import pytest

from algot.backtest.runner import (
    DayBars,
    DayRunner,
    ExitReason,
    HoldoutError,
    RunResult,
    RunSpec,
    run_backtest,
)
from algot.backtest.universe import DayUniverse
from algot.domain.types import Bar, EntryProposal, Side
from algot.risk.costs import BASE, Bucket, CostModel
from algot.risk.limits import DailyLimits
from algot.strategy.base import SESSION_BARS, InstrumentDay

from .helpers import DAY, INDEX, bar, ctx, dataset_with, flat_day, member, ts


class Scripted:
    """Emits fixed proposals at fixed bar indexes."""

    family = "orb"
    version = "test"

    def __init__(self, plan: dict[int, list[EntryProposal]], side: Side = Side.LONG) -> None:
        self.plan = plan
        self.side = side
        self.skips: Counter[str] = Counter()

    def start_day(self, day: date, instruments: Mapping[int, InstrumentDay]) -> None:
        pass

    def on_bar_close(
        self, t: datetime, bars: Mapping[int, Bar], ib: Bar | None
    ) -> list[EntryProposal]:
        i = int((t - ts(DAY, 0)).total_seconds() // 60)
        return list(self.plan.get(i, []))


def prop(
    token: int = 1,
    side: Side = Side.LONG,
    *,
    ref: float = 1000.0,
    stop: float = 990.0,
    target: float | None = None,
    idx: int = 30,
    prio: float = 1.0,
    time_exit: time | None = None,
    family: str = "orb",
) -> EntryProposal:
    long = side is Side.LONG
    return EntryProposal(
        family=family,
        token=token,
        side=side,
        signal_ts=ts(DAY, idx),
        ref_price=ref,
        limit_price=ref * (1.001 if long else 0.999),
        stop_trigger=stop,
        stop_limit=stop * (0.995 if long else 1.005),
        target=target,
        time_exit=time_exit or (time(15, 0) if long else time(14, 50)),
        priority=prio,
    )


def run_day(
    bars: dict[int, list[Bar]],
    plan: dict[int, list[EntryProposal]],
    *,
    limits: DailyLimits | None = None,
    contexts: dict[int, InstrumentDay] | None = None,
    side: Side = Side.LONG,
    session_bars: int = SESSION_BARS,
) -> RunResult:
    uni = DayUniverse(DAY)
    for tok in bars:
        m = member((contexts or {}).get(tok, ctx(tok)), Bucket.A)
        uni.members[tok] = replace(m, session_bars=session_bars)
    by_idx: list[dict[int, Bar]] = [{} for _ in range(SESSION_BARS)]
    for tok, bs in bars.items():
        for b in bs:
            by_idx[int((b.ts - ts(DAY, 0)).total_seconds() // 60)][tok] = b
    db = DayBars(by_idx, {}, {t: bs[0].open for t, bs in bars.items() if bs})
    spec = RunSpec(start=DAY, end=DAY, limits=limits or DailyLimits())
    m = CostModel(scenario=BASE)
    return DayRunner(db, uni, [Scripted(plan, side)], spec, m, m).run()


def test_entry_on_next_bar_then_stop() -> None:
    bars = flat_day(1000.0)
    bars[40] = bar(40, 1000.0, 1000.0, 985.0, 986.0)  # hits the 990 stop
    r = run_day({1: bars}, {30: [prop()]})
    assert len(r.trades) == 1
    t = r.trades[0]
    assert t.entry_ts == ts(DAY, 31)  # never inside the signal bar
    assert t.entry_price == pytest.approx(1000.4)
    assert t.qty == 33  # notional cap binds
    assert t.exit_reason is ExitReason.STOP
    assert t.exit_price == pytest.approx(990.0 * (1 - 0.0007))
    assert t.exit_ts == ts(DAY, 40)
    gross = (t.exit_price - t.entry_price) * 33
    assert t.gross_pnl == pytest.approx(gross, abs=0.01)
    assert t.charges > 0
    assert t.net_pnl == pytest.approx(t.gross_pnl - t.charges, abs=0.01)
    assert t.r_multiple < -1
    assert r.signals == 1


def test_stop_can_fire_on_the_entry_bar() -> None:
    bars = flat_day(1000.0)
    bars[31] = bar(31, 1000.0, 1000.0, 980.0, 981.0)
    r = run_day({1: bars}, {30: [prop()]})
    assert r.trades[0].entry_ts == r.trades[0].exit_ts == ts(DAY, 31)


def test_target_exit_one_bar_after_close_beyond() -> None:
    bars = flat_day(1000.0)
    bars[50] = bar(50, 1000.0, 1025.0, 1000.0, 1021.0)
    for i in range(51, SESSION_BARS):
        bars[i] = bar(i, 1021.0)
    r = run_day({1: bars}, {30: [prop(target=1020.0)]})
    t = r.trades[0]
    assert t.exit_reason is ExitReason.TARGET
    assert t.exit_ts == ts(DAY, 51)
    assert t.exit_price == pytest.approx(1021.0 * (1 - 0.0004))


def test_time_exits_long_1500_short_1450() -> None:
    long_r = run_day({1: flat_day(1000.0)}, {30: [prop()]})
    assert long_r.trades[0].exit_reason is ExitReason.TIME
    assert long_r.trades[0].exit_ts == ts(DAY, 345)  # bar 15:00, after the bar closing 15:00
    short_r = run_day(
        {1: flat_day(1000.0)}, {30: [prop(side=Side.SHORT, stop=1010.0)]}, side=Side.SHORT
    )
    assert short_r.trades[0].exit_ts == ts(DAY, 335)  # 14:50
    assert short_r.trades[0].side is Side.SHORT


def test_flatten_and_auto_square_off_on_a_locked_stock() -> None:
    c = ctx(1, band=(800.0, 1200.0))
    bars = flat_day(1000.0)
    p = prop(time_exit=time(15, 20))  # later than the 15:10 flatten
    r = run_day({1: bars}, {30: [p]}, contexts={1: c})
    assert r.trades[0].exit_reason is ExitReason.FLATTEN
    assert r.trades[0].exit_ts == ts(DAY, 355)
    # Lower circuit lock from 14:00: no exit can fill until the lock opens at 15:26.
    locked = flat_day(1000.0)
    for i in range(285, 371):
        locked[i] = bar(i, 800.0, 800.0, 800.0, 800.0)
    r2 = run_day({1: locked}, {30: [p]}, contexts={1: c})
    t = r2.trades[0]
    assert t.exit_reason is ExitReason.AUTO_SQUARE_OFF
    assert t.exit_ts == ts(DAY, 371)
    assert t.charges > 59  # includes Rs 50 + GST
    all_day = flat_day(1000.0)
    for i in range(285, SESSION_BARS):
        all_day[i] = bar(i, 800.0, 800.0, 800.0, 800.0)
    r3 = run_day({1: all_day}, {30: [p]}, contexts={1: c})
    assert r3.trades[0].exit_reason is ExitReason.UNCLOSED


def test_session_closing_before_1525_is_squared_off_at_its_last_bar() -> None:
    """Spec v1.1 section 8.2: F&O stocks closed at 15:15 from 3 Aug to 4 Dec 2026."""
    c = ctx(1, band=(800.0, 1200.0))
    p = prop(time_exit=time(15, 20))
    locked = flat_day(1000.0, n=360)  # last bar 15:14
    for i in range(285, 360):
        locked[i] = bar(i, 800.0, 800.0, 800.0, 800.0)
    r = run_day({1: locked}, {30: [p]}, contexts={1: c}, session_bars=360)
    t = r.trades[0]
    assert t.exit_reason is ExitReason.AUTO_SQUARE_OFF
    assert t.exit_ts == ts(DAY, 359)  # the 15:14 bar
    assert t.exit_price < 800.0  # its close less half-spread and stop slippage
    assert 59 < t.charges < 2 * 59  # Rs 50 + GST charged once


def test_gapped_stop_converts_to_marketable_exit() -> None:
    bars = flat_day(1000.0)
    bars[40] = bar(40, 970.0, 975.0, 960.0, 965.0)  # gaps below the 985.05 stop limit
    bars[41] = bar(41, 966.0, 968.0, 964.0, 965.0)
    r = run_day({1: bars}, {30: [prop()]})
    t = r.trades[0]
    assert t.exit_reason is ExitReason.STOP_GAP
    assert t.exit_ts == ts(DAY, 41)
    assert t.exit_price == pytest.approx(966.0 * (1 - 0.0007))


def test_partial_fills_and_unfilled_entries() -> None:
    bars = flat_day(1000.0, v=100)  # 10 shares a bar
    r = run_day({1: bars}, {30: [prop()]})
    assert r.trades[0].qty == 20  # two bars of TTL x 10
    # Price runs away from the limit: never fills, slot released.
    run_away = flat_day(1000.0)
    for i in range(31, SESSION_BARS):
        run_away[i] = bar(i, 1010.0)
    r2 = run_day({1: run_away}, {30: [prop()]})
    assert r2.trades == []
    assert r2.unfilled_entries == 1


def test_partial_stop_fills_across_bars() -> None:
    bars = flat_day(1000.0)
    bars[40] = bar(40, 1000.0, 1000.0, 985.0, 989.0, v=200)  # 20 of 33 fill
    bars[41] = bar(41, 989.0, 989.5, 988.0, 989.0, v=200)  # rest via the exit ladder
    r = run_day({1: bars}, {30: [prop()]})
    t = r.trades[0]
    assert t.qty == 33
    assert t.exit_ts == ts(DAY, 41)
    assert t.exit_reason is ExitReason.STOP
    first = 20 * 990.0 * (1 - 0.0007)
    rest = 13 * 989.0 * (1 - 0.0007)
    assert t.exit_price == pytest.approx((first + rest) / 33, abs=1e-3)


def test_limits_max_positions_and_one_per_day() -> None:
    bars = {t: flat_day(1000.0) for t in (1, 2, 3, 4)}
    plan = {30: [prop(t, prio=t) for t in (1, 2, 3, 4)], 40: [prop(4, idx=40)]}
    r = run_day(bars, plan)
    assert sorted(t.token for t in r.trades) == [2, 3, 4]  # top priorities fill the 3 slots
    assert r.skips["risk:max_positions"] == 1
    assert r.skips["one_per_day"] == 1


def test_daily_loss_cap_blocks_new_entries() -> None:
    bars = {t: flat_day(1000.0) for t in (1, 2)}
    bars[1][40] = bar(40, 1000.0, 1000.0, 900.0, 950.0)  # stop hit, ~Rs 380 loss
    r = run_day(
        bars, {30: [prop(1)], 45: [prop(2, idx=45)]}, limits=DailyLimits(daily_loss_cap=300.0)
    )
    assert [t.token for t in r.trades] == [1]
    assert r.skips["risk:daily_loss_cap"] == 1


def test_entry_window_and_sizing_skip() -> None:
    r = run_day({1: flat_day(1000.0)}, {340: [prop(idx=340)]})
    assert r.skips["entry_window"] == 1
    r2 = run_day({1: flat_day(1000.0)}, {30: [prop(stop=999.0)]})
    assert r2.skips["sizing:cost_floor"] == 1


def test_holdout_guard() -> None:
    ds = dataset_with([DAY], {(1, DAY): flat_day(1000.0), (INDEX, DAY): flat_day(24_000.0)})
    spec = RunSpec(start=DAY, end=DAY, holdout_start=DAY)
    with pytest.raises(HoldoutError, match="holdout"):
        run_backtest(ds, lambda: [], spec)
    early = RunSpec(
        start=date(2026, 1, 1), end=DAY, holdout_start=date(2026, 3, 3), allow_holdout=True
    )
    with pytest.raises(HoldoutError, match="only holdout"):
        run_backtest(ds, lambda: [], early)
    ok = RunSpec(start=DAY, end=DAY, holdout_start=DAY, allow_holdout=True)
    assert run_backtest(ds, lambda: [], ok).trades == []
