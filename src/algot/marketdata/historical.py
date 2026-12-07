"""Historical 1-minute candles: backfill, provenance and correction history (FR-04).

Data-source contract (architecture v2.1): ``kite_hist`` bars are the canonical research
dataset; ``live`` bars are what the engine decided on and are never touched here.

Every request becomes one ``hist_ingest`` event (request window, response hash, counts) and
every bar it writes points back to that event (``candles_1m.ingest_event_id``). Re-downloads
are idempotent: unchanged bars are left alone; a changed bar's old and new values go into a
``candle_correction`` event *before* the row is updated; a bar that disappears from Kite's
answer is logged and kept, never silently deleted. Bars that cannot be stored (impossible
OHLC, non-positive prices, outside the session) are logged as ``candle_rejected`` and count
as "excluded by validation" in the completeness report; storable but suspicious bars are
stored flagged EXCLUDED.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, Engine, select, text
from sqlalchemy.dialects.postgresql import insert

from algot.broker.marketdata import Candle, CandleResponse, MarketDataSource
from algot.clock import IST
from algot.marketdata.bars import BarFlag, flag_names
from algot.marketdata.calendar import SessionDay
from algot.persistence.events import record_event
from algot.persistence.models import Candle1m, table_of

SOURCE = "kite_hist"
CHUNK_DAYS = 55  # under Kite's 60-day limit for minute candles


def ensure_partitions(conn: Connection, start: date, end: date) -> list[str]:
    """Create the monthly candle partitions covering [start, end] (idempotent)."""
    names, month = [], date(start.year, start.month, 1)
    while month <= end:
        names.append(
            conn.execute(
                text("SELECT algot_create_candle_partition(:d)"), {"d": month}
            ).scalar_one()
        )
        month = date(month.year + (month.month == 12), month.month % 12 + 1, 1)
    return names


# ---------------------------------------------------------------- validation


def reject_reason(c: Candle, session: SessionDay | None) -> str | None:
    """Why a candle cannot be stored at all, or None."""
    if c.ts.tzinfo is None or c.ts.second or c.ts.microsecond:
        return "timestamp_not_minute"
    if min(c.open, c.high, c.low, c.close) <= 0:
        return "non_positive_price"
    if not (c.low <= min(c.open, c.close) and c.high >= max(c.open, c.close)):
        return "ohlc_inconsistent"
    if c.volume < 0:
        return "negative_volume"
    if session is None or not session.is_trading:
        return "not_a_trading_day"
    if not session.open_at() <= c.ts < session.close_at():
        return "outside_session"
    return None


def exclusion_flags(c: Candle, prev_close: Decimal | None, jump_pct: Decimal) -> BarFlag:
    """Storable but unusable: a jump from the previous bar's close beyond ``jump_pct``."""
    if prev_close is not None and prev_close > 0:
        move = max(abs(c.open - prev_close), abs(c.close - prev_close)) / prev_close * 100
        if move > jump_pct:
            return BarFlag.EXCLUDED
    if c.volume == 0:
        return BarFlag.NO_TRADE
    return BarFlag.NONE


# ---------------------------------------------------------------- ingestion


@dataclass(slots=True)
class IngestResult:
    instrument_token: int
    start: datetime
    end: datetime
    received: int = 0
    inserted: int = 0
    unchanged: int = 0
    corrected: int = 0
    rejected: int = 0
    excluded: int = 0
    vanished: int = 0
    event_id: int | None = None
    rejects: list[dict[str, Any]] = field(default_factory=list)


def _values(c: Candle, flags: BarFlag) -> tuple[Decimal, Decimal, Decimal, Decimal, int, int]:
    return (c.open, c.high, c.low, c.close, c.volume, int(flags))


def _jsonable(v: tuple[Any, ...]) -> list[Any]:
    return [str(x) if isinstance(x, Decimal) else x for x in v]


def ingest_response(
    conn: Connection,
    resp: CandleResponse,
    sessions: Mapping[date, SessionDay],
    now: datetime,
    *,
    jump_pct: Decimal = Decimal(10),
) -> IngestResult:
    """Write one historical response for one instrument. Call inside a transaction."""
    token = resp.instrument_token
    res = IngestResult(token, resp.start, resp.end, received=len(resp.candles))
    t = table_of(Candle1m)
    existing = {
        r.ts: (r.open, r.high, r.low, r.close, r.volume, r.quality_flags)
        for r in conn.execute(
            select(t.c.ts, t.c.open, t.c.high, t.c.low, t.c.close, t.c.volume, t.c.quality_flags)
            .where(t.c.instrument_token == token, t.c.source == SOURCE)
            .where(t.c.ts >= resp.start, t.c.ts <= resp.end)
        ).all()
    }

    new_rows: list[tuple[Candle, BarFlag]] = []
    changes: list[dict[str, Any]] = []
    prev_close: Decimal | None = None
    prev_day: date | None = None
    seen: set[datetime] = set()
    for c in sorted(resp.candles, key=lambda c: c.ts):
        ts = c.ts.astimezone(UTC)
        day = ts.astimezone(IST).date()
        if day != prev_day:
            prev_close, prev_day = None, day
        reason = reject_reason(c, sessions.get(day))
        if reason is None and ts in seen:
            reason = "duplicate_timestamp"
        if reason is not None:
            res.rejected += 1
            res.rejects.append(
                {
                    "token": token,
                    "ts": ts.isoformat(),
                    "reason": reason,
                    "values": _jsonable(_values(c, BarFlag.NONE)),
                }
            )
            continue
        seen.add(ts)
        flags = exclusion_flags(c, prev_close, jump_pct)
        if flags & BarFlag.EXCLUDED:
            res.excluded += 1
        else:  # compare the next bar with the last good close, so one spike excludes one bar
            prev_close = c.close
        c = Candle(ts, c.open, c.high, c.low, c.close, c.volume)
        old = existing.get(ts)
        new = _values(c, flags)
        if old is None:
            new_rows.append((c, flags))
        elif tuple(old) == new:
            res.unchanged += 1
        else:
            changes.append(
                {"ts": ts.isoformat(), "old": _jsonable(tuple(old)), "new": _jsonable(new)}
            )
            new_rows.append((c, flags))
    vanished = sorted(ts for ts in existing if ts not in seen)
    res.vanished = len(vanished)
    res.corrected = len(changes)
    res.inserted = len(new_rows) - len(changes)

    res.event_id = record_event(
        conn,
        "hist_ingest",
        {
            "token": token,
            "source": SOURCE,
            "from": resp.start.isoformat(),
            "to": resp.end.isoformat(),
            "response_sha256": resp.raw_sha256,
            "received": res.received,
            "inserted": res.inserted,
            "unchanged": res.unchanged,
            "corrected": res.corrected,
            "rejected": res.rejected,
            "excluded": res.excluded,
            "vanished": res.vanished,
        },
        now,
    )
    if changes or vanished:
        record_event(
            conn,
            "candle_correction",
            {
                "token": token,
                "source": SOURCE,
                "ingest_event_id": res.event_id,
                "changes": changes,
                "vanished": [ts.isoformat() for ts in vanished],
            },
            now,
        )
    for rej in res.rejects:
        record_event(conn, "candle_rejected", {**rej, "ingest_event_id": res.event_id}, now)

    if new_rows:
        days = sorted({c.ts.astimezone(IST).date() for c, _ in new_rows})
        ensure_partitions(conn, days[0], days[-1])
        rows = [
            {
                "instrument_token": token,
                "source": SOURCE,
                "ts": c.ts,
                "open": c.open,
                "high": c.high,
                "low": c.low,
                "close": c.close,
                "volume": c.volume,
                "unattributed_volume": 0,
                "quality_flags": int(flags),
                "incomplete_reason": flag_names(flags & ~BarFlag.NO_TRADE),
                "ingested_at": now,
                "ingest_event_id": res.event_id,
            }
            for c, flags in new_rows
        ]
        stmt = insert(t).values(rows)
        conn.execute(
            stmt.on_conflict_do_update(
                index_elements=["instrument_token", "source", "ts"],
                set_={
                    k: stmt.excluded[k]
                    for k in (
                        "open",
                        "high",
                        "low",
                        "close",
                        "volume",
                        "quality_flags",
                        "incomplete_reason",
                        "ingested_at",
                        "ingest_event_id",
                    )
                },
            )
        )
    return res


def chunks(start: date, end: date, days: int = CHUNK_DAYS) -> list[tuple[datetime, datetime]]:
    """Request windows [first 09:15, last 15:30 IST] of at most ``days`` calendar days."""
    out, d = [], start
    while d <= end:
        last = min(d + timedelta(days=days - 1), end)
        out.append(
            (
                datetime.combine(d, time(9, 15), IST).astimezone(UTC),
                datetime.combine(last, time(15, 30), IST).astimezone(UTC),
            )
        )
        d = last + timedelta(days=1)
    return out


def backfill(
    engine: Engine,
    source: MarketDataSource,
    tokens: Sequence[int],
    start: date,
    end: date,
    sessions: Mapping[date, SessionDay],
    now: Callable[[], datetime],
    *,
    jump_pct: Decimal = Decimal(10),
) -> list[IngestResult]:
    """Download and store [start, end] for each token; one transaction per request."""
    results = []
    for token in tokens:
        for a, b in chunks(start, end):
            resp = source.fetch_minute_candles(token, a, b)
            with engine.begin() as conn:
                results.append(ingest_response(conn, resp, sessions, now(), jump_pct=jump_pct))
    return results


# ---------------------------------------------------------------- dataset hash


def candle_data_hash(
    conn: Connection, tokens: Iterable[int], start: datetime, end: datetime, source: str = SOURCE
) -> tuple[str, int]:
    """SHA-256 over the candle rows a run reads (stored in runs.data_hash). Returns (hash, rows)."""
    t = table_of(Candle1m)
    h, n = hashlib.sha256(), 0
    rows = conn.execute(
        select(
            t.c.instrument_token,
            t.c.ts,
            t.c.open,
            t.c.high,
            t.c.low,
            t.c.close,
            t.c.volume,
            t.c.unattributed_volume,
            t.c.quality_flags,
        )
        .where(t.c.instrument_token.in_(list(tokens)), t.c.source == source)
        .where(t.c.ts >= start, t.c.ts <= end)
        .order_by(t.c.instrument_token, t.c.ts)
    )
    for token, ts, *values in rows:
        fields = [str(token), ts.astimezone(UTC).isoformat(), *(str(v) for v in values)]
        h.update("|".join(fields).encode())
        h.update(b"\n")
        n += 1
    return h.hexdigest(), n


__all__ = [
    "IngestResult",
    "backfill",
    "candle_data_hash",
    "chunks",
    "ensure_partitions",
    "ingest_response",
]
