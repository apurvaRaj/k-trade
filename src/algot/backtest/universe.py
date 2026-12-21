"""Point-in-time daily universe and per-instrument day context (spec sections 2, 3).

Built for each session from data available before 09:15 that day. Every exclusion is counted,
and every included instrument-day carries its filter evidence labels.
"""

from __future__ import annotations

import itertools
import statistics
from collections import Counter, deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum

from algot.backtest.dataset import Dataset, DayEvidence
from algot.backtest.session import session_bars
from algot.domain.types import Bar, DailyBar, Label
from algot.risk.costs import Bucket, bucket_for, round_trip_estimate_pct
from algot.risk.sizing import COST_FLOOR_MULT, SizingLimits
from algot.strategy.base import (
    RVOL_LOOKBACK,
    RVOL_MIN_SESSIONS,
    SESSION_BARS,
    InstrumentDay,
    bar_index,
    usable,
)

PRICE_MIN = 100.0
PRICE_MAX = 6_000.0
MDTV_SESSIONS = 20
ATR_PERIOD = 14
RVOL_SESSION_MIN_BARS = 0.95  # share of minutes present for a session to count
VOL20_LOOKBACK = 20  # multi-strategy v0.1 section 9: 20-day average volume
VOL20_MIN_SESSIONS = 17  # interpretation: same 85% completeness share as the 14-day rule
SMA_SESSIONS = 50  # spec v1.4 section 3.2: daily-trend average
SMA_SLOPE_LAG = 10  # spec v1.4 section 3.2: the same average 10 sessions earlier
DYNAMIC_BAND = 0.10  # "No Band" (dynamic range) stocks: initial +-10% of the previous close


class CompliancePolicy(StrEnum):
    """What a missing F&O-ban, ASM/GSM or price-band record does (ADR-0019)."""

    FAIL_CLOSED = "fail_closed"  # no evidence: the instrument-day is not eligible (default)
    ESTIMATE = "estimate"  # exploratory runs only: keep it with an estimated label


COMPLIANCE_MISSING = {
    "ban": "compliance_missing_ban",
    "surveillance": "compliance_missing_surveillance",
    "band": "compliance_missing_band",
    "circuit": "compliance_missing_prev_band",
}


class UniverseKind(StrEnum):
    ACCEPTANCE = "acceptance"  # point-in-time F&O cash (spec 3.1)
    BENCHMARK = "benchmark"  # point-in-time Nifty 500 (spec 3.2)


ALWAYS_ESTIMATED = ("mis", "spread")


@dataclass(frozen=True, slots=True)
class Member:
    ctx: InstrumentDay
    bucket: Bucket
    mdtv: float
    labels: dict[str, Label]
    session_bars: int = SESSION_BARS  # spec v1.1: 360 for F&O stocks, 3 Aug to 4 Dec 2026

    @property
    def verified(self) -> bool:
        """All filters verified except the two that always rest on proxies (spec 3.1)."""
        return all(v is Label.VERIFIED for k, v in self.labels.items() if k not in ALWAYS_ESTIMATED)


@dataclass
class DayUniverse:
    day: date
    members: dict[int, Member] = field(default_factory=dict)
    excluded: Counter[str] = field(default_factory=Counter)
    # Every instrument left out of the day and why (audit trail). Includes instruments that
    # are simply not in the universe's index (not counted in ``excluded``).
    excluded_by_token: dict[int, str] = field(default_factory=dict)

    def exclude(self, token: int, reason: str) -> None:
        self.excluded[reason] += 1
        self.excluded_by_token[token] = reason


def wilder_atr(daily: Sequence[DailyBar], period: int = ATR_PERIOD) -> float | None:
    """Wilder's ATR over all bars given (the caller passes bars up to the previous session)."""
    if len(daily) < period + 1:
        return None
    trs = [
        max(b.high - b.low, abs(b.high - p.close), abs(b.low - p.close))
        for p, b in itertools.pairwise(daily)
    ]
    atr = sum(trs[:period]) / period
    for tr in trs[period:]:
        atr = (atr * (period - 1) + tr) / period
    return atr


def trend_averages(daily: Sequence[DailyBar]) -> tuple[float | None, float | None]:
    """50-session average of daily closes and the same average 10 sessions earlier.

    Spec v1.4 section 3.2. ``daily`` holds sessions before the trading day, oldest first.
    Too little history gives (None, None): the trend rule then fails closed.
    """
    need = SMA_SESSIONS + SMA_SLOPE_LAG
    if len(daily) < need:
        return None, None
    closes = [b.close for b in daily[-need:]]
    now = sum(closes[SMA_SLOPE_LAG:]) / SMA_SESSIONS
    before = sum(closes[:SMA_SESSIONS]) / SMA_SESSIONS
    return now, before


def cumulative_volume(bars: Sequence[Bar], n_bars: int = SESSION_BARS) -> list[int] | None:
    """Cumulative volume per bar index for a complete session, else None.

    Complete (interpretation of spec section 2, "complete data"): no bar carries an unusable
    flag and at least 95% of the session's minutes have a bar. Kite omits minutes without
    trades, so a missing minute adds no volume rather than voiding the session. ``n_bars`` is
    the session's length (spec v1.1 section 2); a bar at or after it voids the session.
    """
    present = 0
    vols = [0] * SESSION_BARS
    for b in bars:
        i = bar_index(b.ts)
        if not 0 <= i < n_bars or not usable(b):
            return None
        vols[i] = b.volume
        present += 1
    if present < RVOL_SESSION_MIN_BARS * n_bars:
        return None
    return list(itertools.accumulate(vols))


def band_levels(ev: DayEvidence, prev_close: float) -> tuple[float, float]:
    """Today's band as prices: recorded levels, else a fixed band's percent of the previous
    close, else the dynamic range's initial +-10% (NSE "No Band" or no evidence)."""
    if ev.band_low is not None and ev.band_high is not None:
        return ev.band_low, ev.band_high
    pct = ev.band_pct / 100 if ev.band_kind == "FIXED" and ev.band_pct else DYNAMIC_BAND
    return prev_close * (1 - pct), prev_close * (1 + pct)


class UniverseBuilder:
    """Walks sessions in order; keeps a rolling 14-session RVOL cache per instrument."""

    def __init__(
        self,
        dataset: Dataset,
        kind: UniverseKind = UniverseKind.ACCEPTANCE,
        compliance: CompliancePolicy = CompliancePolicy.FAIL_CLOSED,
    ) -> None:
        self.ds = dataset
        self.kind = kind
        self.compliance = compliance
        self._cum: dict[int, deque[tuple[date, list[int] | None]]] = {}
        self._cum20: dict[int, deque[tuple[date, list[int] | None]]] = {}
        self._cal = list(dataset.calendar())
        self._cal_pos = {d: i for i, d in enumerate(self._cal)}

    def _daily_before(self, token: int, day: date) -> Sequence[DailyBar]:
        bars = self.ds.daily(token)
        # bars strictly before ``day``; binary search on the sorted list
        lo, hi = 0, len(bars)
        while lo < hi:
            mid = (lo + hi) // 2
            if bars[mid].day < day:
                lo = mid + 1
            else:
                hi = mid
        return bars[:lo]

    def rvol_baseline(
        self,
        token: int,
        day: date,
        prior: Sequence[date],
        min_sessions: int = RVOL_MIN_SESSIONS,
        lookback: int = RVOL_LOOKBACK,
        store: dict[int, deque[tuple[date, list[int] | None]]] | None = None,
    ) -> list[float] | None:
        """Mean cumulative volume per bar index over ``prior`` (14 sessions, >= 12 complete;
        multi-strategy v0.1 passes 20 sessions and 17)."""
        store = self._cum if store is None else store
        cache = store.setdefault(token, deque(maxlen=lookback + 1))
        known = {d for d, _ in cache}
        for d in prior:
            if d not in known:
                n = session_bars(d, self.ds.evidence(token, d).fo_member)
                cache.append((d, cumulative_volume(self.ds.minute_bars(token, d), n)))
        wanted = set(prior)
        complete = [c for d, c in cache if d in wanted and c is not None]
        if len(complete) < min_sessions:
            return None
        n = len(complete)
        return [sum(c[i] for c in complete) / n for i in range(SESSION_BARS)]

    def locked_prev_close(
        self, token: int, ev: DayEvidence, prior: Sequence[date], daily: Sequence[DailyBar]
    ) -> bool | None:
        """Was the previous session's close locked at its band? None: no evidence.

        Recorded circuit locks win. Otherwise the previous session's band list decides: no
        fixed band (NSE "No Band", a dynamic range that flexes) cannot lock at a fixed limit;
        a fixed band locks when the previous close sits within half a tick of the limit
        implied by the close before it.
        """
        if ev.locked_prev_close is not None:
            return ev.locked_prev_close
        if not prior:
            return None
        prev = self.ds.evidence(token, prior[-1])
        if prev.band_kind == "DYNAMIC":
            return False
        if prev.band_kind != "FIXED" or prev.band_pct is None:
            return None
        if len(prior) < 2 or len(daily) < 2 or daily[-2].day != prior[-2]:
            return None
        base, close = daily[-2].close, daily[-1].close
        half_tick = self.ds.instruments()[token].tick_paise / 200
        up, down = base * (1 + prev.band_pct / 100), base * (1 - prev.band_pct / 100)
        return close >= up - half_tick or close <= down + half_tick

    def build(self, day: date) -> DayUniverse:
        uni = DayUniverse(day)
        meta = self.ds.instruments()
        pos = self._cal_pos[day]
        prior = self._cal[max(0, pos - RVOL_LOOKBACK) : pos]
        prior20 = self._cal[max(0, pos - VOL20_LOOKBACK) : pos]
        for token in sorted(meta):
            if token == self.ds.index_token:
                continue
            ev = self.ds.evidence(token, day)
            strict = self.compliance is CompliancePolicy.FAIL_CLOSED
            labels: dict[str, Label] = {}
            if self.kind is UniverseKind.ACCEPTANCE:
                if ev.fo_member is None:
                    uni.exclude(token, "fo_no_evidence")
                    continue
                if not ev.fo_member:
                    uni.excluded_by_token[token] = "not_fo_member"
                    continue
                labels["fo"] = Label.VERIFIED
                if ev.fo_ban:
                    uni.exclude(token, "fo_ban")
                    continue
                if ev.fo_ban is None and strict:
                    uni.exclude(token, COMPLIANCE_MISSING["ban"])
                    continue
                labels["ban"] = Label.ESTIMATED if ev.fo_ban is None else Label.VERIFIED
            else:
                if not ev.nifty500:
                    uni.excluded_by_token[token] = "not_nifty500"
                    continue
                labels["index"] = Label.VERIFIED
            daily = self._daily_before(token, day)
            if not daily or (prior and daily[-1].day != prior[-1]):
                uni.exclude(token, "no_prev_close")
                continue
            prev_close = daily[-1].close
            if not PRICE_MIN <= prev_close <= PRICE_MAX:
                uni.exclude(token, "price")
                continue
            labels["price"] = Label.VERIFIED
            if len(daily) < MDTV_SESSIONS:
                uni.exclude(token, "short_history")
                continue
            mdtv = statistics.median(b.close * b.volume for b in daily[-MDTV_SESSIONS:])
            bucket = bucket_for(mdtv)
            if bucket is None:
                uni.exclude(token, "liquidity")
                continue
            labels["liquidity"] = Label.VERIFIED
            if strict and not ev.has_band:
                uni.exclude(token, COMPLIANCE_MISSING["band"])
                continue
            locked = self.locked_prev_close(token, ev, prior, daily)
            if locked:
                uni.exclude(token, "circuit")
                continue
            if strict and locked is None:
                uni.exclude(token, COMPLIANCE_MISSING["circuit"])
                continue
            labels["circuit"] = (
                Label.VERIFIED if ev.has_band and locked is not None else Label.ESTIMATED
            )
            if ev.surveillance:
                uni.exclude(token, "surveillance")
                continue
            if strict and ev.surveillance is None:
                uni.exclude(token, COMPLIANCE_MISSING["surveillance"])
                continue
            labels["surveillance"] = Label.ESTIMATED if ev.surveillance is None else Label.VERIFIED
            labels["mis"] = Label.ESTIMATED
            labels["spread"] = Label.ESTIMATED
            atr = wilder_atr(daily)
            if atr is None or atr <= 0:
                uni.exclude(token, "no_atr")
                continue
            band_low, band_high = band_levels(ev, prev_close)
            m = meta[token]
            sma50, sma50_lag10 = trend_averages(daily)
            cost_floor_pct = COST_FLOOR_MULT * round_trip_estimate_pct(
                bucket, prev_close, m.tick_paise / 100, SizingLimits().notional_cap
            )
            ctx = InstrumentDay(
                token=token,
                symbol=m.symbol,
                tick_paise=m.tick_paise,
                prev_close=prev_close,
                atr=atr,
                rvol_baseline=self.rvol_baseline(token, day, prior),
                prev_high=daily[-1].high,
                prev_low=daily[-1].low,
                vol_baseline_20=self.rvol_baseline(
                    token, day, prior20, VOL20_MIN_SESSIONS, VOL20_LOOKBACK, self._cum20
                ),
                band_low=band_low,
                band_high=band_high,
                band_fixed=ev.band_kind == "FIXED",
                short_eligible=True,  # proxy: F&O-eligible => MIS short-eligible (estimated)
                sma50=sma50,
                sma50_lag10=sma50_lag10,
                cost_floor_pct=cost_floor_pct,
            )
            uni.members[token] = Member(
                ctx=ctx,
                bucket=bucket,
                mdtv=mdtv,
                labels=labels,
                session_bars=session_bars(day, ev.fo_member),
            )
        return uni


__all__ = [
    "COMPLIANCE_MISSING",
    "PRICE_MAX",
    "PRICE_MIN",
    "CompliancePolicy",
    "DayUniverse",
    "Member",
    "UniverseBuilder",
    "UniverseKind",
    "band_levels",
    "cumulative_volume",
    "trend_averages",
    "wilder_atr",
]
