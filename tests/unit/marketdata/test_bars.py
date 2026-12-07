"""Bar builder: the five bar-volume cases of addendum P1-02 plus the v2.1 bar rules."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from algot.marketdata.bars import UNUSABLE, Bar, BarBuilder, BarFlag, Tick

pytestmark = pytest.mark.req("FR-03")

OPEN = datetime(2026, 12, 7, 3, 45, tzinfo=UTC)  # 09:15 IST
CLOSE = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)  # 15:30 IST
TOKEN = 738561


def at(minute: int, second: float = 0) -> datetime:
    return OPEN + timedelta(minutes=minute, seconds=second)


def tick(ts: datetime, cum: int, price: str = "100", token: int = TOKEN) -> Tick:
    return Tick(token, ts, Decimal(price), cum)


def run(builder: BarBuilder, ticks: list[Tick], end: datetime | None = None) -> list[Bar]:
    bars: list[Bar] = []
    for t in ticks:
        bars.extend(builder.on_tick(t))
    bars.extend(builder.on_time(end or CLOSE + timedelta(seconds=5)))
    return sorted(bars, key=lambda b: b.ts)


def by_minute(bars: list[Bar]) -> dict[int, Bar]:
    return {int((b.ts - OPEN).total_seconds() // 60): b for b in bars}


# ---------------------------------------------------------------- case 1: monotonic sequence


def test_monotonic_sequence_bar_volumes_sum_to_final_cumulative() -> None:
    b = BarBuilder(OPEN, CLOSE)
    ticks = [
        tick(at(-1), 5_000),  # pre-open matched volume
        tick(at(0, 1), 5_100, "101"),
        tick(at(0, 30), 5_400, "103"),
        tick(at(0, 59), 5_500, "99"),
        tick(at(1, 2), 5_900, "100"),
        tick(at(2, 10), 6_000, "100.5"),
    ]
    bars = by_minute(run(b, ticks))
    assert [bars[m].volume for m in range(3)] == [500, 400, 100]
    assert sum(x.volume for x in bars.values()) == 6_000 - 5_000
    assert all(x.unattributed_volume == 0 and x.flags == BarFlag.NONE for x in bars.values())
    first = bars[0]
    assert (first.open, first.high, first.low, first.close) == (
        Decimal("101"),
        Decimal("103"),
        Decimal("99"),
        Decimal("99"),
    )
    assert first.tick_count == 3


def test_property_random_monotonic_sequences_conserve_volume() -> None:
    rng = random.Random(20261207)  # noqa: S311 - reproducible test data
    for _ in range(200):
        b = BarBuilder(OPEN, CLOSE)
        cum = rng.randint(0, 10_000)
        ticks = [tick(at(-1), cum)]
        ts = OPEN
        for _ in range(rng.randint(1, 300)):
            ts += timedelta(seconds=rng.choice([0.2, 1, 3, 15, 50]))
            if ts >= at(60):
                break
            cum += rng.choice([0, 0, 1, 10, 250])
            ticks.append(tick(ts, cum, str(100 + rng.randint(-5, 5))))
        bars = run(b, ticks)
        total = sum(x.volume + x.unattributed_volume for x in bars)
        assert total + b.stats(TOKEN).unplaced_volume == cum - ticks[0].cumulative_volume
        assert all(x.volume >= 0 and x.unattributed_volume >= 0 for x in bars)
        # Connected feed: nothing unattributed, so the bar volumes alone add up.
        assert sum(x.volume for x in bars) == cum - ticks[0].cumulative_volume


# ---------------------------------------------------------------- case 2: missing ticks, reconnects


def test_reconnect_gap_volume_is_unattributed_on_next_bar_and_flagged() -> None:
    b = BarBuilder(OPEN, CLOSE)
    out = [*b.on_tick(tick(at(-1), 1_000)), *b.on_tick(tick(at(0, 5), 1_100))]
    b.on_disconnect(at(0, 40))
    b.on_reconnect(at(3, 20))
    out += b.on_tick(tick(at(3, 30), 2_000))
    out += b.on_tick(tick(at(3, 50), 2_050))
    out += b.on_time(at(4, 3))
    bars = by_minute(out)
    assert set(bars) == {0, 3}  # minutes 1 and 2 have no bar: unresolved, never invented
    assert bars[0].volume == 100
    assert bars[0].flags & BarFlag.INCOMPLETE
    assert bars[3].unattributed_volume == 900
    assert bars[3].volume == 50
    assert bars[3].flags & BarFlag.UNATTRIBUTED
    assert bars[3].flags & BarFlag.INCOMPLETE
    assert sum(x.volume + x.unattributed_volume for x in bars.values()) == 2_050 - 1_000


def test_minutes_without_ticks_while_connected_and_volume_unchanged_are_verified_no_trade() -> None:
    b = BarBuilder(OPEN, CLOSE)
    bars = by_minute(
        run(
            b, [tick(at(-1), 10), tick(at(0, 1), 20), tick(at(4, 1), 20, "101"), tick(at(4, 2), 30)]
        )
    )
    for m in (1, 2, 3):
        assert bars[m].flags == BarFlag.NO_TRADE | BarFlag.SYNTHETIC
        assert bars[m].volume == 0
        assert bars[m].close == Decimal("100")
    assert bars[4].volume == 10
    assert not bars[4].flags & UNUSABLE


def test_minutes_without_ticks_but_volume_moved_get_no_bar_and_next_bar_is_flagged() -> None:
    b = BarBuilder(OPEN, CLOSE)
    bars = by_minute(run(b, [tick(at(-1), 10), tick(at(0, 1), 20), tick(at(3, 1), 70)]))
    assert set(bars) == {0, 3}
    assert bars[3].unattributed_volume == 50
    assert bars[3].volume == 0
    assert bars[3].flags & BarFlag.UNATTRIBUTED


def test_zero_volume_bar_with_ticks_is_no_trade() -> None:
    b = BarBuilder(OPEN, CLOSE)
    bars = by_minute(run(b, [tick(at(-1), 10), tick(at(0, 1), 10), tick(at(0, 9), 10, "100.05")]))
    assert bars[0].flags == BarFlag.NO_TRADE
    assert bars[0].volume == 0


# ---------------------------------------------------------------- case 3: cumulative reset


def test_cumulative_reset_flags_bar_and_moves_baseline() -> None:
    b = BarBuilder(OPEN, CLOSE)
    bars = by_minute(
        run(
            b,
            [
                tick(at(-1), 1_000),
                tick(at(0, 1), 1_200),
                tick(at(0, 30), 50),  # feed restarted its counter
                tick(at(0, 50), 80),
                tick(at(1, 1), 100),
            ],
        )
    )
    assert bars[0].flags & BarFlag.VOLUME_RESET
    assert bars[0].volume == 200 + 30  # before the reset, plus after it from the new baseline
    assert bars[1].volume == 20
    assert not bars[1].flags & UNUSABLE
    assert b.stats(TOKEN).resets == 1


def test_repeated_resets_are_counted_for_alerting() -> None:
    b = BarBuilder(OPEN, CLOSE)
    run(b, [tick(at(0, 1), 100), tick(at(0, 2), 10), tick(at(1, 1), 5), tick(at(2, 1), 1)])
    assert b.stats(TOKEN).resets == 3


# ---------------------------------------------------------------- case 4: first observation


def test_first_bar_baseline_is_preopen_volume_when_known() -> None:
    b = BarBuilder(OPEN, CLOSE)
    bars = by_minute(run(b, [tick(at(-6), 40_000), tick(at(0, 0.5), 40_300)]))
    assert bars[0].volume == 300
    assert bars[0].flags == BarFlag.NONE


def test_first_bar_without_preopen_tick_includes_preopen_volume_and_is_flagged() -> None:
    b = BarBuilder(OPEN, CLOSE)
    bars = by_minute(run(b, [tick(at(0, 0.5), 40_300), tick(at(0, 20), 40_500)]))
    assert bars[0].volume == 40_500
    assert bars[0].flags & BarFlag.PREOPEN_UNKNOWN


def test_first_observation_after_the_first_minute_is_unattributed() -> None:
    b = BarBuilder(OPEN, CLOSE)
    bars = by_minute(run(b, [tick(at(5, 3), 90_000), tick(at(5, 40), 90_100)]))
    assert set(bars) == {5}
    assert bars[5].unattributed_volume == 90_000
    assert bars[5].volume == 100
    assert bars[5].flags & BarFlag.UNATTRIBUTED


def test_preopen_known_but_first_continuous_tick_late_leaves_gap_unattributed() -> None:
    b = BarBuilder(OPEN, CLOSE)
    bars = by_minute(run(b, [tick(at(-2), 1_000), tick(at(2, 1), 1_500)]))
    assert set(bars) == {2}
    assert bars[2].unattributed_volume == 500


# ---------------------------------------------------------------- case 5: late and out-of-order


def test_out_of_order_and_duplicate_ticks_are_ignored() -> None:
    b = BarBuilder(OPEN, CLOSE)
    bars = by_minute(
        run(
            b,
            [
                tick(at(-1), 0),
                tick(at(0, 10), 100, "101"),
                tick(at(0, 10), 100, "101"),  # duplicate
                tick(at(0, 5), 90, "150"),  # older exchange timestamp
                tick(at(0, 20), 120, "102"),
            ],
        )
    )
    assert bars[0].volume == 120
    assert bars[0].high == Decimal("102")
    s = b.stats(TOKEN)
    assert (s.duplicates, s.out_of_order) == (1, 1)


def test_late_tick_never_changes_closed_bar_and_its_volume_is_unattributed_next() -> None:
    b = BarBuilder(OPEN, CLOSE)
    out = [*b.on_tick(tick(at(-1), 0)), *b.on_tick(tick(at(0, 10), 100))]
    out += b.on_time(at(1, 2))  # closes minute 0
    closed = out[-1]
    assert closed.volume == 100
    assert b.on_tick(tick(at(0, 59), 130, "120")) == []  # arrives after the close
    out += b.on_tick(tick(at(1, 30), 150))
    out += b.on_time(at(2, 2))
    bars = by_minute(out)
    assert bars[0] == closed
    assert bars[1].unattributed_volume == 30
    assert bars[1].volume == 20
    assert bars[1].flags & BarFlag.LATE_TICK
    assert b.stats(TOKEN).late_ticks == 1


def test_bar_closes_only_after_the_close_delay() -> None:
    b = BarBuilder(OPEN, CLOSE)
    b.on_tick(tick(at(-1), 0))
    b.on_tick(tick(at(0, 30), 10))
    assert b.on_time(at(1, 1)) == []
    assert [x.ts for x in b.on_time(at(1, 2))] == [OPEN]


def test_ticks_at_or_after_close_are_ignored_and_session_end_closes_all() -> None:
    b = BarBuilder(OPEN, CLOSE)
    b.on_tick(tick(at(374, 1), 10))
    assert b.on_tick(tick(CLOSE, 20)) == []
    bars = b.on_time(CLOSE + timedelta(seconds=2))
    assert [x.ts for x in bars] == [at(374)]
    assert b.stats(TOKEN).outside_session == 1


def test_unattributed_volume_with_no_following_bar_is_reported_as_unplaced() -> None:
    b = BarBuilder(OPEN, CLOSE)
    b.on_tick(tick(at(374, 1), 10))
    b.on_time(at(375, 0) + timedelta(seconds=2))
    b.on_tick(tick(at(374, 59), 15))  # late
    b.on_time(CLOSE + timedelta(minutes=1))
    assert b.stats(TOKEN).unplaced_volume == 5


def test_instruments_are_independent() -> None:
    b = BarBuilder(OPEN, CLOSE)
    bars = run(
        b, [tick(at(-1), 0, token=1), tick(at(0, 1), 5, token=1), tick(at(0, 2), 7, token=2)]
    )
    vols = {x.instrument_token: x for x in bars}
    assert vols[1].volume == 5
    assert vols[2].volume == 7
    assert vols[2].flags & BarFlag.PREOPEN_UNKNOWN


def test_builder_rejects_naive_times() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        BarBuilder(OPEN.replace(tzinfo=None), CLOSE)
    b = BarBuilder(OPEN, CLOSE)
    with pytest.raises(ValueError, match="timezone-aware"):
        b.on_tick(Tick(1, at(0).replace(tzinfo=None), Decimal(1), 0))
