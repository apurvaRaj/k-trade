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

Download dates (ADR-0016): Kite adjusts history for splits and bonuses as of the download
day, so ``hist_downloads`` records, per instrument, the covered range and the oldest and
latest download day. When a split or bonus goes ex after the oldest download day, the
instrument's whole range is re-pulled (``stale_histories``, ``repull_stale``), so series
pulled at different times share one adjustment basis.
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
from algot.persistence.models import Candle1m, CorporateAction, HistDownload, table_of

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


def _candle_upsert() -> Any:
    stmt = insert(table_of(Candle1m))
    return stmt.on_conflict_do_update(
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


# One single-row upsert run with executemany. Profiled on a 2.5-year backfill (244,500 bars):
# a multi-row VALUES insert spent about 75% of the job's CPU building and converting the SQL
# text (SQLAlchemy compile, psycopg placeholder parsing), not in PostgreSQL. A statement
# compiled once and sent with psycopg's pipelined executemany avoids that and has no
# 65,535-parameter limit per statement.
_UPSERT_CANDLE = _candle_upsert()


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
        conn.execute(_UPSERT_CANDLE, rows)  # executemany: one statement, compiled once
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
    """Download and store [start, end] for each token; one transaction per request.

    The download day is recorded per token only after all of its requests succeeded.
    """
    results = []
    for token in tokens:
        pulled_on = now().astimezone(IST).date()
        for a, b in chunks(start, end):
            resp = source.fetch_minute_candles(token, a, b)
            with engine.begin() as conn:
                results.append(ingest_response(conn, resp, sessions, now(), jump_pct=jump_pct))
        with engine.begin() as conn:
            record_download(conn, token, start, end, pulled_on, now())
    return results


# ---------------------------------------------------------------- download dates (ADR-0016)


def record_download(
    conn: Connection, token: int, start: date, end: date, pulled_on: date, now: datetime
) -> None:
    """Record that [start, end] of ``token`` was downloaded on ``pulled_on``.

    A pull that covers the whole recorded range resets the oldest download day; a partial
    pull leaves it, because bars outside the pull keep their older adjustment basis.
    """
    t = table_of(HistDownload)
    old = conn.execute(select(t).where(t.c.instrument_token == token)).one_or_none()
    if old is None:
        conn.execute(
            insert(t).values(
                instrument_token=token,
                covered_from=start,
                covered_to=end,
                oldest_pull_on=pulled_on,
                last_pull_on=pulled_on,
                updated_at=now,
            )
        )
        return
    full = start <= old.covered_from and end >= old.covered_to
    conn.execute(
        t.update()
        .where(t.c.instrument_token == token)
        .values(
            covered_from=min(start, old.covered_from),
            covered_to=max(end, old.covered_to),
            oldest_pull_on=pulled_on if full else min(old.oldest_pull_on, pulled_on),
            last_pull_on=max(old.last_pull_on, pulled_on),
            updated_at=now,
        )
    )


@dataclass(frozen=True, slots=True)
class StaleHistory:
    instrument_token: int
    covered_from: date
    covered_to: date
    oldest_pull_on: date
    ex_dates: list[date]


def stale_histories(conn: Connection, today: date) -> list[StaleHistory]:
    """Histories with a split or bonus that went ex after part of them was downloaded.

    An action counts once its ex-date is before ``today`` (Kite has adjusted by then) and
    on or after the oldest download day (a pull on the ex-date itself is not trusted to
    include it), and only if some stored bar is before the ex-date.
    """
    h, a = table_of(HistDownload), table_of(CorporateAction)
    rows = conn.execute(
        select(
            h.c.instrument_token, h.c.covered_from, h.c.covered_to, h.c.oldest_pull_on, a.c.ex_date
        )
        .join(a, a.c.instrument_token == h.c.instrument_token)
        .where(
            a.c.ex_date >= h.c.oldest_pull_on,
            a.c.ex_date < today,
            a.c.ex_date > h.c.covered_from,
        )
        .order_by(h.c.instrument_token, a.c.ex_date)
    ).all()
    out: dict[int, StaleHistory] = {}
    for token, frm, to, oldest, ex in rows:
        if token not in out:
            out[token] = StaleHistory(token, frm, to, oldest, [])
        if ex not in out[token].ex_dates:
            out[token].ex_dates.append(ex)
    return list(out.values())


def repull_stale(
    engine: Engine,
    source: MarketDataSource,
    sessions: Mapping[date, SessionDay],
    now: Callable[[], datetime],
    *,
    jump_pct: Decimal = Decimal(10),
) -> tuple[list[StaleHistory], list[IngestResult]]:
    """Re-download the whole recorded range of every stale history."""
    with engine.connect() as conn:
        stale = stale_histories(conn, now().astimezone(IST).date())
    results: list[IngestResult] = []
    for s in stale:
        with engine.begin() as conn:
            record_event(
                conn,
                "hist_repull",
                {
                    "token": s.instrument_token,
                    "from": s.covered_from.isoformat(),
                    "to": s.covered_to.isoformat(),
                    "oldest_pull_on": s.oldest_pull_on.isoformat(),
                    "ex_dates": [d.isoformat() for d in s.ex_dates],
                },
                now(),
            )
        results += backfill(
            engine,
            source,
            [s.instrument_token],
            s.covered_from,
            s.covered_to,
            sessions,
            now,
            jump_pct=jump_pct,
        )
    return stale, results


# ---------------------------------------------------------------- dataset hash

HASH_BATCH_ROWS = 50_000


def candle_data_hash(
    conn: Connection, tokens: Iterable[int], start: datetime, end: datetime, source: str = SOURCE
) -> tuple[str, int]:
    """SHA-256 over the candle rows a run reads (stored in runs.data_hash). Returns (hash, rows).

    Rows are streamed through a server-side cursor in batches: a full research period is
    tens of millions of rows, and buffering them ran the server out of memory (15 Dec 2026).
    Same rows, same order, so the hash is unchanged.
    """
    t = table_of(Candle1m)
    h, n = hashlib.sha256(), 0
    rows = conn.execution_options(stream_results=True, yield_per=HASH_BATCH_ROWS).execute(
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
    "StaleHistory",
    "backfill",
    "candle_data_hash",
    "chunks",
    "ensure_partitions",
    "ingest_response",
    "record_download",
    "repull_stale",
    "stale_histories",
]
