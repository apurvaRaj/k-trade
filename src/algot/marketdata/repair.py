"""End-of-day repair: fetch the day's broker candles and compare them with the live bars.

Live bars are never changed. Repair means: (1) the day's ``kite_hist`` candles are fetched
and stored (they are the canonical research data and fill every live gap), and (2) every
minute is compared, live against broker, and each difference is put in a category
(architecture v2.1; M6 gate: "every difference against broker candles categorised"). The
09:15 comparison also settles the pre-open volume convention (addendum P1-02).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, Engine, select

from algot.broker.marketdata import MarketDataSource
from algot.marketdata.bars import UNUSABLE, BarFlag
from algot.marketdata.calendar import SessionDay
from algot.marketdata.historical import IngestResult, backfill
from algot.persistence.events import record_event
from algot.persistence.models import Candle1m, Event, table_of

CATEGORIES = (
    "match",
    "volume_diff",
    "price_diff",
    "live_unusable",  # live bar flagged incomplete, unattributed, reset, late or pre-open
    "both_no_trade",  # live verified no trade, broker has no candle: they agree
    "live_traded_hist_missing",  # live saw trades, broker has no candle: broker gap
    "hist_only",  # broker candle, no live bar: feed gap or not subscribed
)


@dataclass(frozen=True, slots=True)
class LiveBar:
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    flags: int


@dataclass(frozen=True, slots=True)
class HistBar:
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int


def classify_minute(
    live: LiveBar | None, hist: HistBar | None, volume_tolerance_pct: Decimal
) -> str | None:
    if live is None and hist is None:
        return None
    if live is None:
        return "hist_only"
    if hist is None:
        if live.flags & BarFlag.NO_TRADE:
            return "both_no_trade"
        if live.flags & UNUSABLE:
            return "live_unusable"
        return "live_traded_hist_missing"
    if live.flags & UNUSABLE:
        return "live_unusable"
    if (live.open, live.high, live.low, live.close) != (hist.open, hist.high, hist.low, hist.close):
        return "price_diff"
    tol = max(Decimal(hist.volume) * volume_tolerance_pct / 100, Decimal(0))
    if abs(live.volume - hist.volume) > tol:
        return "volume_diff"
    return "match"


def preopen_verdict(
    samples: Sequence[tuple[int, int, int]], tolerance_pct: Decimal
) -> dict[str, Any]:
    """Decide which convention broker 09:15 candles use.

    Each sample is (live 09:15 volume excluding pre-open, pre-open volume, broker 09:15 volume)
    for an instrument with a pre-open tick and a usable live 09:15 bar.
    """
    votes: Counter[str] = Counter()
    for live_excl, preopen, hist in samples:
        tol = Decimal(max(hist, 1)) * tolerance_pct / 100
        excl_ok = abs(live_excl - hist) <= tol
        incl_ok = abs(live_excl + preopen - hist) <= tol
        if excl_ok and not incl_ok:
            votes["excludes_preopen"] += 1
        elif incl_ok and not excl_ok:
            votes["includes_preopen"] += 1
        else:
            votes["inconclusive"] += 1
    decided = [k for k in ("excludes_preopen", "includes_preopen") if votes[k]]
    verdict = "inconclusive"
    if len(decided) == 1 and votes[decided[0]] >= max(3, 2 * votes["inconclusive"]):
        verdict = decided[0]
    return {"verdict": verdict, "votes": dict(votes), "samples": len(samples)}


@dataclass(slots=True)
class RepairReport:
    trade_date: date
    ingests: list[IngestResult]
    categories: dict[int, dict[str, int]] = field(default_factory=dict)
    day_volume: dict[int, dict[str, int]] = field(default_factory=dict)
    preopen: dict[str, Any] = field(default_factory=dict)
    event_id: int | None = None

    def totals(self) -> dict[str, int]:
        total: Counter[str] = Counter()
        for c in self.categories.values():
            total.update(c)
        return {k: total[k] for k in CATEGORIES}


def _bars(conn: Connection, source: str, tokens: Sequence[int], day: SessionDay) -> dict[Any, Any]:
    t = table_of(Candle1m)
    rows = conn.execute(
        select(t).where(
            t.c.source == source,
            t.c.instrument_token.in_(list(tokens)),
            t.c.ts >= day.open_at(),
            t.c.ts < day.close_at(),
        )
    ).all()
    return {(r.instrument_token, r.ts.astimezone(UTC)): r for r in rows}


def _preopen_volumes(conn: Connection, day: SessionDay) -> dict[int, int]:
    """Pre-open volume per token from the day's live_session events."""
    t = table_of(Event)
    out: dict[int, int] = {}
    rows = conn.execute(
        select(t.c.payload).where(
            t.c.type == "live_session",
            t.c.payload["session_open"].astext == day.open_at().isoformat(),
        )
    ).all()
    for (payload,) in rows:
        for token, stats in payload.get("tokens", {}).items():
            if stats.get("preopen_volume") is not None:
                out[int(token)] = int(stats["preopen_volume"])
    return out


def compare_day(
    conn: Connection,
    day: SessionDay,
    tokens: Sequence[int],
    volume_tolerance_pct: Decimal,
) -> RepairReport:
    report = RepairReport(day.trade_date, [])
    live = _bars(conn, "live", tokens, day)
    hist = _bars(conn, "kite_hist", tokens, day)
    preopen = _preopen_volumes(conn, day)
    samples: list[tuple[int, int, int]] = []
    for token in tokens:
        counts: Counter[str] = Counter()
        vol = {"live": 0, "hist": 0}
        for m in day.minutes():
            lr, hr = live.get((token, m)), hist.get((token, m))
            lb = (
                LiveBar(lr.open, lr.high, lr.low, lr.close, lr.volume, lr.quality_flags)
                if lr
                else None
            )
            hb = HistBar(hr.open, hr.high, hr.low, hr.close, hr.volume) if hr else None
            cat = classify_minute(lb, hb, volume_tolerance_pct)
            if cat is not None:
                counts[cat] += 1
            if lr:
                vol["live"] += lr.volume + lr.unattributed_volume
            if hr:
                vol["hist"] += hr.volume
            if m == day.open_at() and lb and hb and token in preopen and not lb.flags & UNUSABLE:
                samples.append((lb.volume, preopen[token], hb.volume))
        report.categories[token] = {k: counts[k] for k in CATEGORIES}
        report.day_volume[token] = vol
    report.preopen = preopen_verdict(samples, volume_tolerance_pct)
    return report


def eod_repair(
    engine: Engine,
    source: MarketDataSource,
    day: SessionDay,
    tokens: Sequence[int],
    sessions: Mapping[date, SessionDay],
    now: Callable[[], datetime],
    *,
    volume_tolerance_pct: Decimal = Decimal(5),
    jump_pct: Decimal = Decimal(10),
) -> RepairReport:
    ingests = backfill(
        engine, source, tokens, day.trade_date, day.trade_date, sessions, now, jump_pct=jump_pct
    )
    with engine.begin() as conn:
        report = compare_day(conn, day, tokens, volume_tolerance_pct)
        report.ingests = ingests
        report.event_id = record_event(
            conn,
            "live_vs_hist",
            {
                "trade_date": day.trade_date.isoformat(),
                "volume_tolerance_pct": str(volume_tolerance_pct),
                "totals": report.totals(),
                "by_token": {str(k): v for k, v in report.categories.items()},
                "day_volume": {str(k): v for k, v in report.day_volume.items()},
                "preopen": report.preopen,
            },
            now(),
        )
    return report
