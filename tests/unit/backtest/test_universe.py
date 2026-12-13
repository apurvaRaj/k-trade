"""Point-in-time universe, ATR and RVOL baselines (spec sections 2 and 3)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from algot.backtest.dataset import DayEvidence
from algot.backtest.synthetic import weekdays
from algot.backtest.universe import (
    CompliancePolicy,
    DayUniverse,
    UniverseBuilder,
    UniverseKind,
    band_levels,
    cumulative_volume,
    wilder_atr,
)
from algot.domain.types import DailyBar, Label

from .helpers import INDEX, bar, dataset_with, flat_day

DAYS = weekdays(date(2026, 1, 5), 26)
TODAY = DAYS[-1]


def daily(close: float, volume: int, days: list[date] = DAYS[:-1]) -> list[DailyBar]:
    return [DailyBar(d, close, close + 10, close - 10, close, volume) for d in days]


FULL = DayEvidence(
    fo_member=True,
    fo_ban=False,
    surveillance=False,
    band_low=800.0,
    band_high=1200.0,
    locked_prev_close=False,
    nifty500=True,
)


def build(
    evidence: dict[int, DayEvidence],
    dailies: dict[int, list[DailyBar]],
    kind: UniverseKind = UniverseKind.ACCEPTANCE,
    minutes: dict | None = None,
    compliance: CompliancePolicy = CompliancePolicy.FAIL_CLOSED,
    prev_evidence: dict[int, DayEvidence] | None = None,
):  # type: ignore[no-untyped-def,type-arg]
    ds = dataset_with(
        [TODAY],
        minutes or {},
        tokens=sorted(dailies),
        daily=dailies,
        evidence={
            **{(t, DAYS[-2]): e for t, e in (prev_evidence or {}).items()},
            **{(t, TODAY): e for t, e in evidence.items()},
        },
        calendar=DAYS,
    )
    return UniverseBuilder(ds, kind, compliance).build(TODAY)


def test_wilder_atr_by_hand() -> None:
    bars = [DailyBar(DAYS[i], 100, 100 + h, 100 - h, 100, 1) for i, h in enumerate([1, 2, 3, 4])]
    # TRs: 4, 6, 8 (ranges; previous close 100 sits inside every range)
    assert wilder_atr(bars, period=2) == pytest.approx(((4 + 6) / 2 * 1 + 8) / 2)
    assert wilder_atr(bars[:2], period=2) is None


@pytest.mark.req("A-FILTER-EVIDENCE")
def test_filters_and_labels() -> None:
    liquid = 3_000_000  # x Rs 1,000 = Rs 300 crore -> bucket B
    dailies = {t: daily(1000.0, liquid) for t in range(1, 10)}
    dailies[3] = daily(50.0, 100_000_000)  # price below Rs 100
    dailies[4] = daily(1000.0, 100_000)  # Rs 10 crore: below the liquidity floor
    dailies[8] = daily(1000.0, liquid, DAYS[:10])  # history ends early: no previous close
    dailies[9] = daily(1000.0, liquid, DAYS[-11:-1])  # only 10 sessions of history
    ev = {t: FULL for t in dailies}
    ev[2] = DayEvidence(fo_member=True)  # ban, circuit, ASM unknown -> excluded (fail closed)
    ev[5] = DayEvidence(fo_member=None)
    ev[6] = DayEvidence(fo_member=True, fo_ban=True)
    ev[7] = replace(FULL, surveillance=True)
    uni = build(ev, dailies)
    assert sorted(uni.members) == [1]
    assert uni.excluded == {
        "compliance_missing_ban": 1,
        "price": 1,
        "liquidity": 1,
        "fo_no_evidence": 1,
        "fo_ban": 1,
        "surveillance": 1,
        "no_prev_close": 1,
        "short_history": 1,
    }
    # every excluded instrument is recorded with its reason, not just counted
    assert sorted(uni.excluded_by_token.values()) == sorted(uni.excluded.elements())
    assert uni.excluded_by_token[3] == "price"
    assert uni.excluded_by_token[6] == "fo_ban"
    explore = build(ev, dailies, compliance=CompliancePolicy.ESTIMATE)
    assert sorted(explore.members) == [1, 2]
    assert "compliance_missing_ban" not in explore.excluded
    m1, m2 = uni.members[1], explore.members[2]
    assert m1.verified
    assert not m2.verified
    assert m2.labels["ban"] is Label.ESTIMATED
    assert m2.labels["circuit"] is Label.ESTIMATED
    assert m1.labels["mis"] is Label.ESTIMATED
    assert m1.labels["spread"] is Label.ESTIMATED
    assert m1.bucket.value == "B"
    assert m1.ctx.atr == pytest.approx(20.0)
    assert (m1.ctx.band_low, m1.ctx.band_high) == (800.0, 1200.0)
    assert (m2.ctx.band_low, m2.ctx.band_high) == pytest.approx((900.0, 1100.0))  # +-10%
    assert m1.ctx.rvol_baseline is None  # no minute history
    locked = build({1: replace(FULL, locked_prev_close=True)}, {1: dailies[1]})
    assert locked.excluded["circuit"] == 1
    bench = build(
        {1: DayEvidence(fo_member=False, nifty500=True), 2: DayEvidence()},
        {1: dailies[1], 2: dailies[2]},
        UniverseKind.BENCHMARK,
        compliance=CompliancePolicy.ESTIMATE,
    )
    assert sorted(bench.members) == [1]
    assert build({1: DayEvidence(fo_member=False)}, {1: dailies[1]}).members == {}


@pytest.mark.req("A-FILTER-EVIDENCE")
def test_missing_compliance_evidence_fails_closed() -> None:
    """ADR-0019: no ban, ASM/GSM or band evidence for a date -> the instrument-day is out."""
    dailies = {t: daily(1000.0, 3_000_000) for t in range(1, 6)}
    dyn = dict(fo_member=True, fo_ban=False, surveillance=False, band_kind="DYNAMIC")
    ev = {
        1: DayEvidence(**dyn),  # complete: in, every label verified
        2: DayEvidence(**{**dyn, "fo_ban": None}),
        3: DayEvidence(**{**dyn, "surveillance": None}),
        4: DayEvidence(**{**dyn, "band_kind": None}),
        5: DayEvidence(**dyn),  # previous session has no band list -> lock unknown
    }
    prev = {t: DayEvidence(band_kind="DYNAMIC") for t in (1, 2, 3, 4)}
    uni = build(ev, dailies, prev_evidence=prev)
    assert sorted(uni.members) == [1]
    assert uni.members[1].verified
    assert uni.members[1].labels["circuit"] is Label.VERIFIED
    assert uni.excluded == {
        "compliance_missing_ban": 1,
        "compliance_missing_surveillance": 1,
        "compliance_missing_band": 1,
        "compliance_missing_prev_band": 1,
    }
    # Benchmark (Nifty 500) fails closed on surveillance and bands too; ban does not apply.
    bench = build(
        {1: DayEvidence(nifty500=True, surveillance=False, band_kind="DYNAMIC")},
        {1: dailies[1]},
        UniverseKind.BENCHMARK,
        prev_evidence={1: DayEvidence(band_kind="DYNAMIC")},
    )
    assert sorted(bench.members) == [1]
    bench_missing = build({1: DayEvidence(nifty500=True)}, {1: dailies[1]}, UniverseKind.BENCHMARK)
    assert bench_missing.excluded == {"compliance_missing_band": 1}


def test_fixed_band_locks_and_levels() -> None:
    """A FIXED band from the previous session's list decides whether yesterday was locked."""
    base = DAYS[:-1]
    closes = [1000.0] * (len(base) - 1) + [1050.0]  # +5% on the last session
    bars = [DailyBar(d, c, c + 1, c - 60, c, 3_000_000) for d, c in zip(base, closes, strict=True)]
    today = DayEvidence(
        fo_member=True, fo_ban=False, surveillance=False, band_kind="FIXED", band_pct=5.0
    )
    locked = build(
        {1: today}, {1: bars}, prev_evidence={1: DayEvidence(band_kind="FIXED", band_pct=5.0)}
    )
    assert locked.excluded == {"circuit": 1}
    wide = build(
        {1: today}, {1: bars}, prev_evidence={1: DayEvidence(band_kind="FIXED", band_pct=10.0)}
    )
    m = wide.members[1]
    assert m.verified
    assert (m.ctx.band_low, m.ctx.band_high) == pytest.approx((997.5, 1102.5))  # +-5% of 1050
    assert band_levels(DayEvidence(band_kind="DYNAMIC"), 100.0) == pytest.approx((90.0, 110.0))
    recorded = DayEvidence(band_low=1.0, band_high=2.0, band_kind="FIXED", band_pct=5.0)
    assert band_levels(recorded, 100.0) == (1.0, 2.0)


def test_rvol_baseline_needs_12_of_14_complete_sessions() -> None:
    dailies = {1: daily(1000.0, 3_000_000)}
    prior = DAYS[-15:-1]
    minutes = {(1, d): flat_day(1000.0, v=100, day=d) for d in prior}
    uni = build({1: FULL}, dailies, minutes=minutes)
    base = uni.members[1].ctx.rvol_baseline
    assert base is not None
    assert base[0] == 100
    assert base[374] == 37_500
    broken = dict(minutes)
    for d in prior[:3]:
        bars = flat_day(1000.0, v=100, day=d)
        bars[10] = bar(10, 1000.0, v=100, flags=1, day=d)
        broken[(1, d)] = bars
    assert build({1: FULL}, dailies, minutes=broken).members[1].ctx.rvol_baseline is None
    sparse = dict(minutes)
    for d in prior[:2]:
        sparse[(1, d)] = flat_day(1000.0, v=100, day=d)[:-10]  # 365 of 375 bars: still complete
    assert build({1: FULL}, dailies, minutes=sparse).members[1].ctx.rvol_baseline is not None


def test_cumulative_volume() -> None:
    assert cumulative_volume(flat_day(1.0, v=2)) == [2 * (i + 1) for i in range(375)]
    assert cumulative_volume(flat_day(1.0, v=2)[:300]) is None
    late = [*flat_day(1.0, v=2), bar(380, 1.0)]
    assert cumulative_volume(late) is None
    # Spec v1.1: an F&O stock's 360-bar session in the closing-auction window is complete,
    # and a bar after its close voids it.
    assert cumulative_volume(flat_day(1.0, v=2, n=360), 360) is not None
    assert cumulative_volume(flat_day(1.0, v=2), 360) is None
    assert cumulative_volume(flat_day(1.0, v=2, n=340), 360) is None
    assert INDEX  # the index never enters the universe (no daily bars given here)


def test_every_excluded_instrument_is_recorded_with_its_reason() -> None:
    uni = DayUniverse(date(2026, 1, 5))
    uni.exclude(7, "price")
    uni.excluded_by_token[8] = "not_fo_member"
    assert uni.excluded == {"price": 1}
    assert uni.excluded_by_token == {7: "price", 8: "not_fo_member"}
