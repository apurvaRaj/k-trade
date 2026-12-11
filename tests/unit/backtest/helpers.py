"""Builders for hand-made bars, days and trades."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta

from algot.backtest.dataset import DayEvidence, InstrumentMeta, MemoryDataset
from algot.backtest.runner import ExitReason, Trade
from algot.backtest.universe import Member
from algot.clock import IST
from algot.domain.types import Bar, DailyBar, Label, Side
from algot.risk.costs import Bucket
from algot.strategy.base import SESSION_BARS, InstrumentDay, index_time

DAY = date(2026, 3, 2)  # a Monday
INDEX = 256265


def ts(day: date, idx: int) -> datetime:
    return datetime.combine(day, index_time(idx), tzinfo=IST)


def bar(
    idx: int,
    o: float,
    h: float | None = None,
    lo: float | None = None,
    c: float | None = None,
    v: int = 10_000,
    flags: int = 0,
    day: date = DAY,
) -> Bar:
    c = o if c is None else c
    h = max(o, c) if h is None else h
    lo = min(o, c) if lo is None else lo
    return Bar(ts(day, idx), o, h, lo, c, v, flags)


def flat_day(price: float, v: int = 10_000, day: date = DAY, n: int = SESSION_BARS) -> list[Bar]:
    return [bar(i, price, price, price, price, v, day=day) for i in range(n)]


def ctx(
    token: int = 1,
    *,
    prev_close: float = 1000.0,
    atr: float = 30.0,
    baseline: Sequence[float] | None = None,
    tick_paise: int = 5,
    band: tuple[float, float] | None = None,
    short_eligible: bool = True,
) -> InstrumentDay:
    base = list(baseline) if baseline is not None else [1_000.0 * (i + 1) for i in range(375)]
    lo, hi = band or (prev_close * 0.8, prev_close * 1.2)
    return InstrumentDay(
        token, f"T{token}", tick_paise, prev_close, atr, base, lo, hi, short_eligible
    )


def member(c: InstrumentDay, bucket: Bucket = Bucket.A, verified: bool = True) -> Member:
    labels = {
        k: Label.VERIFIED for k in ("fo", "ban", "price", "liquidity", "circuit", "surveillance")
    }
    labels["mis"] = labels["spread"] = Label.ESTIMATED
    if not verified:
        labels["ban"] = Label.ESTIMATED
    return Member(c, bucket, 600 * 10_000_000, labels)


def trade(
    day: date,
    token: int,
    pnl: float,
    *,
    side: Side = Side.LONG,
    verified: bool = True,
    family: str = "orb",
    minute: int = 30,
) -> Trade:
    t0 = ts(day, minute)
    return Trade(
        family=family,
        side=side,
        token=token,
        symbol=f"T{token}",
        day=day,
        signal_ts=t0,
        entry_ts=t0 + timedelta(minutes=1),
        exit_ts=t0 + timedelta(minutes=60),
        qty=10,
        entry_price=100.0,
        exit_price=100.0 + pnl / 10,
        ref_price=100.0,
        stop=95.0,
        risk_per_share=5.0,
        gross_pnl=pnl,
        charges=0.0,
        net_pnl=pnl,
        exit_reason=ExitReason.TIME,
        bucket="A",
        verified=verified,
        labels="",
        priority=1.0,
        params="p",
    )


def dataset_with(
    days: list[date],
    bars: dict[tuple[int, date], list[Bar]],
    *,
    tokens: Sequence[int] = (1,),
    daily: dict[int, list[DailyBar]] | None = None,
    evidence: dict[tuple[int, date], DayEvidence] | None = None,
    calendar: list[date] | None = None,
) -> MemoryDataset:
    meta = {INDEX: InstrumentMeta(INDEX, "NIFTY 50")}
    meta.update({t: InstrumentMeta(t, f"T{t}") for t in tokens})
    return MemoryDataset(
        name="hand",
        index_token=INDEX,
        session_days=days,
        meta=meta,
        daily_bars=daily or {},
        minutes=bars,
        evidence_map=evidence or {},
        calendar_days=calendar,
    )
